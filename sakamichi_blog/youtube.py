"""Official YouTube video collector for Nogizaka46, Sakurazaka46, Hinatazaka46, and Bokuao (browse-only)."""
from __future__ import annotations

import html as html_lib
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from .config import ConfigManager
from .downloader import _is_valid_image_bytes
from .http_client import HttpClient

logger = logging.getLogger(__name__)

_JST_OR_LOCAL_OFFSET = timezone(timedelta(hours=8))
_VIDEO_ID_RE = re.compile(r"(?:v=|youtu\.be/|embed/|shorts/)([A-Za-z0-9_-]{11})")
_TAG_RE = re.compile(r"<[^>]+>")

# All 7 official YouTube channels across the 4 groups (main + official variety/member sub-channels)
YOUTUBE_CHANNELS: list[dict[str, str]] = [
    {
        "channel_key": "sakurazaka_official",
        "site_id": "sakurazaka46",
        "group_name": "樱坂46",
        "channel_name": "樱坂46 官方频道",
        "handle": "@sakurazaka46SMEJ",
        "channel_id": "UCmr9bYmymcBmQ1p2tLBRvwg",
        "channel_url": "https://www.youtube.com/@sakurazaka46SMEJ",
        "rsshub_path": "/youtube/channel/UCmr9bYmymcBmQ1p2tLBRvwg",
    },
    {
        "channel_key": "sakurazaka_channel",
        "site_id": "sakurazaka46",
        "group_name": "樱坂46",
        "channel_name": "櫻坂チャンネル",
        "handle": "@sakurazakachannel",
        "channel_id": "",
        "channel_url": "https://www.youtube.com/@sakurazakachannel",
        "rsshub_path": "/youtube/user/@sakurazakachannel",
    },
    {
        "channel_key": "hinatazaka_official",
        "site_id": "hinatazaka46",
        "group_name": "日向坂46",
        "channel_name": "日向坂46 官方频道",
        "handle": "@hinatazaka46SMEJ",
        "channel_id": "UCR0V48DJyWbwEAdxLL5FjxA",
        "channel_url": "https://www.youtube.com/@hinatazaka46SMEJ",
        "rsshub_path": "/youtube/channel/UCR0V48DJyWbwEAdxLL5FjxA",
    },
    {
        "channel_key": "hinatazaka_channel",
        "site_id": "hinatazaka46",
        "group_name": "日向坂46",
        "channel_name": "日向坂ちゃんねる",
        "handle": "@hinatazakachannel",
        "channel_id": "",
        "channel_url": "https://www.youtube.com/@hinatazakachannel",
        "rsshub_path": "/youtube/user/@hinatazakachannel",
    },
    {
        "channel_key": "nogizaka_official",
        "site_id": "nogizaka46",
        "group_name": "乃木坂46",
        "channel_name": "乃木坂46 官方频道",
        "handle": "@nogizaka46SMEJ",
        "channel_id": "UCUzpZpX2wRYOk3J8QTFGxDg",
        "channel_url": "https://www.youtube.com/@nogizaka46SMEJ",
        "rsshub_path": "/youtube/channel/UCUzpZpX2wRYOk3J8QTFGxDg",
    },
    {
        "channel_key": "nogizaka_haishinchu",
        "site_id": "nogizaka46",
        "group_name": "乃木坂46",
        "channel_name": "乃木坂配信中",
        "handle": "@nogizakahaishinchu",
        "channel_id": "UCfvohDfHt1v5N8l3BzPRsWQ",
        "channel_url": "https://www.youtube.com/@nogizakahaishinchu",
        "rsshub_path": "/youtube/channel/UCfvohDfHt1v5N8l3BzPRsWQ",
    },
    {
        "channel_key": "bokuao_official",
        "site_id": "bokuao",
        "group_name": "仆青",
        "channel_name": "仆青 官方频道",
        "handle": "@BOKUAO_official",
        "channel_id": "UC-_iQWdEZY66nGGaHH0Ygmg",
        "channel_url": "https://www.youtube.com/@BOKUAO_official",
        "rsshub_path": "/youtube/channel/UC-_iQWdEZY66nGGaHH0Ygmg",
    },
]

YOUTUBE_CHANNELS_BY_KEY: dict[str, dict[str, str]] = {c["channel_key"]: c for c in YOUTUBE_CHANNELS}
RSSHUB_BASE = "https://rsshub.rssforever.com"


