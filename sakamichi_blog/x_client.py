"""X (Twitter) / third-party community aggregator client (Posfie + FXTwitter + wsrv.nl).

Supports per-group related X accounts and hashtags without requiring X login or API keys.
Downloads original full-resolution tweet photos locally and supports QQ / iOS / bilingual workflows.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from .config import ConfigManager
from .downloader import _find_existing_image, _guess_extension, _is_valid_image_bytes, sanitize_filename
from .html_dom import parse_html
from .http_client import HttpClient
from .models import XDownloadResult, XImageItem, XPost
from .providers import PROVIDER_CLASSES
from .tiktok import extract_hashtags

logger = logging.getLogger(__name__)

POSFIE_BASE = "https://posfie.com"
FXTWITTER_API_BASE = "https://api.fxtwitter.com"
WSRV_IMAGE_PROXY = "https://wsrv.nl/?url="

_UTC8 = timezone(timedelta(hours=8))
_JST_TO_UTC8_SHIFT = timedelta(hours=-1)

_X_STATUS_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)"
    r"/([A-Za-z0-9_]{1,30})/status/(\d{10,25})",
    re.I,
)
_X_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,30}$")
_POSFIE_USED_IMAGES_RE = re.compile(r"var\s+usedImages\s*=\s*(\[.*?\]);", re.S)
_POSFIE_THREAD_LINK_RE = re.compile(
    r'href="(?:https?://posfie\.com)?(/@[^"/\s?#]+/p/[A-Za-z0-9_-]+)"',
    re.I,
)
_DATE_YMD_RE = re.compile(r"(\d{4})[-/.](\d{2})[-/.](\d{2})")
_TIME_FULL_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?")
_PIC_LINK_TAIL_RE = re.compile(r"\s*pic\.(?:x|twitter)\.com/[A-Za-z0-9]+\s*$")
_PLACEHOLDER_MARKERS = ("noicon.png", "noimage200.png", "placeholder.gif", "/static/web/p.gif")
_VIDEO_THUMB_MARKERS = ("amplify_video_thumb", "ext_tw_video_thumb", "tweet_video_thumb")

ALLOWED_X_IMAGE_HOSTS = frozenset({
    "pbs.twimg.com",
    "c.tgstc.com",
    "proxy.tgstc.com",
    "s.tgstc.com",
})

# Curated built-in related X accounts & hashtags per group
DEFAULT_X_SOURCES: dict[str, dict[str, list[dict[str, str]]]] = {
    "sakurazaka46": {
        "accounts": [
            {"handle": "sakurazaka46", "label": "樱坂46 官方", "category": "official"},
            {"handle": "keyakikmax", "label": "そこ曲がったら、櫻坂？", "category": "show"},
            {"handle": "sakura__meets", "label": "サクラミーツ", "category": "show"},
        ],
        "tags": [
            {"tag": "櫻坂46", "label": "樱坂46 主标签"},
            {"tag": "そこ曲がったら櫻坂", "label": "冠番"},
            {"tag": "サクラミーツ", "label": "综艺"},
        ],
    },
    "hinatazaka46": {
        "accounts": [
            {"handle": "hinatazaka46", "label": "日向坂46 官方", "category": "official"},
            {"handle": "hiraganakmax", "label": "日向坂で会いましょう", "category": "show"},
        ],
        "tags": [
            {"tag": "日向坂46", "label": "日向坂46 主标签"},
            {"tag": "日向坂で会いましょう", "label": "冠番"},
        ],
    },
    "nogizaka46": {
        "accounts": [
            {"handle": "nogizaka46", "label": "乃木坂46 官方", "category": "official"},
            {"handle": "nogikmax", "label": "乃木坂工事中", "category": "show"},
            {"handle": "nogizaka46ann", "label": "乃木坂46のANN", "category": "radio"},
        ],
        "tags": [
            {"tag": "乃木坂46", "label": "乃木坂46 主标签"},
            {"tag": "乃木坂工事中", "label": "冠番"},
            {"tag": "乃木坂スター誕生", "label": "综艺"},
        ],
    },
    "bokuao": {
        "accounts": [
            {"handle": "BOKUAOofficial", "label": "仆青 官方", "category": "official"},
            {"handle": "bokuao_kanaradi", "label": "仆青电台", "category": "radio"},
        ],
        "tags": [
            {"tag": "僕が見たかった青空", "label": "仆青 主标签"},
            {"tag": "僕青", "label": "仆青 简称"},
        ],
    },
}

# Precomputed tag/handle -> site_id lookup for URL inference
_HANDLE_TO_SITE: dict[str, str] = {}
_TAG_TO_SITE: dict[str, str] = {}
for _sid, _spec in DEFAULT_X_SOURCES.items():
    for _a in _spec["accounts"]:
        _HANDLE_TO_SITE[_a["handle"].lower()] = _sid
    for _t in _spec["tags"]:
        _TAG_TO_SITE[_t["tag"].lower()] = _sid


def clean_x_handle(raw: str) -> str:
    s = (raw or "").strip()
    if "://" in s or "x.com/" in s.lower() or "twitter.com/" in s.lower():
        if not s.startswith(("http://", "https://")):
            s = "https://" + s
        parsed = urlparse(s)
        parts = [p for p in parsed.path.split("/") if p]
        s = parts[0] if parts else ""
    s = s.lstrip("@").strip().strip("/")
    return s if _X_HANDLE_RE.match(s) else ""


def clean_x_tag(raw: str) -> str:
    s = (raw or "").strip()
    s = s.lstrip("#@").strip()
    if not s or len(s) > 80:
        return ""
    return s


def parse_x_status_url(url: str) -> tuple[str, str] | None:
    m = _X_STATUS_URL_RE.search((url or "").strip())
    if not m:
        return None
    return m.group(1), m.group(2)


def _upgrade_twimg_media_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if "pbs.twimg.com/media/" in u:
        # Strip legacy Twitter size suffixes like ':thumb', ':medium', ':large', ':small'
        base, sep, query = u.partition("?")
        base = re.sub(r":(?:thumb|small|medium|large|orig)$", "", base, flags=re.I)
        if not query or "name=" not in query:
            return f"{base}?name=orig"
        query = re.sub(r"name=[^&]+", "name=orig", query)
        return f"{base}?{query}"
    return u


def decode_posfie_used_image(raw: str) -> str:
    """Decode compact Posfie `usedImages` entries into canonical image URLs."""
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if any(mark in low for mark in _PLACEHOLDER_MARKERS):
        return ""
    if s.startswith(("http://", "https://")):
        return _upgrade_twimg_media_url(s)
    # Posfie compact encoding: p<id>/<file> -> profile_images, m<file>:<size> -> pbs.twimg.com/media
    if s.startswith("p") and "/" in s:
        rest = s[1:]
        if re.match(r"^\d+/", rest):
            return f"https://pbs.twimg.com/profile_images/{rest}"
    if s.startswith("m") and len(s) > 4:
        rest = s[1:]
        clean = re.sub(r":(?:thumb|small|medium|large|orig)$", "", rest, flags=re.I)
        if "." in clean:
            return f"https://pbs.twimg.com/media/{clean}?name=orig"
    return ""


def normalize_posfie_time(raw: str) -> str:
    """Convert Posfie tweet timestamp (JST UTC+9) into canonical UTC+8 'YYYY-MM-DD HH:MM'."""
    s = (raw or "").strip()
    m = _TIME_FULL_RE.search(s)
    if not m:
        return ""
    y, mo, d, hh, mm, _ = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh), int(mm)) + _JST_TO_UTC8_SHIFT
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def normalize_fx_time(created_timestamp: int | float | None = None, created_at: str = "") -> str:
    """Convert FXTwitter UTC timestamp or RFC2822 string to UTC+8 'YYYY-MM-DD HH:MM'."""
    if created_timestamp is not None:
        try:
            dt = datetime.fromtimestamp(float(created_timestamp), tz=timezone.utc).astimezone(_UTC8)
            return dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    if created_at:
        try:
            dt = parsedate_to_datetime(created_at.strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(_UTC8).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    return ""


def parse_posfie_tag_page(html_text: str) -> list[dict[str, str]]:
    """Extract unique Posfie thread entries sorted with newest dates first."""
    if not html_text:
        return []
    seen: set[str] = set()
    entries: list[dict[str, str]] = []
    for idx, m in enumerate(_POSFIE_THREAD_LINK_RE.finditer(html_text)):
        path = m.group(1)
        if path in seen:
            continue
        seen.add(path)
        window = html_text[m.end() : m.end() + 700]
        dm = _DATE_YMD_RE.search(window)
        date_str = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}" if dm else ""
        entries.append({
            "path": path,
            "url": f"{POSFIE_BASE}{path}",
            "date": date_str,
            "_order": idx,
        })
    # Sort newest known date first while preserving Posfie list order on equal dates
    entries.sort(key=lambda it: (0 if it["date"] else 1, -(int(it["date"].replace("-", "")) if it["date"] else 0), it["_order"]))
    for it in entries:
        it.pop("_order", None)
    return entries


def parse_posfie_thread_html(
    html_text: str,
    *,
    site_id: str,
    thread_url: str = "",
    default_tag: str = "",
    account_map: dict[str, dict[str, str]] | None = None,
) -> list[XPost]:
    """Parse all tweet blocks inside a Posfie curation page into XPost objects."""
    if not html_text:
        return []

    used_images: list[str] = []
    m_used = _POSFIE_USED_IMAGES_RE.search(html_text)
    if m_used:
        try:
            parsed = json.loads(m_used.group(1))
            if isinstance(parsed, list):
                used_images = [str(x) for x in parsed]
        except Exception:
            used_images = []

    doc = parse_html(html_text)
    title_el = doc.find("title")
    thread_title = title_el.get_text(strip=True) if title_el else ""
    if thread_title.endswith(" - posfie"):
        thread_title = thread_title[:-9].strip()

    acct_lookup = {k.lower(): v for k, v in (account_map or {}).items()}
    posts: list[XPost] = []
    seen_ids: set[str] = set()

    tweet_boxes = doc.find_all(
        "div",
        predicate=lambda n: n.has_class("type_tweet") and bool(n.attr("data-id")),
    )
    for box in tweet_boxes:
        tweet_id = box.attr("data-id", "").strip()
        handle = box.attr("data-user", "").strip().lstrip("@")
        if not tweet_id or not handle or tweet_id in seen_ids:
            continue
        seen_ids.add(tweet_id)

        author_name = f"@{handle}"
        avatar_url = ""
        name_span = box.find("span", class_="name")
        if name_span:
            strong = name_span.find("strong")
            if strong:
                cand_name = strong.get_text(strip=True)
                if cand_name:
                    author_name = cand_name
            av_img = name_span.find("img")
            if av_img:
                s_idx = av_img.attr("data-s", "").strip()
                if s_idx.isdigit() and 0 <= int(s_idx) < len(used_images):
                    avatar_url = decode_posfie_used_image(used_images[int(s_idx)])
                elif av_img.attr("src", "").startswith("http"):
                    avatar_url = decode_posfie_used_image(av_img.attr("src", ""))

        tweet_p = box.find("p", class_="tweet")
        raw_text = tweet_p.get_text(preserve_br=True, strip=True) if tweet_p else ""

        published_at = ""
        tweet_url = f"https://x.com/{handle}/status/{tweet_id}"
        status_span = box.find("span", class_="status")
        if status_span:
            link_el = status_span.find("a", class_="link")
            if link_el:
                published_at = normalize_posfie_time(link_el.get_text(strip=True))
                href = link_el.attr("href", "").strip()
                if href.startswith("http"):
                    tweet_url = href

        # Extract attached images / detect video thumbnails
        image_urls: list[str] = []
        seen_imgs: set[str] = set()
        has_video = bool(box.find("video"))
        photo_box = box.find("div", class_="list_photo_box")
        media_nodes = photo_box.find_all("img") if photo_box else []
        if not media_nodes:
            # Also check any non-avatar media images directly inside box
            for im in box.find_all("img"):
                if name_span and im in name_span.find_all("img"):
                    continue
                media_nodes.append(im)

        for im in media_nodes:
            raw_entry = ""
            s_idx = im.attr("data-s", "").strip()
            if s_idx.isdigit() and 0 <= int(s_idx) < len(used_images):
                raw_entry = used_images[int(s_idx)]
            elif im.attr("src", "").startswith("http"):
                raw_entry = im.attr("src", "")
            if not raw_entry:
                continue
            if any(vm in raw_entry.lower() for vm in _VIDEO_THUMB_MARKERS):
                has_video = True
            decoded = decode_posfie_used_image(raw_entry)
            if decoded and "profile_images" not in decoded and decoded not in seen_imgs:
                seen_imgs.add(decoded)
                image_urls.append(decoded)

        if photo_box and "video" in (photo_box.attr("class", "").lower()):
            has_video = True

        clean_text = raw_text
        if image_urls or has_video:
            clean_text = _PIC_LINK_TAIL_RE.sub("", clean_text).strip()
        clean_text = re.sub(r"\n{3,}", "\n\n", clean_text)

        hashtags = extract_hashtags(clean_text)

        acct_meta = acct_lookup.get(handle.lower())
        if acct_meta:
            source_type = "account"
            source_key = f"@{acct_meta.get('handle') or handle}"
            source_label = acct_meta.get("label") or source_key
        else:
            source_type = "tag"
            source_key = f"#{default_tag}" if default_tag else ""
            source_label = source_key or (thread_title[:24] if thread_title else f"@{handle}")

        posts.append(
            XPost(
                site_id=site_id,
                tweet_id=tweet_id,
                handle=handle,
                url=tweet_url,
                author_name=author_name,
                author_avatar=avatar_url,
                source_type=source_type,
                source_key=source_key,
                source_label=source_label,
                source_thread_title=thread_title,
                source_thread_url=thread_url,
                text=clean_text,
                published_at=published_at,
                hashtags=hashtags,
                image_urls=image_urls,
                has_video=has_video,
            )
        )
    return posts


def parse_fxtwitter_tweet_json(
    payload: dict[str, Any],
    *,
    site_id: str,
    source_type: str = "url",
    source_key: str = "",
    source_label: str = "",
) -> XPost | None:
    """Parse `https://api.fxtwitter.com/{user}/status/{id}` JSON into an XPost."""
    tw = payload.get("tweet") if isinstance(payload, dict) else None
    if not isinstance(tw, dict) or not tw.get("id"):
        return None
    tweet_id = str(tw["id"])
    author = tw.get("author") or {}
    handle = str(author.get("screen_name") or "").strip().lstrip("@")
    author_name = str(author.get("name") or handle).strip()
    avatar_url = str(author.get("avatar_url") or "").strip()
    text = str(tw.get("text") or "").strip()
    tweet_url = str(tw.get("url") or (f"https://x.com/{handle}/status/{tweet_id}" if handle else "")).strip()
    published_at = normalize_fx_time(
        created_timestamp=tw.get("created_timestamp"),
        created_at=str(tw.get("created_at") or ""),
    )

    media = tw.get("media") or {}
    image_urls: list[str] = []
    seen_imgs: set[str] = set()
    for ph in media.get("photos") or []:
        u = _upgrade_twimg_media_url(str(ph.get("url") or ""))
        if u and u not in seen_imgs:
            seen_imgs.add(u)
            image_urls.append(u)

    videos = media.get("videos") or []
    has_video = bool(videos)
    video_url = str(videos[0].get("url") or "") if videos else ""
    if not image_urls and videos:
        thumb = _upgrade_twimg_media_url(str(videos[0].get("thumbnail_url") or ""))
        if thumb:
            image_urls.append(thumb)

    hashtags = extract_hashtags(text)
    if not source_key and handle:
        source_key = f"@{handle}"
    if not source_label:
        source_label = source_key

    return XPost(
        site_id=site_id,
        tweet_id=tweet_id,
        handle=handle,
        url=tweet_url,
        author_name=author_name,
        author_avatar=avatar_url,
        source_type=source_type,
        source_key=source_key,
        source_label=source_label,
        text=text,
        published_at=published_at,
        hashtags=hashtags,
        image_urls=image_urls,
        has_video=has_video,
        video_url=video_url,
        likes_count=int(tw.get("likes") or 0),
        retweets_count=int(tw.get("retweets") or 0),
    )


def infer_site_id_for_tweet(
    handle: str = "",
    text: str = "",
    hashtags: list[str] | None = None,
    fallback: str = "sakurazaka46",
) -> str:
    h_low = (handle or "").strip().lstrip("@").lower()
    if h_low in _HANDLE_TO_SITE:
        return _HANDLE_TO_SITE[h_low]
    for tag in hashtags or []:
        if tag.lower() in _TAG_TO_SITE:
            return _TAG_TO_SITE[tag.lower()]
    t = text or ""
    if "日向坂" in t:
        return "hinatazaka46"
    if "乃木坂" in t:
        return "nogizaka46"
    if "僕が見たかった青空" in t or "僕青" in t:
        return "bokuao"
    if "櫻坂" in t or "桜坂" in t:
        return "sakurazaka46"
    return fallback


class XClient:
    """Zero-auth X (Twitter) community collector + wsrv.nl full-res photo downloader."""

    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config

    def fetch_posfie_tag_tweets(
        self,
        site_id: str,
        tag: str,
        *,
        page: int = 1,
        max_threads: int = 3,
        account_map: dict[str, dict[str, str]] | None = None,
        bypass_cache: bool = False,
    ) -> list[XPost]:
        clean_t = clean_x_tag(tag)
        if not clean_t:
            return []
        url = f"{POSFIE_BASE}/t/{quote(clean_t)}"
        if page > 1:
            url = f"{url}?page={int(page)}"
        list_ttl = 300.0 if page <= 1 else 6 * 3600.0
        list_html, _ = self.http.get_text_with_meta(
            url,
            referer=f"{POSFIE_BASE}/",
            bypass_cache=bypass_cache,
            cache_category="html_list",
            cache_ttl=list_ttl,
        )
        threads = parse_posfie_tag_page(list_html)
        return self._collect_threads(
            threads[: max(1, max_threads)],
            site_id=site_id,
            default_tag=clean_t,
            account_map=account_map,
            bypass_cache=False,  # Historical thread summaries change slowly; keep 24h DiskCache warm
        )

    def fetch_posfie_search_tweets(
        self,
        site_id: str,
        query: str,
        *,
        max_threads: int = 2,
        account_map: dict[str, dict[str, str]] | None = None,
        default_tag: str = "",
        bypass_cache: bool = False,
    ) -> list[XPost]:
        q = (query or "").strip()
        if not q:
            return []
        url = f"{POSFIE_BASE}/search?q={quote(q)}"
        search_html, _ = self.http.get_text_with_meta(
            url,
            referer=f"{POSFIE_BASE}/",
            bypass_cache=bypass_cache,
            cache_category="html_list",
            cache_ttl=300.0,
        )
        threads = parse_posfie_tag_page(search_html)
        return self._collect_threads(
            threads[: max(1, max_threads)],
            site_id=site_id,
            default_tag=default_tag,
            account_map=account_map,
            bypass_cache=False,
        )

    def _collect_threads(
        self,
        threads: list[dict[str, str]],
        *,
        site_id: str,
        default_tag: str,
        account_map: dict[str, dict[str, str]] | None,
        bypass_cache: bool = False,
    ) -> list[XPost]:
        posts_by_id: dict[str, XPost] = {}
        for idx, th in enumerate(threads):
            t_url = th.get("url") or ""
            if not t_url:
                continue
            try:
                th_html, from_cache = self.http.get_text_with_meta(
                    t_url,
                    referer=f"{POSFIE_BASE}/",
                    bypass_cache=bypass_cache,
                    cache_category="html_detail",
                    cache_ttl=24 * 3600.0,
                )
                parsed = parse_posfie_thread_html(
                    th_html,
                    site_id=site_id,
                    thread_url=t_url,
                    default_tag=default_tag,
                    account_map=account_map,
                )
                for p in parsed:
                    prev = posts_by_id.get(p.tweet_id)
                    if prev is None or (len(p.image_urls) > len(prev.image_urls)):
                        posts_by_id[p.tweet_id] = p
                if not from_cache and idx + 1 < len(threads):
                    time.sleep(0.35)
            except Exception as exc:
                logger.warning("Posfie thread fetch failed (%s): %s", t_url, exc)
        out = list(posts_by_id.values())
        out.sort(key=lambda p: (p.published_at or "", p.tweet_id), reverse=True)
        return out

    def fetch_tweet_by_url_or_id(
        self,
        handle: str,
        tweet_id: str,
        *,
        site_id: str = "sakurazaka46",
        source_type: str = "url",
        source_key: str = "",
        source_label: str = "",
        bypass_cache: bool = False,
    ) -> XPost:
        clean_h = (handle or "i").strip().lstrip("@") or "i"
        clean_id = str(tweet_id).strip()
        url = f"{FXTWITTER_API_BASE}/{clean_h}/status/{clean_id}"
        text, _ = self.http.get_text_with_meta(
            url,
            referer="https://fxtwitter.com/",
            bypass_cache=bypass_cache,
            cache_category="html_detail",
            cache_ttl=24 * 3600.0,
        )
        payload = json.loads(text)
        post = parse_fxtwitter_tweet_json(
            payload,
            site_id=site_id,
            source_type=source_type,
            source_key=source_key,
            source_label=source_label,
        )
        if not post:
            raise RuntimeError(f"FXTwitter 未返回有效推文数据 (@{clean_h}/status/{clean_id})")
        return post

    def fetch_image_bytes(self, url: str) -> tuple[bytes, str, bool]:
        """Download tweet photo/avatar via direct or wsrv.nl CDN proxy with 30-day DiskCache."""
        raw_url = (url or "").strip()
        u = urlparse(raw_url)
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or host not in ALLOWED_X_IMAGE_HOSTS:
            raise ValueError(f"不允许的 X 图片域名: {host}")

        def _fetch_one(target_url: str, referer: str) -> tuple[bytes, str, bool]:
            data, ctype, from_cache = self.http.get_bytes_with_meta(
                target_url,
                referer=referer,
                timeout=15,
                allow_redirects=True,
                max_bytes=15 * 1024 * 1024,
                cache_category="image",
            )
            if not _is_valid_image_bytes(data, ctype):
                raise ValueError(f"非有效图片响应 ({ctype}, {len(data)} bytes)")
            return data, ctype, from_cache

        if host == "pbs.twimg.com":
            wsrv_url = f"{WSRV_IMAGE_PROXY}{quote(raw_url, safe='')}"
            # If user configured an HTTP proxy, try direct pbs.twimg.com first then wsrv.nl;
            # on bare China direct connections, use wsrv.nl first so timeouts never block!
            order = (
                [(raw_url, "https://x.com/"), (wsrv_url, "https://wsrv.nl/")]
                if self.http.proxy
                else [(wsrv_url, "https://wsrv.nl/"), (raw_url, "https://x.com/")]
            )
            last_exc: Exception | None = None
            for cand_u, ref in order:
                try:
                    return _fetch_one(cand_u, ref)
                except Exception as exc:
                    last_exc = exc
            raise RuntimeError(f"X 图片获取失败: {last_exc}") from last_exc

        return _fetch_one(raw_url, f"{POSFIE_BASE}/")

    def build_post_dir(self, post: XPost) -> Path:
        root = self.config.download_dir / "X_第三方"
        p_cls = PROVIDER_CLASSES.get(post.site_id)
        site_label = p_cls.site_info.name_zh if p_cls else (post.site_id or "自定义")
        handle_label = sanitize_filename(f"@{post.handle}" if post.handle else "unknown")
        date_part = (post.published_at or "")[:10] or "unknown_date"
        text_snippet = ""
        if post.text:
            first_ln = post.text.strip().splitlines()[0]
            text_snippet = sanitize_filename(first_ln, max_len=36)
        folder_name = f"{date_part}_{sanitize_filename(post.tweet_id, max_len=24)}"
        if text_snippet:
            folder_name = f"{folder_name}_{text_snippet}"

        layout = self.config.get("folder_layout", default="by_member")
        if layout == "by_date":
            dest = root / date_part / sanitize_filename(f"{site_label}_{handle_label}_{post.tweet_id}")
        else:
            dest = root / sanitize_filename(site_label) / handle_label / folder_name
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    def download_post(self, post: XPost) -> XDownloadResult:
        """Download all original photos of an XPost concurrently into downloads/X_第三方/."""
        post_dir = self.build_post_dir(post)

        if self.config.get("save_meta_json", default=True):
            meta_payload = {
                "platform": "x",
                "site_id": post.site_id,
                "tweet_id": post.tweet_id,
                "handle": post.handle,
                "author_name": post.author_name,
                "url": post.url,
                "source_type": post.source_type,
                "source_key": post.source_key,
                "source_label": post.source_label,
                "text": post.text,
                "published_at": post.published_at,
                "hashtags": post.hashtags,
                "image_urls": post.image_urls,
                "has_video": post.has_video,
                "video_url": post.video_url,
            }
            (post_dir / "meta.json").write_text(
                json.dumps(meta_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if self.config.get("save_post_text", default=True) and post.text:
            header = (
                f"作者: {post.author_name or post.handle} (@{post.handle})\n"
                f"来源: {post.source_label or post.source_key}\n"
                f"时间: {post.published_at}\n"
                f"链接: {post.url}\n"
                f"{'=' * 40}\n\n"
            )
            (post_dir / "post.txt").write_text(header + post.text + "\n", encoding="utf-8")

        urls = list(post.image_urls or [])
        if not urls:
            post.saved_dir = str(post_dir)
            post.images = []
            post.downloaded_count = 0
            return XDownloadResult(
                post=post,
                saved_dir=str(post_dir),
                total_images=0,
                downloaded_now=0,
                skipped_existing=0,
                failed_count=0,
            )

        workers = max(1, min(int(self.config.get("max_download_workers", default=8)), 6))
        results_by_idx: dict[int, tuple[XImageItem, bool]] = {}
        errors: list[str] = []

        def _fetch_one(idx: int, img_url: str) -> tuple[XImageItem, bool]:
            prefix = f"{idx:02d}_{sanitize_filename(post.tweet_id, max_len=24)}"
            item = XImageItem(site_id=post.site_id, tweet_id=post.tweet_id, idx=idx, url=img_url)
            existing = _find_existing_image(post_dir, prefix)
            if existing is not None:
                item.local_path = str(existing)
                item.filename = existing.name
                item.size_bytes = existing.stat().st_size
                item.downloaded = True
                return item, True

            tmp: Path | None = None
            try:
                data, content_type, _ = self.fetch_image_bytes(img_url)
                real_ext = _guess_extension(img_url, content_type)
                filename = f"{prefix}{real_ext}"
                target = post_dir / filename
                tmp = post_dir / f".{filename}.{threading.get_ident()}.part"
                tmp.write_bytes(data)
                tmp.replace(target)
                item.local_path = str(target)
                item.filename = filename
                item.size_bytes = len(data)
                item.downloaded = True
                return item, False
            except Exception as exc:
                if tmp is not None and tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                item.filename = f"{prefix}.jpg"
                item.error = f"图#{idx}: {exc}"
                return item, False

        with ThreadPoolExecutor(max_workers=min(workers, len(urls))) as pool:
            futs = {pool.submit(_fetch_one, idx, u): idx for idx, u in enumerate(urls, start=1)}
            for fut in as_completed(futs):
                idx = futs[fut]
                item, skipped = fut.result()
                results_by_idx[idx] = (item, skipped)
                if item.error:
                    errors.append(item.error)

        ordered: list[XImageItem] = []
        downloaded_now = 0
        skipped_existing = 0
        failed_count = 0
        for idx in sorted(results_by_idx):
            item, skipped = results_by_idx[idx]
            ordered.append(item)
            if item.downloaded:
                if skipped:
                    skipped_existing += 1
                else:
                    downloaded_now += 1
            else:
                failed_count += 1

        post.images = ordered
        post.saved_dir = str(post_dir)
        post.downloaded_count = downloaded_now + skipped_existing
        return XDownloadResult(
            post=post,
            saved_dir=str(post_dir),
            total_images=len(ordered),
            downloaded_now=downloaded_now,
            skipped_existing=skipped_existing,
            failed_count=failed_count,
            errors=errors,
        )