@dataclass
class YouTubeVideo:
    site_id: str
    video_id: str
    channel_key: str
    channel_id: str
    channel_name: str
    video_url: str
    title: str = ""
    title_zh: str = ""
    description: str = ""
    published_at: str = ""
    thumbnail_url: str = ""
    matched_member_keys: list[str] = field(default_factory=list)
    matched_member_names: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_description(raw_html: str) -> str:
    if not raw_html:
        return ""
    # Strip embedded iframe players before converting <br> to newlines
    txt = re.sub(r"<iframe[^>]*>.*?</iframe>", "", raw_html, flags=re.I | re.S)
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.I)
    txt = _TAG_RE.sub("", txt)
    txt = html_lib.unescape(txt)
    lines = [ln.strip() for ln in txt.replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank <= 1 and out:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    return "\n".join(out).strip()[:1200]


def _normalize_pub_date(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        # RFC 2822 (RSS 2.0 pubDate, e.g. "Wed, 25 Nov 2026 12:00:00 GMT")
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(_JST_OR_LOCAL_OFFSET)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    try:
        # ISO 8601 (Atom XML published, e.g. "2026-11-25T12:00:00+00:00")
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(_JST_OR_LOCAL_OFFSET)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s[:16]


class YouTubeClient:
    """Collects official YouTube channel videos via RSSHub / YouTube Atom feed + cached thumbnails."""

    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config

    def parse_feed_xml(self, xml_text: str, ch: dict[str, str]) -> list[YouTubeVideo]:
        """Parse both RSS 2.0 (<item>) and YouTube official Atom (<entry>) XML feeds cleanly."""
        root = ET.fromstring(xml_text.strip())
        videos: list[YouTubeVideo] = []
        seen: set[str] = set()

        # 1. RSS 2.0 (<rss><channel><item>)
        items = root.findall(".//item")
        if items:
            for item in items:
                link = (item.findtext("link") or "").strip()
                desc_raw = item.findtext("description") or ""
                m_vid = _VIDEO_ID_RE.search(link) or _VIDEO_ID_RE.search(desc_raw)
                if not m_vid:
                    continue
                vid = m_vid.group(1)
                if vid in seen:
                    continue
                seen.add(vid)
                title = html_lib.unescape((item.findtext("title") or "").strip())
                pub = _normalize_pub_date(item.findtext("pubDate") or "")
                desc = _clean_description(desc_raw)
                videos.append(
                    YouTubeVideo(
                        site_id=ch["site_id"],
                        video_id=vid,
                        channel_key=ch["channel_key"],
                        channel_id=ch.get("channel_id", ""),
                        channel_name=ch["channel_name"],
                        video_url=f"https://www.youtube.com/watch?v={vid}",
                        title=title,
                        description=desc,
                        published_at=pub,
                        thumbnail_url=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    )
                )
            return videos

        # 2. YouTube official Atom (<feed><entry>)
        ns_atom = "{http://www.w3.org/2005/Atom}"
        ns_yt = "{http://www.youtube.com/xml/schemas/2015}"
        ns_media = "{http://search.yahoo.com/mrss/}"
        for entry in root.findall(f"{ns_atom}entry"):
            vid = (entry.findtext(f"{ns_yt}videoId") or "").strip()
            link_el = entry.find(f"{ns_atom}link")
            link = link_el.attrib.get("href", "") if link_el is not None else ""
            if not vid and link:
                m_vid = _VIDEO_ID_RE.search(link)
                vid = m_vid.group(1) if m_vid else ""
            if not vid or vid in seen:
                continue
            seen.add(vid)
            title = html_lib.unescape((entry.findtext(f"{ns_atom}title") or "").strip())
            pub = _normalize_pub_date(entry.findtext(f"{ns_atom}published") or "")
            media_grp = entry.find(f"{ns_media}group")
            desc_raw = (media_grp.findtext(f"{ns_media}description") or "") if media_grp is not None else ""
            desc = _clean_description(desc_raw)
            videos.append(
                YouTubeVideo(
                    site_id=ch["site_id"],
                    video_id=vid,
                    channel_key=ch["channel_key"],
                    channel_id=ch.get("channel_id", ""),
                    channel_name=ch["channel_name"],
                    video_url=f"https://www.youtube.com/watch?v={vid}",
                    title=title,
                    description=desc,
                    published_at=pub,
                    thumbnail_url=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                )
            )
        return videos

    def fetch_channel_videos(self, ch: dict[str, str], bypass_cache: bool = False) -> list[YouTubeVideo]:
        """Fetch videos for a channel; tries direct official YouTube Atom when proxy is set, else RSSHub."""
        ttl = max(60.0, float(self.config.get("cache", "tiktok_api_ttl_seconds", default=300)))
        has_proxy = bool((self.config.get("http_proxy", default="") or "").strip())

        urls: list[str] = []
        rsshub_url = f"{RSSHUB_BASE}{ch['rsshub_path']}"
        if has_proxy and ch.get("channel_id"):
            urls.append(f"https://www.youtube.com/feeds/videos.xml?channel_id={ch['channel_id']}")
        urls.append(rsshub_url)
        if not has_proxy and ch.get("channel_id"):
            urls.append(f"https://www.youtube.com/feeds/videos.xml?channel_id={ch['channel_id']}")

        last_err: Exception | None = None
        for u in urls:
            try:
                xml_text = self.http.get_text(
                    u,
                    timeout=18.0,
                    cache_category="api",
                    cache_ttl=ttl,
                    bypass_cache=bypass_cache,
                )
                vids = self.parse_feed_xml(xml_text, ch)
                if vids:
                    return vids
            except Exception as exc:
                last_err = exc
                logger.debug("YouTube feed %s failed for %s: %s", u, ch["channel_key"], exc)
        if last_err:
            raise RuntimeError(f"拉取频道 {ch['channel_name']} 失败: {last_err}")
        return []

    def fetch_thumbnail(self, video_id: str) -> tuple[bytes, str, bool]:
        """Fetch YouTube video thumbnail (backed by 10 GB DiskCache; works with or without proxy)."""
        has_proxy = bool((self.config.get("http_proxy", default="") or "").strip())
        candidates = (
            [
                f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                f"https://wsrv.nl/?url=i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            ]
            if has_proxy
            else [
                f"https://wsrv.nl/?url=i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                f"https://images.weserv.nl/?url=i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            ]
        )
        last_err: Exception | None = None
        for u in candidates:
            try:
                if hasattr(self.http, "get_bytes_with_meta"):
                    data, ctype, from_cache = self.http.get_bytes_with_meta(
                        u,
                        timeout=10.0,
                        cache_category="image",
                    )
                else:
                    data, ctype = self.http.get_bytes(u, timeout=10.0)
                    from_cache = False
                if _is_valid_image_bytes(data, ctype):
                    ct_clean = (ctype or "image/jpeg").split(";")[0].strip().lower()
                    return data, ct_clean or "image/jpeg", from_cache
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"无法获取缩略图 ({video_id}): {last_err}")
