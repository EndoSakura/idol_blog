"""Member Instagram handle discovery (from official group sites) & blog-style IG post/photo grabber."""
from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests

from .config import ConfigManager
from .downloader import (
    _find_existing_image,
    _guess_extension,
    _is_valid_image_bytes,
    sanitize_filename,
)
from .http_client import HttpClient
from .models import IgDownloadResult, IgImageItem, IgPost, MemberInfo
from .providers import PROVIDER_CLASSES

logger = logging.getLogger(__name__)

STORYNAV_BASE = "https://storynavigation.com"
STORYNAV_CDN = "https://cdn.storynavigation.com/?"
STORYNAV_VIDEO_CDN = "https://stories-cdn.fun/"
INSNOOP_BASE = "https://insnoop.com"
INSNOOP_MEDIA_HOST = "p-w.insnoop.com"

_UTC8 = timezone(timedelta(hours=8))
_IG_LINK_RE = re.compile(r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{2,40})/?", re.I)
_IG_POST_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/(?:([A-Za-z0-9._]+)/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]{5,32})",
    re.I,
)
_IG_STORY_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?instagram\.com/stories/([A-Za-z0-9._]{2,40})(?:/(\d+))?",
    re.I,
)
_IG_HANDLE_RE = re.compile(r"^[A-Za-z0-9._]{2,40}$")
_INVISIBLE_SPACERS_RE = re.compile(r"[\ufe0e\ufe0f\u200b-\u200f\u2060\ufeff\u2800]+")
_CSRF_RE = re.compile(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', re.I)
_BOKUAO_PROFILE_LINK_RE = re.compile(
    r'href="(/feature/profile_[^"]+)"[^>]*>.*?<p\s+class="name">([^<]+)',
    re.S | re.I,
)
_PROFILE_POSTS_PROP_RE = re.compile(r'posts-prop="([^"]+)"', re.S)


def parse_profile_html_posts(html: str) -> list[dict[str, Any]]:
    """Extract the embedded post list (v-bind:posts-prop) from a storynavigation profile page.

    The profile JSON API lags right after a member publishes; the server-rendered profile
    HTML already carries the new shortcode, so we read it as a second, fresher source.
    """
    match = _PROFILE_POSTS_PROP_RE.search(html or "")
    if not match:
        return []
    try:
        data = json.loads(html_lib.unescape(match.group(1)))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]

# Group-level footer accounts & Instagram reserved paths to exclude when discovering personal member handles
EXCLUDED_IG_HANDLES = frozenset({
    "sakurazaka46jp",
    "sakurazaka46",
    "hinatazaka46",
    "hinatazaka46_official",
    "nogizaka46_official",
    "nogizaka46",
    "bokuao_official",
    "p",
    "reel",
    "reels",
    "tv",
    "stories",
    "explore",
    "accounts",
    "direct",
    "about",
    "legal",
    "developer",
    "sharer",
    "share",
})

# Official group Instagram accounts (for reference / optional quick browsing)
OFFICIAL_GROUP_IG_ACCOUNTS: dict[str, dict[str, str]] = {
    "sakurazaka46": {
        "site_id": "sakurazaka46",
        "name_zh": "樱坂46 官方 IG",
        "handle": "sakurazaka46jp",
        "profile_url": "https://www.instagram.com/sakurazaka46jp/",
    },
    "hinatazaka46": {
        "site_id": "hinatazaka46",
        "name_zh": "日向坂46 官方 IG",
        "handle": "hinatazaka46",
        "profile_url": "https://www.instagram.com/hinatazaka46/",
    },
    "nogizaka46": {
        "site_id": "nogizaka46",
        "name_zh": "乃木坂46 官方 IG",
        "handle": "nogizaka46_official",
        "profile_url": "https://www.instagram.com/nogizaka46_official/",
    },
    "bokuao": {
        "site_id": "bokuao",
        "name_zh": "仆青 官方 IG",
        "handle": "bokuao_official",
        "profile_url": "https://www.instagram.com/bokuao_official/",
    },
}


def _is_valid_mp4_header(head: bytes, content_type: str = "") -> bool:
    if not head or len(head) < 12:
        return False
    low_head = head[:256].lstrip().lower()
    if low_head.startswith((b"<!doctype", b"<html", b"{", b"[", b"<?xml")):
        return False
    if b"ftyp" in head[:32] or b"moov" in head[:32] or b"mdat" in head[:32]:
        return True
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct.startswith("video/") or ct in ("application/octet-stream", "application/download")


def _detect_image_mime(data: bytes, fallback: str = "image/jpeg") -> str:
    """Detect concrete image MIME type from magic bytes (e.g. when upstream serves application/download)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return fallback


def _find_existing_video(post_dir: Path, prefix: str) -> Path | None:
    for ext in (".mp4", ".mov", ".m4v", ".webm"):
        cand = post_dir / f"{prefix}{ext}"
        if cand.exists() and cand.is_file() and cand.stat().st_size >= 4096:
            return cand
    return None


def decode_ig_b64_url(raw: str) -> tuple[str, str]:
    """
    Given either a plain https:// URL or a base64-encoded URL from storynavigation,
    return (plain_url, b64_url).
    """
    s = (raw or "").strip()
    if not s:
        return "", ""
    if s.startswith(("http://", "https://")):
        b64 = base64.b64encode(s.encode("utf-8")).decode("ascii")
        return s, b64
    try:
        pad = "=" * ((4 - len(s) % 4) % 4)
        decoded = base64.b64decode(s + pad).decode("utf-8", errors="ignore").strip()
        if decoded.startswith(("http://", "https://")):
            return decoded, s
    except Exception:
        pass
    return "", s


def normalize_ig_datetime(raw: Any) -> str:
    """
    Normalize Instagram timestamps into 'YYYY-MM-DD HH:MM' (UTC+8):
    - '20 November 2026 09:17:49' (storynavigation UTC format)
    - Unix epoch seconds or 13-digit milliseconds int/float (insnoop / official IG API)
    - ISO-8601 strings
    """
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (int, float)) and raw > 1_000_000_000:
        ts_val = float(raw) / 1000.0 if float(raw) > 10_000_000_000 else float(raw)
        dt = datetime.fromtimestamp(ts_val, tz=timezone.utc).astimezone(_UTC8)
        return dt.strftime("%Y-%m-%d %H:%M")
    s = str(raw).strip()
    if not s:
        return ""
    if s.isdigit() and len(s) >= 10:
        try:
            ts_val = int(s[:13]) / 1000.0 if len(s) >= 13 else float(int(s[:10]))
            dt = datetime.fromtimestamp(ts_val, tz=timezone.utc).astimezone(_UTC8)
            return dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    for fmt in (
        "%d %B %Y %H:%M:%S",
        "%d %b %Y %H:%M:%S",
        "%d %B %Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    ):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).astimezone(_UTC8)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(_UTC8)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s[:16]


def extract_member_instagram_handle(html: str) -> str:
    """Extract a member's personal official Instagram handle from her official profile HTML."""
    for m in _IG_LINK_RE.finditer(html or ""):
        handle = m.group(1).strip().strip("/").rstrip(".")
        if not handle or handle.lower() in EXCLUDED_IG_HANDLES:
            continue
        if _IG_HANDLE_RE.match(handle):
            return handle
    return ""


def parse_ig_post_url(url: str) -> tuple[str, str]:
    """Parse an Instagram post/reel URL into (handle_hint, shortcode)."""
    m = _IG_POST_URL_RE.search((url or "").strip())
    if not m:
        return "", ""
    handle = (m.group(1) or "").strip()
    if handle.lower() in EXCLUDED_IG_HANDLES:
        handle = ""
    return handle, m.group(2).strip()


def parse_ig_story_url(url: str) -> tuple[str, str]:
    """Parse an Instagram Stories URL into (handle, story_id)."""
    m = _IG_STORY_URL_RE.search((url or "").strip())
    if not m:
        return "", ""
    handle = (m.group(1) or "").strip()
    if not handle or handle.lower() in ("highlights",) or not _IG_HANDLE_RE.match(handle):
        return "", ""
    return handle, (m.group(2) or "").strip()


def clean_ig_handle(raw: str) -> str:
    s = (raw or "").strip()
    m = _IG_LINK_RE.search(s)
    if m:
        s = m.group(1)
    s = s.lstrip("@").strip().strip("/")
    if "/" in s:
        s = s.split("/")[0]
    s = s.split("?")[0].strip()
    return s if _IG_HANDLE_RE.match(s) else ""


_IG_SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def normalize_ig_shortcode(raw: str) -> str:
    """Convert numeric Instagram media IDs into canonical base64url shortcodes."""
    s = str(raw or "").strip()
    if not s or not s.isdigit():
        return s
    n = int(s)
    if n <= 0:
        return s
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n, 64)
        chars.append(_IG_SHORTCODE_ALPHABET[rem])
    return "".join(reversed(chars))


class InstagramClient:
    """
    Discovers official member Instagram accounts directly from group websites,
    fetches member Instagram posts (with full carousels), proxies/caches images,
    and downloads original full-resolution photos locally (matching Blog grabber UX).
    """

    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config
        self._sn_lock = threading.Lock()
        self._sn_session: requests.Session | None = None
        self._sn_csrf: str = ""
        self._sn_csrf_ts: float = 0.0
        self._sn_last_req_ts: float = 0.0
        self._sn_proxy_sig: str = ""
        self._insnoop_lock = threading.Lock()
        self._insnoop_last_req_ts: float = 0.0
        self._medias_lock = threading.Lock()
        self._medias_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._official_api_down_until: float = 0.0
        self._ig_auth_lock = threading.Lock()
        self._ig_login_lock = threading.Lock()
        self._ig_login_in_progress = False
        self._ig_direct_last_req_ts: float = 0.0

    # ---- Persistent Instagram Session Auth (Playwright) ----
    @property
    def ig_auth_file(self) -> Path:
        return self.config.path.parent / "ig_auth.json"

    @property
    def ig_profile_dir(self) -> Path:
        p = self.config.path.parent / "ig_profile"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def ig_following_file(self) -> Path:
        return self.config.path.parent / "ig_following.json"

    def load_my_following_accounts(self) -> list[dict[str, Any]]:
        if not self.ig_following_file.exists():
            return []
        try:
            data = json.loads(self.ig_following_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def save_my_following_accounts(self, accounts: list[dict[str, Any]]) -> None:
        self.ig_following_file.parent.mkdir(parents=True, exist_ok=True)
        self.ig_following_file.write_text(json.dumps(accounts, ensure_ascii=False, indent=2), encoding="utf-8")

    def fetch_my_following_accounts(self, max_users: int = 200) -> dict[str, Any]:
        """Fetch the logged-in user's Instagram following list via headless persistent Playwright."""
        auth = self.load_ig_auth()
        uid = str(auth.get("ds_user_id") or "").strip()
        if not uid:
            return {"ok": False, "message": "请先点击「🔑 IG 凭证」登录你的 Instagram 账号"}
        if not self._ig_login_lock.acquire(blocking=False):
            return {"ok": False, "message": "IG 浏览器会话正忙，请稍后重试"}
        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                last_err: Exception | None = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.ig_profile_dir),
                            "headless": True,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        if proxy_url:
                            kwargs["proxy"] = {"server": proxy_url}
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception as exc:
                        last_err = exc
                        continue
                if context is None:
                    return {"ok": False, "message": f"无法启动无头浏览器：{last_err}"}
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=30000)
                    js = """
                    async ([uid, maxUsers]) => {
                        const out = [];
                        let nextMaxId = "";
                        for (let i = 0; i < 5 && out.length < maxUsers; i++) {
                            const qs = nextMaxId ? ("&max_id=" + encodeURIComponent(nextMaxId)) : "";
                            const url = "/api/v1/friendships/" + uid + "/following/?count=100" + qs;
                            const r = await fetch(url, {
                                headers: { "x-ig-app-id": "936619743392459", "x-requested-with": "XMLHttpRequest" }
                            });
                            if (!r.ok) {
                                return { ok: false, status: r.status, users: out };
                            }
                            const j = await r.json();
                            const users = j.users || [];
                            for (const u of users) {
                                if (u && u.username) {
                                    out.push({
                                        handle: String(u.username),
                                        full_name: String(u.full_name || ""),
                                        avatar_url: String(u.profile_pic_url || ""),
                                        pk: String(u.pk || u.id || ""),
                                    });
                                }
                            }
                            if (!j.next_max_id || !users.length) break;
                            nextMaxId = String(j.next_max_id);
                        }
                        return { ok: true, status: 200, users: out };
                    }
                    """
                    res = page.evaluate(js, [uid, int(max_users)])
                    if not isinstance(res, dict) or not res.get("ok"):
                        st = res.get("status") if isinstance(res, dict) else 0
                        if st == 401:
                            self.mark_ig_auth_expired()
                        return {"ok": False, "message": f"获取关注列表失败（HTTP {st}）"}
                    users = res.get("users") or []
                    dedup: list[dict[str, Any]] = []
                    seen: set[str] = set()
                    for u in users:
                        h = clean_ig_handle(u.get("handle", ""))
                        if not h or h.lower() in seen:
                            continue
                        seen.add(h.lower())
                        dedup.append(
                            {
                                "handle": h,
                                "full_name": str(u.get("full_name") or "").strip(),
                                "avatar_url": str(u.get("avatar_url") or "").strip(),
                                "pk": str(u.get("pk") or ""),
                                "profile_url": f"https://www.instagram.com/{h}/",
                            }
                        )
                    self.save_my_following_accounts(dedup)
                    return {"ok": True, "count": len(dedup), "accounts": dedup}
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            logger.warning("fetch_my_following_accounts failed: %s", exc)
            return {"ok": False, "message": f"拉取关注列表异常：{exc}"}
        finally:
            self._ig_login_lock.release()

    def _graphql_media_to_igpost(
        self,
        m: dict[str, Any],
        *,
        site_id: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
        fallback_handle: str = "",
    ) -> IgPost | None:
        if not isinstance(m, dict):
            return None
        user = m.get("user") or {}
        uname = clean_ig_handle(str(user.get("username") or fallback_handle or ""))
        sc = normalize_ig_shortcode(str(m.get("code") or m.get("pk") or ""))
        if not sc or not uname:
            return None
        full_name = str(user.get("full_name") or "").strip() or f"@{uname}"
        cap_obj = m.get("caption") or {}
        caption = str(cap_obj.get("text") or "").strip() if isinstance(cap_obj, dict) else ""
        published_at = normalize_ig_datetime(m.get("taken_at"))

        def _best_img(obj: dict[str, Any]) -> str:
            cands = ((obj.get("image_versions2") or {}).get("candidates")) or []
            if cands and isinstance(cands[0], dict):
                return str(cands[0].get("url") or "").strip()
            return ""

        def _best_vid(obj: dict[str, Any]) -> str:
            vids = obj.get("video_versions") or []
            if vids and isinstance(vids[0], dict):
                return str(vids[0].get("url") or "").strip()
            return ""

        carousel = m.get("carousel_media") or []
        media_items: list[IgImageItem] = []
        image_urls: list[str] = []
        video_count = 0
        cover_url = _best_img(m)
        video_url = _best_vid(m)

        if carousel and isinstance(carousel, list):
            post_type = "carousel"
            for cm in carousel:
                if not isinstance(cm, dict):
                    continue
                iu = _best_img(cm)
                vu = _best_vid(cm)
                is_v = bool(vu or cm.get("media_type") == 2)
                if iu or vu:
                    image_urls.append(iu)
                    if is_v:
                        video_count += 1
                        if not video_url and vu:
                            video_url = vu
                    media_items.append(
                        IgImageItem(
                            site_id=site_id,
                            shortcode=sc,
                            idx=len(image_urls),
                            url=iu,
                            is_video=is_v,
                            video_url=vu,
                        )
                    )
            if not cover_url and image_urls:
                cover_url = image_urls[0]
        else:
            is_v = bool(video_url or m.get("media_type") == 2)
            post_type = "video" if is_v else "image"
            if is_v:
                video_count = 1
            if cover_url or video_url:
                image_urls = [cover_url] if cover_url else []
                media_items = [
                    IgImageItem(
                        site_id=site_id,
                        shortcode=sc,
                        idx=1,
                        url=cover_url,
                        is_video=is_v,
                        video_url=video_url,
                    )
                ]

        return IgPost(
            site_id=site_id,
            shortcode=sc,
            handle=uname,
            url=f"https://www.instagram.com/p/{sc}/",
            post_type=post_type,
            caption=caption,
            published_at=published_at,
            member_id=member_id or uname,
            member_name_ja=member_name_ja or full_name,
            member_name_zh=member_name_zh or full_name,
            cover_url=cover_url,
            video_url=video_url,
            image_urls=image_urls,
            images=media_items,
            video_count=video_count,
            likes_count=int(m.get("like_count") or 0),
            comments_count=int(m.get("comment_count") or 0),
        )

    def fetch_profiles_via_playwright(
        self,
        targets_meta: list[dict[str, str]],
        stop_event: threading.Event | None = None,
        on_member: Any = None,
    ) -> dict[str, list[IgPost]]:
        """Batch-fetch real-time member IG timelines in ONE headless WebView session via GraphQL interception."""
        auth = self.load_ig_auth()
        if not auth.get("ds_user_id") or auth.get("expired"):
            return {}
        clean_targets: list[dict[str, str]] = []
        meta_by_handle: dict[str, dict[str, str]] = {}
        for t in targets_meta:
            h = clean_ig_handle(t.get("handle") or "")
            if not h or h.lower() in meta_by_handle:
                continue
            item = {**t, "handle": h}
            meta_by_handle[h.lower()] = item
            clean_targets.append(item)
        if not clean_targets:
            return {}
        if not self._ig_login_lock.acquire(blocking=False):
            return {}

        posts_by_handle: dict[str, list[IgPost]] = {}
        seen_by_handle: dict[str, set[str]] = {}
        current_handle = ""

        def _on_resp(r: Any) -> None:
            url = r.url or ""
            if "/api/graphql" not in url and "/graphql/query" not in url:
                return
            try:
                j = r.json()
                conn = (j.get("data") or {}).get("xdt_api__v1__feed__user_timeline_graphql_connection") or {}
                edges = conn.get("edges") or []
                if not edges:
                    return
                for edge in edges:
                    node = edge.get("node") if isinstance(edge, dict) else None
                    if not isinstance(node, dict):
                        continue
                    uname = clean_ig_handle(str(((node.get("user") or {}).get("username")) or current_handle or ""))
                    if not uname:
                        continue
                    hl = uname.lower()
                    meta = meta_by_handle.get(hl) or meta_by_handle.get(current_handle.lower(), {})
                    post = self._graphql_media_to_igpost(
                        node,
                        site_id=meta.get("site_id") or "sakurazaka46",
                        member_id=meta.get("member_id") or "",
                        member_name_ja=meta.get("member_name_ja") or "",
                        member_name_zh=meta.get("member_name_zh") or "",
                        fallback_handle=uname,
                    )
                    if post is None:
                        continue
                    key = hl if hl in meta_by_handle else current_handle.lower()
                    if not key:
                        key = hl
                    s_codes = seen_by_handle.setdefault(key, set())
                    if post.shortcode not in s_codes:
                        s_codes.add(post.shortcode)
                        posts_by_handle.setdefault(key, []).append(post)
            except Exception:
                pass

        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.ig_profile_dir),
                            "headless": True,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        if proxy_url:
                            kwargs["proxy"] = {"server": proxy_url}
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception:
                        continue
                if context is None:
                    return {}
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.route(
                        "**/*",
                        lambda route: route.abort()
                        if route.request.resource_type in ("image", "media", "font")
                        else route.continue_(),
                    )
                    page.on("response", _on_resp)
                    for idx_t, tgt in enumerate(clean_targets):
                        if stop_event is not None and stop_event.is_set():
                            break
                        current_handle = tgt["handle"]
                        hl = current_handle.lower()
                        try:
                            page.goto(
                                f"https://www.instagram.com/{current_handle}/",
                                wait_until="domcontentloaded",
                                timeout=20000,
                            )
                            for _ in range(25):
                                if hl in posts_by_handle:
                                    break
                                if stop_event is not None and stop_event.is_set():
                                    break
                                page.wait_for_timeout(180)
                        except Exception as exc:
                            logger.debug("IG WebView profile visit failed for @%s: %s", current_handle, exc)
                        if on_member is not None:
                            try:
                                on_member(idx_t + 1, len(clean_targets), tgt, posts_by_handle.get(hl, []))
                            except Exception:
                                pass
                        page.wait_for_timeout(200)

                    # Refresh cookie state while browser is open
                    try:
                        cks = context.cookies(["https://www.instagram.com"])
                        ck_map = {c.get("name"): c.get("value") for c in cks if c.get("name") and c.get("value")}
                        if ck_map.get("sessionid") and ck_map.get("ds_user_id"):
                            auth["cookie_header"] = "; ".join(f"{k}={v}" for k, v in ck_map.items())
                            if ck_map.get("csrftoken"):
                                auth["csrftoken"] = ck_map["csrftoken"]
                            auth["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            auth["expired"] = False
                            self.save_ig_auth(auth)
                        elif auth.get("ds_user_id"):
                            self.mark_ig_auth_expired()
                    except Exception:
                        pass
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            logger.warning("IG batch WebView fetch failed: %s", exc)
        finally:
            self._ig_login_lock.release()

        for plist in posts_by_handle.values():
            plist.sort(key=lambda x: (x.published_at or "", x.shortcode), reverse=True)
        return posts_by_handle

    def fetch_following_feed_posts(self, scroll_rounds: int = 3) -> list[IgPost]:
        """Capture latest posts from the logged-in user's Instagram Following feed via headless Playwright."""
        auth = self.load_ig_auth()
        if not auth.get("ds_user_id"):
            raise RuntimeError("请先点击「🔑 凭证」登录你的 Instagram 账号")
        if not self._ig_login_lock.acquire(blocking=False):
            raise RuntimeError("IG 浏览器会话正忙，请稍后重试")

        raw_medias: list[dict[str, Any]] = []
        seen_codes: set[str] = set()

        def _on_resp(r: Any) -> None:
            url = r.url or ""
            if "/api/graphql" not in url and "/graphql/query" not in url:
                return
            try:
                j = r.json()
                conn = (j.get("data") or {}).get("xdt_api__v1__feed__timeline__connection") or {}
                for edge in conn.get("edges") or []:
                    node = edge.get("node") if isinstance(edge, dict) else None
                    media = (node or {}).get("media") if isinstance(node, dict) else None
                    if not isinstance(media, dict):
                        continue
                    code = normalize_ig_shortcode(str(media.get("code") or media.get("pk") or ""))
                    user = media.get("user") or {}
                    uname = clean_ig_handle(str(user.get("username") or ""))
                    if not code or not uname or code in seen_codes:
                        continue
                    seen_codes.add(code)
                    raw_medias.append(media)
            except Exception:
                pass

        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                last_err: Exception | None = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.ig_profile_dir),
                            "headless": True,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        if proxy_url:
                            kwargs["proxy"] = {"server": proxy_url}
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception as exc:
                        last_err = exc
                        continue
                if context is None:
                    raise RuntimeError(f"无法启动无头浏览器：{last_err}")
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.on("response", _on_resp)
                    page.goto("https://www.instagram.com/?variant=following", wait_until="domcontentloaded", timeout=35000)
                    page.wait_for_timeout(4500)
                    for _ in range(max(1, min(int(scroll_rounds), 15))):
                        page.evaluate("window.scrollBy(0, 2400)")
                        page.wait_for_timeout(1800)
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        finally:
            self._ig_login_lock.release()

        posts: list[IgPost] = []
        for m in raw_medias:
            post = self._graphql_media_to_igpost(m, site_id="following")
            if post is not None:
                posts.append(post)
        posts.sort(key=lambda x: x.published_at or "", reverse=True)
        return posts

    def load_ig_auth(self) -> dict[str, Any]:
        with self._ig_auth_lock:
            if not self.ig_auth_file.exists():
                return {}
            try:
                data = json.loads(self.ig_auth_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_ig_auth(self, auth: dict[str, Any]) -> None:
        with self._ig_auth_lock:
            self.ig_auth_file.parent.mkdir(parents=True, exist_ok=True)
            self.ig_auth_file.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")

    def clear_ig_auth(self) -> None:
        with self._ig_auth_lock:
            if self.ig_auth_file.exists():
                self.ig_auth_file.unlink(missing_ok=True)

    def _emit_risk(self, kind: str, detail: str = "") -> None:
        cb = getattr(self, "_risk_cb", None)
        if cb:
            try:
                cb("instagram", kind, detail)
            except Exception:
                pass

    def mark_ig_auth_expired(self) -> None:
        auth = self.load_ig_auth()
        if auth:
            auth["expired"] = True
            self.save_ig_auth(auth)
        self._emit_risk("auth_expired", "Instagram 登录凭证已失效")

    def ig_auth_status(self) -> dict[str, Any]:
        auth = self.load_ig_auth()
        has_sess = bool(auth.get("cookie_header") and auth.get("ds_user_id"))
        return {
            "logged_in": has_sess,
            "ds_user_id": auth.get("ds_user_id", ""),
            "updated_at": auth.get("updated_at", ""),
            "expired": bool(auth.get("expired", False)),
            "login_in_progress": self._ig_login_in_progress,
        }

    def keepalive_ig_session(self) -> bool:
        """Lightly visit instagram.com with the persistent profile to refresh cookies & keep session alive."""
        auth = self.load_ig_auth()
        if not auth.get("cookie_header") or auth.get("expired"):
            return False
        if not self._ig_login_lock.acquire(blocking=False):
            return False
        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.ig_profile_dir),
                            "headless": True,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        if proxy_url:
                            kwargs["proxy"] = {"server": proxy_url}
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception:
                        continue
                if context is None:
                    return False
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(3000)
                    cks = context.cookies(["https://www.instagram.com"])
                    ck_map = {c["name"]: c["value"] for c in cks if c.get("name")}
                    if ck_map.get("sessionid") and ck_map.get("ds_user_id"):
                        auth["cookie_header"] = "; ".join(f"{k}={v}" for k, v in ck_map.items())
                        auth["ds_user_id"] = ck_map.get("ds_user_id", auth.get("ds_user_id", ""))
                        if ck_map.get("csrftoken"):
                            auth["csrftoken"] = ck_map["csrftoken"]
                        auth["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        auth["expired"] = False
                        self.save_ig_auth(auth)
                        return True
                    self.mark_ig_auth_expired()
                    return False
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("IG keepalive failed: %s", exc)
            return False
        finally:
            self._ig_login_lock.release()

    def login_ig_interactive(self, timeout_seconds: int = 300) -> dict[str, Any]:
        """Launch a visible persistent Edge/Chrome window for Instagram login and save cookies."""
        if not self._ig_login_lock.acquire(blocking=False):
            return {"ok": False, "message": "IG 登录窗口已在运行中，请在弹出的浏览器中完成登录"}
        self._ig_login_in_progress = True
        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                last_err: Exception | None = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.ig_profile_dir),
                            "headless": False,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        if proxy_url:
                            kwargs["proxy"] = {"server": proxy_url}
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception as exc:
                        last_err = exc
                        continue

                if context is None:
                    return {"ok": False, "message": f"无法启动浏览器：{last_err}"}

                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded", timeout=60000)

                    deadline = time.time() + max(30, timeout_seconds)
                    saved_cookies: list[dict[str, Any]] = []
                    while time.time() < deadline:
                        if not context.pages:
                            break
                        try:
                            cks = context.cookies(["https://www.instagram.com"])
                            ck_map = {c["name"]: c["value"] for c in cks if c.get("name")}
                            if ck_map.get("sessionid") and ck_map.get("ds_user_id"):
                                saved_cookies = cks
                                page.wait_for_timeout(1500)
                                break
                        except Exception:
                            pass
                        page.wait_for_timeout(800)

                    if not saved_cookies:
                        return {"ok": False, "message": "未检测到 IG 登录 Cookie（可能已关闭窗口或超时）"}

                    ck_map = {c["name"]: c["value"] for c in saved_cookies if c.get("name")}
                    cookie_header = "; ".join(f"{k}={v}" for k, v in ck_map.items())
                    ua = ""
                    try:
                        ua = str(page.evaluate("() => navigator.userAgent") or "")
                    except Exception:
                        pass
                    auth_data = {
                        "cookie_header": cookie_header,
                        "ds_user_id": ck_map.get("ds_user_id", ""),
                        "csrftoken": ck_map.get("csrftoken", ""),
                        "user_agent": ua,
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "expired": False,
                    }
                    self.save_ig_auth(auth_data)
                    self._official_api_down_until = 0.0
                    return {"ok": True, "message": "IG 登录成功，已启用高速直连模式", "updated_at": auth_data["updated_at"]}
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except ImportError:
            return {"ok": False, "message": "未安装 playwright，请先运行 pip install playwright"}
        except Exception as exc:
            logger.warning("IG interactive login failed: %s", exc)
            return {"ok": False, "message": f"IG 登录失败：{exc}"}
        finally:
            self._ig_login_in_progress = False
            self._ig_login_lock.release()

    # ---- Official Website Handle Discovery ----
    def _fetch_bokuao_profile_map(self, bypass_cache: bool = False) -> dict[str, str]:
        """Return mapping from compact Japanese name -> full bokuao profile detail URL."""
        try:
            html = self.http.get_text(
                "https://bokuao.com/feature/profile",
                cache_category="html_artist",
                bypass_cache=bypass_cache,
            )
        except Exception as exc:
            logger.debug("Failed fetching bokuao profile index: %s", exc)
            return {}
        out: dict[str, str] = {}
        for href, raw_name in _BOKUAO_PROFILE_LINK_RE.findall(html or ""):
            compact = re.sub(r"[\s\u3000]+", "", raw_name)
            if compact:
                out[compact] = urljoin("https://bokuao.com", href)
        return out

    def official_profile_url(
        self,
        member: MemberInfo,
        bokuao_map: dict[str, str] | None = None,
    ) -> str:
        sid = member.site_id
        mid = member.member_id
        if sid == "sakurazaka46":
            return f"https://sakurazaka46.com/s/s46/artist/{mid}?ima=0000"
        if sid == "hinatazaka46":
            if mid in ("000", "00"):
                return ""
            return f"https://www.hinatazaka46.com/s/official/artist/{mid}?ima=0000"
        if sid == "nogizaka46":
            return f"https://www.nogizaka46.com/s/n46/artist/{mid}?ima=0000"
        if sid == "bokuao":
            compact = re.sub(r"[\s\u3000]+", "", member.name_ja or "")
            if bokuao_map is None:
                bokuao_map = self._fetch_bokuao_profile_map()
            return bokuao_map.get(compact, "")
        return ""

    def discover_member_handle(
        self,
        member: MemberInfo,
        bokuao_map: dict[str, str] | None = None,
        bypass_cache: bool = False,
    ) -> str:
        url = self.official_profile_url(member, bokuao_map=bokuao_map)
        if not url:
            return ""
        try:
            html = self.http.get_text(
                url,
                timeout=15.0,
                cache_category="html_artist",
                bypass_cache=bypass_cache,
            )
            return extract_member_instagram_handle(html)
        except Exception as exc:
            logger.debug("IG handle probe failed for %s (%s): %s", member.member_key, url, exc)
            return ""

    def discover_handles_batch(
        self,
        members: list[MemberInfo],
        bypass_cache: bool = False,
        max_workers: int = 6,
    ) -> dict[tuple[str, str], str]:
        """Discover official personal Instagram handles across all given members in parallel."""
        if not members:
            return {}
        bokuao_map = (
            self._fetch_bokuao_profile_map(bypass_cache=bypass_cache)
            if any(m.site_id == "bokuao" for m in members)
            else {}
        )
        found: dict[tuple[str, str], str] = {}

        def _one(m: MemberInfo) -> tuple[tuple[str, str], str]:
            h = self.discover_member_handle(m, bokuao_map=bokuao_map, bypass_cache=bypass_cache)
            return (m.site_id, m.member_id), h

        with ThreadPoolExecutor(max_workers=min(max_workers, max(1, len(members)))) as pool:
            for key, handle in pool.map(_one, members):
                found[key] = handle
        return found

    @staticmethod
    def extract_profile_details(html: str) -> dict[str, Any]:
        """Extract birthday (YYYY-MM-DD), height_cm, blood_type, birthplace, constellation from official profile HTML."""
        out: dict[str, Any] = {}
        if not html:
            return out
        from .html_dom import parse_html

        doc = parse_html(html)
        pairs: list[tuple[str, str]] = []
        # 1. <dt>label</dt><dd>val</dd> (Sakurazaka46)
        dts = doc.find_all("dt")
        for dt in dts:
            k = re.sub(r"\s+", "", dt.get_text())
            if dt.parent:
                # find next dd sibling
                found_dt = False
                for ch in dt.parent.children:
                    if ch is dt:
                        found_dt = True
                    elif found_dt and getattr(ch, "tag", "") == "dd":
                        pairs.append((k, re.sub(r"\s+", " ", ch.get_text(" ", strip=True))))
                        break
        # 2. <td class="c-member__info-td__name">label</td><td>val</td> (Hinatazaka46)
        for tr in doc.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) >= 2:
                pairs.append((re.sub(r"\s+", "", tds[0].get_text()), re.sub(r"\s+", " ", tds[1].get_text(" ", strip=True))))
        # 3. <li><span class="data">label</span>val</li> (Bokuao)
        for li in doc.find_all("li"):
            sp = li.find("span", class_="data")
            if sp:
                k = re.sub(r"\s+", "", sp.get_text())
                full = re.sub(r"\s+", " ", li.get_text(" ", strip=True))
                v = full.removeprefix(sp.get_text(" ", strip=True)).strip()
                pairs.append((k, v))

        for k, v in pairs:
            if not v or v in ("-", "―", "非公開"):
                continue
            if "生年月日" in k and "birthday" not in out:
                m_bd = re.search(r"(19\d{2}|20\d{2})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})", v)
                if m_bd:
                    out["birthday"] = f"{int(m_bd.group(1)):04d}-{int(m_bd.group(2)):02d}-{int(m_bd.group(3)):02d}"
            elif "身長" in k and "height_cm" not in out:
                m_h = re.search(r"(\d{3}(?:\.\d+)?)", v)
                if m_h:
                    out["height_cm"] = float(m_h.group(1))
            elif "血液型" in k and "blood_type" not in out:
                out["blood_type"] = v.replace("型", "").strip()
            elif "出身地" in k and "birthplace" not in out:
                out["birthplace"] = v.strip()
            elif "星座" in k and "constellation" not in out:
                out["constellation"] = v.strip()
        return out

    def discover_profiles_batch(
        self,
        members: list[MemberInfo],
        bypass_cache: bool = False,
        max_workers: int = 8,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Fetch official profile metadata (birthday, height, blood type, birthplace, constellation) in parallel."""
        if not members:
            return {}
        bokuao_map = (
            self._fetch_bokuao_profile_map(bypass_cache=bypass_cache)
            if any(m.site_id == "bokuao" for m in members)
            else {}
        )
        found: dict[tuple[str, str], dict[str, Any]] = {}

        def _one(m: MemberInfo) -> tuple[tuple[str, str], dict[str, Any]]:
            url = self.official_profile_url(m, bokuao_map=bokuao_map)
            if not url:
                return (m.site_id, m.member_id), {}
            try:
                html = self.http.get_text(
                    url,
                    timeout=15.0,
                    cache_category="html_artist",
                    bypass_cache=bypass_cache,
                )
                return (m.site_id, m.member_id), self.extract_profile_details(html)
            except Exception:
                return (m.site_id, m.member_id), {}

        with ThreadPoolExecutor(max_workers=min(max_workers, max(1, len(members)))) as pool:
            for key, prof in pool.map(_one, members):
                if prof:
                    found[key] = prof
        return found

    # ---- StoryNavigation Public Endpoint Session (Zero-CAPTCHA) ----
    def _reset_sn_session(self) -> None:
        if self._sn_session is not None:
            try:
                self._sn_session.close()
            except Exception:
                pass
        self._sn_session = None
        self._sn_csrf = ""
        self._sn_csrf_ts = 0.0

    def _ensure_sn_session(self, force_refresh: bool = False) -> tuple[requests.Session, str]:
        proxy = str(self.config.get("http_proxy", default="") or "").strip()
        if (
            force_refresh
            or self._sn_session is None
            or not self._sn_csrf
            or proxy != self._sn_proxy_sig
            or (time.monotonic() - self._sn_csrf_ts) > 1200.0
        ):
            self._reset_sn_session()
            sess = requests.Session()
            sess.headers.update({
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9,ja;q=0.8",
            })
            if proxy:
                sess.proxies = {"http": proxy, "https": proxy}
            resp = sess.get(f"{STORYNAV_BASE}/", timeout=15.0)
            resp.raise_for_status()
            m = _CSRF_RE.search(resp.text)
            if not m:
                raise RuntimeError("Instagram 数据源页面未返回 CSRF 令牌")
            self._sn_session = sess
            self._sn_csrf = m.group(1)
            self._sn_csrf_ts = time.monotonic()
            self._sn_proxy_sig = proxy
        assert self._sn_session is not None
        return self._sn_session, self._sn_csrf

    def _sn_post_json(self, endpoint: str, payload: dict[str, Any], referer_handle: str = "") -> Any:
        url = f"{STORYNAV_BASE}{endpoint}"
        last_err: Exception | None = None
        for attempt in range(1, 3):
            with self._sn_lock:
                sess, csrf = self._ensure_sn_session(force_refresh=(attempt > 1))
                # Gentle rate spacing so we never hammer upstream
                now = time.monotonic()
                wait = 1.0 - (now - self._sn_last_req_ts)
                if wait > 0:
                    time.sleep(wait)
                self._sn_last_req_ts = time.monotonic()
                headers = {
                    "Accept": "application/json, text/plain, */*",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-CSRF-TOKEN": csrf,
                    "Referer": (
                        f"{STORYNAV_BASE}/user/{referer_handle}"
                        if referer_handle
                        else f"{STORYNAV_BASE}/"
                    ),
                }
                try:
                    resp = sess.post(url, json=payload, headers=headers, timeout=22.0)
                    if resp.status_code in (403, 419, 429):
                        self._emit_risk("429" if resp.status_code == 429 else "blocked", f"IG 镜像源 {endpoint} 返回 HTTP {resp.status_code}")
                    if resp.status_code in (403, 419) and attempt == 1:
                        self._reset_sn_session()
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except Exception as exc:
                    last_err = exc
                    if attempt == 1:
                        self._reset_sn_session()
                        time.sleep(1.0)
        raise RuntimeError(f"请求 Instagram 数据接口 {endpoint} 失败: {last_err}")

    # ---- Parsing Helpers ----
    def parse_storynav_posts(
        self,
        raw_posts: list[dict[str, Any]],
        *,
        site_id: str,
        handle: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
    ) -> list[IgPost]:
        """Parse storynavigation post JSON list into normalized IgPost objects sorted newest-first."""
        parsed: list[IgPost] = []
        seen: set[str] = set()
        for item in raw_posts or []:
            if not isinstance(item, dict):
                continue
            shortcode = normalize_ig_shortcode(str(item.get("shortcode") or item.get("id") or ""))
            if not shortcode or shortcode in seen:
                continue
            seen.add(shortcode)

            post_type = str(item.get("type") or "").strip().lower()
            is_video = bool(item.get("isVideo") or item.get("is_video") or post_type == "video")
            if not post_type:
                post_type = "video" if is_video else "image"

            caption = str(item.get("caption") or "").strip()
            published_at = normalize_ig_datetime(item.get("createdTime") or item.get("taken_at_timestamp"))
            cover_plain, cover_b64 = decode_ig_b64_url(str(item.get("thumbnailUrl") or item.get("displayUrl") or ""))
            vid_plain, vid_b64 = decode_ig_b64_url(str(item.get("videoUrl") or item.get("video_url") or ""))

            image_urls: list[str] = []
            image_b64s: list[str] = []
            media_items: list[IgImageItem] = []
            video_count = 0
            sidecar = item.get("sidecarItems") or []
            if isinstance(sidecar, list) and sidecar:
                post_type = "sidecar"
                for sc in sidecar:
                    if not isinstance(sc, dict):
                        continue
                    raw_media = str(
                        sc.get("display_url")
                        or sc.get("displayUrl")
                        or sc.get("thumbnailUrl")
                        or sc.get("url")
                        or ""
                    )
                    plain_u, b64_u = decode_ig_b64_url(raw_media)
                    raw_sc_vid = str(sc.get("video_url") or sc.get("videoUrl") or "")
                    sc_vid_plain, sc_vid_b64 = decode_ig_b64_url(raw_sc_vid)
                    sc_is_vid = bool(
                        sc.get("is_video")
                        or sc.get("isVideo")
                        or str(sc.get("type") or "").lower() == "video"
                        or sc_vid_plain
                        or sc_vid_b64
                    )
                    if plain_u or b64_u or sc_vid_plain or sc_vid_b64:
                        eff_u = plain_u or (f"{STORYNAV_CDN}{b64_u}" if b64_u else "")
                        image_urls.append(eff_u)
                        image_b64s.append(b64_u)
                        if sc_is_vid:
                            video_count += 1
                            if not vid_plain and (sc_vid_plain or sc_vid_b64):
                                vid_plain, vid_b64 = sc_vid_plain, sc_vid_b64
                        media_items.append(
                            IgImageItem(
                                site_id=site_id,
                                shortcode=shortcode,
                                idx=len(image_urls),
                                url=eff_u,
                                b64_url=b64_u,
                                is_video=sc_is_vid,
                                video_url=sc_vid_plain,
                                video_b64=sc_vid_b64,
                            )
                        )

            if not image_urls and (cover_plain or cover_b64 or vid_plain or vid_b64):
                eff_cover = cover_plain or (f"{STORYNAV_CDN}{cover_b64}" if cover_b64 else "")
                image_urls = [eff_cover] if eff_cover else []
                image_b64s = [cover_b64] if eff_cover else []
                if is_video or vid_plain or vid_b64:
                    video_count = 1
                media_items = [
                    IgImageItem(
                        site_id=site_id,
                        shortcode=shortcode,
                        idx=1,
                        url=eff_cover,
                        b64_url=cover_b64,
                        is_video=bool(is_video or vid_plain or vid_b64),
                        video_url=vid_plain,
                        video_b64=vid_b64,
                    )
                ]
            elif is_video and video_count == 0:
                video_count = 1

            if not cover_plain and image_urls:
                cover_plain = image_urls[0]
            if not cover_b64 and image_b64s:
                cover_b64 = image_b64s[0]

            try:
                likes = int(item.get("likesCount") or 0)
            except (TypeError, ValueError):
                likes = 0
            try:
                comments = int(item.get("commentsCount") or 0)
            except (TypeError, ValueError):
                comments = 0

            parsed.append(
                IgPost(
                    site_id=site_id,
                    shortcode=shortcode,
                    handle=handle,
                    url=f"https://www.instagram.com/p/{shortcode}/",
                    post_type=post_type,
                    caption=caption,
                    published_at=published_at,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                    cover_url=cover_plain,
                    cover_b64=cover_b64,
                    image_urls=image_urls,
                    image_b64s=image_b64s,
                    video_url=vid_plain,
                    video_b64=vid_b64,
                    video_count=video_count,
                    likes_count=likes,
                    comments_count=comments,
                    images=media_items,
                )
            )

        # Sort chronologically newest-first so old pinned posts do not beat brand-new posts!
        parsed.sort(key=lambda p: (p.published_at or "", p.shortcode), reverse=True)
        return parsed

    def parse_official_web_profile(
        self,
        payload: dict[str, Any],
        *,
        site_id: str,
        handle: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
    ) -> list[IgPost]:
        """Parse official instagram.com/api/v1/users/web_profile_info/ JSON (used as proxy fallback)."""
        user = (payload.get("data") or {}).get("user") or {}
        edges = ((user.get("edge_owner_to_timeline_media") or {}).get("edges")) or []
        posts: list[IgPost] = []
        seen: set[str] = set()
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            sc = normalize_ig_shortcode(str(node.get("shortcode") or ""))
            if not sc or sc in seen:
                continue
            seen.add(sc)
            cap_edges = ((node.get("edge_media_to_caption") or {}).get("edges")) or []
            caption = ""
            if cap_edges and isinstance(cap_edges[0], dict):
                caption = str((cap_edges[0].get("node") or {}).get("text") or "").strip()
            published_at = normalize_ig_datetime(node.get("taken_at_timestamp"))
            is_video = bool(node.get("is_video"))
            typename = str(node.get("__typename") or "")
            cover_u = str(node.get("display_url") or node.get("thumbnail_src") or "").strip()
            vid_u = str(node.get("video_url") or "").strip()

            image_urls: list[str] = []
            image_b64s: list[str] = []
            media_items: list[IgImageItem] = []
            video_count = 0
            children = ((node.get("edge_sidecar_to_children") or {}).get("edges")) or []
            if children:
                post_type = "sidecar"
                for ch in children:
                    cn = ch.get("node") if isinstance(ch, dict) else None
                    if not isinstance(cn, dict):
                        continue
                    cu = str(cn.get("display_url") or "").strip()
                    cv = str(cn.get("video_url") or "").strip()
                    c_is_v = bool(cn.get("is_video") or cv)
                    if cu or cv:
                        p_u, b_u = decode_ig_b64_url(cu)
                        pv_u, bv_u = decode_ig_b64_url(cv)
                        image_urls.append(p_u)
                        image_b64s.append(b_u)
                        if c_is_v:
                            video_count += 1
                            if not vid_u and pv_u:
                                vid_u = pv_u
                        media_items.append(
                            IgImageItem(
                                site_id=site_id,
                                shortcode=sc,
                                idx=len(image_urls),
                                url=p_u,
                                b64_url=b_u,
                                is_video=c_is_v,
                                video_url=pv_u,
                                video_b64=bv_u,
                            )
                        )
            else:
                post_type = "video" if (is_video or "Video" in typename or vid_u) else "image"
                p_u, b_u = decode_ig_b64_url(cover_u)
                pv_u, bv_u = decode_ig_b64_url(vid_u)
                if p_u:
                    image_urls.append(p_u)
                    image_b64s.append(b_u)
                if post_type == "video":
                    video_count = 1
                if p_u or pv_u:
                    media_items.append(
                        IgImageItem(
                            site_id=site_id,
                            shortcode=sc,
                            idx=1,
                            url=p_u,
                            b64_url=b_u,
                            is_video=(post_type == "video"),
                            video_url=pv_u,
                            video_b64=bv_u,
                        )
                    )

            cover_plain, cover_b64 = decode_ig_b64_url(cover_u)
            vid_plain, vid_b64 = decode_ig_b64_url(vid_u)
            likes = int(((node.get("edge_liked_by") or {}).get("count")) or ((node.get("edge_media_preview_like") or {}).get("count")) or 0)
            comments = int(((node.get("edge_media_to_comment") or {}).get("count")) or 0)
            posts.append(
                IgPost(
                    site_id=site_id,
                    shortcode=sc,
                    handle=handle,
                    url=f"https://www.instagram.com/p/{sc}/",
                    post_type=post_type,
                    caption=caption,
                    published_at=published_at,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                    cover_url=cover_plain,
                    cover_b64=cover_b64,
                    image_urls=image_urls,
                    image_b64s=image_b64s,
                    video_url=vid_plain,
                    video_b64=vid_b64,
                    video_count=video_count,
                    likes_count=likes,
                    comments_count=comments,
                    images=media_items,
                )
            )
        posts.sort(key=lambda p: (p.published_at or "", p.shortcode), reverse=True)
        return posts

    def fetch_user_medias(
        self,
        handle: str,
        *,
        bypass_cache: bool = False,
        ttl_seconds: float = 60.0,
    ) -> list[dict[str, Any]]:
        """Return the freshest post list for a handle via /get-user-medias.

        This endpoint updates immediately after a member publishes (and ships sidecarItems
        inline), while /get-user-profile and the rendered profile page can lag for days on
        some accounts. Results are memoised briefly so refresh loops do not re-hit upstream.
        """
        clean = clean_ig_handle(handle)
        if not clean:
            return []
        key = clean.lower()
        now = time.monotonic()
        if not bypass_cache and ttl_seconds > 0:
            with self._medias_lock:
                hit = self._medias_cache.get(key)
            if hit and (now - hit[0]) < ttl_seconds:
                return [dict(item) for item in hit[1]]

        medias = self._sn_post_json("/get-user-medias", {"user_name": clean}, referer_handle=clean)
        if not isinstance(medias, list):
            return []
        items = [item for item in medias if isinstance(item, dict)]
        with self._medias_lock:
            self._medias_cache[key] = (time.monotonic(), [dict(item) for item in items])
        return items

    def fetch_official_posts(
        self,
        handle: str,
        *,
        site_id: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
    ) -> list[IgPost]:
        """Fetch posts straight from Instagram's public web profile API (needs a working proxy).

        Returns [] when no proxy is configured or the exit IP is rate-limited (HTTP 429), which
        is common for datacenter nodes; callers then fall back to the mirror endpoints.
        """
        clean = clean_ig_handle(handle)
        if not clean:
            return []
        auth = self.load_ig_auth()
        has_auth = bool(auth.get("cookie_header") and not auth.get("expired"))
        api_url = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={quote(clean)}"

        def _call_official(use_cookie: bool) -> list[IgPost]:
            req_headers: dict[str, str] = {
                "x-ig-app-id": "936619743392459",
                "Referer": f"https://www.instagram.com/{clean}/",
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
            }
            if use_cookie:
                # Gentle per-request pacing (1.2s min gap) to protect user IG account from anti-bot triggers
                gap = 1.2 - (time.monotonic() - self._ig_direct_last_req_ts)
                if gap > 0:
                    time.sleep(gap)
                self._ig_direct_last_req_ts = time.monotonic()
                req_headers["Cookie"] = str(auth["cookie_header"])
                if auth.get("csrftoken"):
                    req_headers["x-csrftoken"] = str(auth["csrftoken"])
                if auth.get("user_agent"):
                    req_headers["User-Agent"] = str(auth["user_agent"])
            resp = self.http._get_session(api_url).get(
                api_url,
                headers=req_headers,
                timeout=12.0,
            )
            if resp.status_code == 401 and use_cookie:
                self.mark_ig_auth_expired()
                raise PermissionError("IG 登录凭证已失效（HTTP 401）")
            if resp.status_code == 429:
                self._emit_risk("429", f"Instagram 官方接口 @{clean} 返回 HTTP 429")
                raise RuntimeError("Instagram 官方接口返回 429（当前节点被限流）")
            resp.raise_for_status()
            try:
                payload = resp.json()
            except Exception as exc:
                if use_cookie:
                    self.mark_ig_auth_expired()
                    raise PermissionError(f"Instagram 返回非 JSON（登录态可能已失效）：{exc}") from exc
                raise RuntimeError(f"Instagram 官方接口返回非 JSON：{exc}") from exc
            return self.parse_official_web_profile(
                payload,
                site_id=site_id,
                handle=clean,
                member_id=member_id,
                member_name_ja=member_name_ja,
                member_name_zh=member_name_zh,
            )

        if has_auth:
            try:
                return _call_official(use_cookie=True)
            except PermissionError as auth_exc:
                # Credential expired: still proactively try anonymous official API before falling back to mirrors
                logger.warning("IG @%s authenticated official API failed (%s); retrying anonymous official API", clean, auth_exc)
                self._last_fallback_warning = f"{auth_exc}，已尝试官方公开接口"
                return _call_official(use_cookie=False)

        # No valid credential (logged out or expired): proactively try anonymous official API first
        return _call_official(use_cookie=False)

    def fetch_profile_page_posts(
        self,
        handle: str,
        timeout: float = 18.0,
        bypass_cache: bool = False,
    ) -> list[dict[str, Any]]:
        """Read the server-rendered profile page and parse its embedded post list."""
        clean = clean_ig_handle(handle)
        if not clean:
            return []
        page = self.http.get_text(
            f"{STORYNAV_BASE}/user/{clean}",
            referer=f"{STORYNAV_BASE}/",
            timeout=timeout,
            cache_category="api",
            bypass_cache=bypass_cache,
        )
        return parse_profile_html_posts(page)

    def resolve_latest_post(
        self,
        handle: str,
        *,
        bypass_cache: bool = False,
    ) -> dict[str, Any]:
        """Ask every available mirror endpoint for this member's newest post and pick the freshest.

        The mirror's endpoints update independently: /get-user-medias is usually instant while
        /get-user-profile and the rendered profile page can trail for days. Querying all of them
        and keeping the newest gives the best available "latest link" without touching Instagram.
        """
        clean = clean_ig_handle(handle)
        result: dict[str, Any] = {
            "ok": False,
            "handle": clean,
            "shortcode": "",
            "url": "",
            "published_at": "",
            "source": "",
            "sources": [],
            "errors": [],
        }
        if not clean:
            result["errors"].append("无效的 Instagram 用户名")
            return result

        def _newest_of(items: list[dict[str, Any]]) -> tuple[str, str]:
            best_sc, best_time = "", ""
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                sc = str(item.get("id") or "").strip()
                if not sc:
                    continue
                ts = normalize_ig_datetime(item.get("createdTime") or item.get("taken_at_timestamp"))
                if not best_sc or (ts and ts > best_time):
                    best_sc, best_time = sc, ts
            return best_sc, best_time

        probes: list[tuple[str, Any]] = [
            ("get-user-medias", lambda: self.fetch_user_medias(clean, bypass_cache=bypass_cache)),
            ("get-user-profile", lambda: (self._sn_post_json(
                "/get-user-profile", {"userName": clean}, referer_handle=clean
            ) or {}).get("posts") or []),
            ("profile-page", lambda: self.fetch_profile_page_posts(clean, bypass_cache=bypass_cache)),
        ]

        best: dict[str, Any] | None = None
        for name, fetch in probes:
            items: list[dict[str, Any]] | None = None
            err_msg = ""
            for attempt in range(2):
                try:
                    items = fetch()
                    err_msg = ""
                    break
                except Exception as exc:
                    err_msg = str(exc)[:160]
                    if attempt == 0:
                        time.sleep(0.6)  # mirror occasionally answers 419/500 under bursts
            if items is None:
                result["sources"].append({"name": name, "ok": False, "error": err_msg, "newest": ""})
                result["errors"].append(f"{name}: {err_msg}")
                continue
            sc, ts = _newest_of(items)
            result["sources"].append(
                {"name": name, "ok": True, "newest": sc, "published_at": ts, "count": len(items or [])}
            )
            if not sc:
                continue
            if best is None or ts > best["published_at"]:
                best = {"shortcode": sc, "published_at": ts, "source": name}

        if not best:
            return result

        result.update(
            {
                "ok": True,
                "shortcode": best["shortcode"],
                "url": f"https://www.instagram.com/p/{best['shortcode']}/",
                "published_at": best["published_at"],
                "source": best["source"],
            }
        )
        return result

    def fetch_user_posts(
        self,
        handle: str,
        *,
        site_id: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
        bypass_cache: bool = False,
    ) -> list[IgPost]:
        """Fetch latest Instagram posts for a handle (cached in 10 GB DiskCache, zero-proxy friendly)."""
        clean = clean_ig_handle(handle)
        if not clean:
            raise ValueError(f"无效的 Instagram 用户名: {handle}")

        cache = getattr(self.http, "cache", None)
        api_ttl = max(30.0, float(self.config.get("instagram", "api_ttl_seconds", default=300)))
        stale_on_error = bool(self.config.get("cache", "stale_on_error", default=True))
        use_cache = bool(cache is not None and cache.enabled and api_ttl > 0)
        cache_key = f"IG:PROFILE:{clean.lower()}"

        if use_cache and not bypass_cache and cache is not None:
            hit = cache.get(cache_key)
            if hit is not None:
                cached_posts: list[IgPost] | None = None
                try:
                    cached_obj = json.loads(hit.data.decode("utf-8"))
                    src = cached_obj.get("source")
                    raw = cached_obj.get("data")
                    if src == "official":
                        cached_posts = self.parse_official_web_profile(
                            raw,
                            site_id=site_id,
                            handle=clean,
                            member_id=member_id,
                            member_name_ja=member_name_ja,
                            member_name_zh=member_name_zh,
                        )
                    else:
                        cached_posts = self.parse_storynav_posts(
                            raw,
                            site_id=site_id,
                            handle=clean,
                            member_id=member_id,
                            member_name_ja=member_name_ja,
                            member_name_zh=member_name_zh,
                        )
                except Exception:
                    cached_posts = None

                if cached_posts is not None:
                    # The cached list is only as fresh as whichever endpoint filled it.
                    # /get-user-medias is the fast one, so use its newest shortcode as the probe.
                    try:
                        medias = self.fetch_user_medias(clean)
                        newest_media = str(medias[0].get("id") or "").strip() if medias else ""
                        newest_cached = cached_posts[0].shortcode if cached_posts else ""
                        if not newest_media or newest_media == newest_cached:
                            return cached_posts
                        logger.info(
                            "IG @%s: /get-user-medias has newer post %s than cached %s; refetching",
                            clean,
                            newest_media,
                            newest_cached,
                        )
                    except Exception:
                        return cached_posts

        stale = cache.peek(cache_key) if (use_cache and cache is not None) else None
        last_err: Exception | None = None

        # Always try Instagram's official web_profile_info API first; if rate-limited/blocked and
        # user is logged in, use headless Playwright WebView GraphQL directly before mirror fallback.
        if time.monotonic() >= self._official_api_down_until:
            try:
                fast_posts = self.fetch_official_posts(
                    clean,
                    site_id=site_id,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                )
                if fast_posts:
                    logger.info("IG @%s: official API returned %d post(s)", clean, len(fast_posts))
                    return fast_posts
            except Exception as exc:
                self._official_api_down_until = time.monotonic() + 120.0
                logger.warning("IG official API failed for @%s: %s", clean, exc)

        ig_auth = self.load_ig_auth()
        if ig_auth.get("ds_user_id") and not ig_auth.get("expired"):
            wv_map = self.fetch_profiles_via_playwright(
                [
                    {
                        "handle": clean,
                        "site_id": site_id,
                        "member_id": member_id,
                        "member_name_ja": member_name_ja,
                        "member_name_zh": member_name_zh,
                    }
                ]
            )
            wv_posts = wv_map.get(clean.lower()) or []
            if wv_posts:
                logger.info("IG @%s: Playwright WebView returned %d post(s)", clean, len(wv_posts))
                return wv_posts
            self._last_fallback_warning = "IG WebView 暂未捕获到动态，已自动回退镜像源"

        # Primary: storynavigation.com public JSON API (works directly in CN without proxy or CAPTCHA)
        try:
            dp = self._sn_post_json("/get-user-profile", {"userName": clean}, referer_handle=clean)
            if not isinstance(dp, dict) or not dp.get("found"):
                raise RuntimeError(f"未找到 Instagram 账号 @{clean}")
            if dp.get("isPrivate"):
                raise RuntimeError(f"Instagram 账号 @{clean} 为私密账号，无法抓取")
            acc = dp.get("accountInfo") or {}
            returned_user = str(acc.get("username") or "").strip().lower()
            if returned_user and returned_user != clean.lower():
                raise RuntimeError(f"Instagram 数据源返回了不匹配的账号 (@{returned_user} != @{clean})")

            raw_posts = dp.get("posts") or []

            # /get-user-medias refreshes immediately after a member publishes (and returns
            # sidecarItems inline), while /get-user-profile can stay days behind on some
            # accounts. Always merge it in, keeping the newest-first order of the source.
            try:
                medias = self.fetch_user_medias(clean, bypass_cache=bypass_cache)
                if medias:
                    media_ids = {str(p.get("id") or "").strip() for p in medias}
                    profile_only = [
                        p
                        for p in (raw_posts or [])
                        if isinstance(p, dict) and str(p.get("id") or "").strip() not in media_ids
                    ]
                    newest_profile = str((raw_posts or [{}])[0].get("id") or "") if raw_posts else ""
                    if str(medias[0].get("id") or "") != newest_profile:
                        logger.info(
                            "IG @%s: /get-user-medias newest=%s (profile API newest=%s)",
                            clean,
                            medias[0].get("id"),
                            newest_profile or "-",
                        )
                    raw_posts = list(medias) + profile_only
            except Exception as exc:
                logger.debug("storynav /get-user-medias for @%s failed: %s", clean, exc)

            # When a proxy is configured we can often reach Instagram itself, which is both
            # fresher and authoritative. Merge it in first; mirrors still fill in the rest.
            if time.monotonic() >= self._official_api_down_until:
                try:
                    official_posts = self.fetch_official_posts(
                        clean,
                        site_id=site_id,
                        member_id=member_id,
                        member_name_ja=member_name_ja,
                        member_name_zh=member_name_zh,
                    )
                    if official_posts:
                        off_ids = {p.shortcode for p in official_posts}
                        raw_posts = [
                            p for p in (raw_posts or [])
                            if str(p.get("id") or "").strip() not in off_ids
                        ]
                        logger.info("IG @%s: official Instagram returned %d post(s)", clean, len(official_posts))
                        merged = official_posts + self.parse_storynav_posts(
                            raw_posts,
                            site_id=site_id,
                            handle=clean,
                            member_id=member_id,
                            member_name_ja=member_name_ja,
                            member_name_zh=member_name_zh,
                        )
                        if use_cache and cache is not None:
                            cache.record_miss()
                        return merged
                except Exception as exc:
                    self._official_api_down_until = time.monotonic() + 300.0
                    logger.debug("official Instagram fetch for @%s failed (cooling 300s): %s", clean, exc)

            # Fallback to server-rendered profile page only when API returned empty
            if not raw_posts:
                try:
                    page_posts = self.fetch_profile_page_posts(clean, bypass_cache=bypass_cache)
                    if page_posts:
                        raw_posts = list(page_posts)
                except Exception as exc:
                    logger.debug("storynav profile page for @%s failed: %s", clean, exc)

            # Best-effort hydrate sidecarItems or missing videoUrl for top posts
            for p in raw_posts[:4]:
                if not isinstance(p, dict):
                    continue
                pt_low = str(p.get("type") or "").lower()
                needs_sidecar = pt_low == "sidecar" and not p.get("sidecarItems")
                needs_video = (pt_low == "video" or bool(p.get("isVideo"))) and not (p.get("videoUrl") or p.get("video_url"))
                if needs_sidecar or needs_video:
                    sc_id = str(p.get("id") or "").strip()
                    if sc_id:
                        try:
                            sc_items = self._sn_post_json(
                                "/get-post-by-short-code",
                                {"short_code": sc_id},
                                referer_handle=clean,
                            )
                            if isinstance(sc_items, list) and sc_items:
                                if needs_sidecar:
                                    p["sidecarItems"] = sc_items
                                elif needs_video:
                                    for si in sc_items:
                                        if isinstance(si, dict) and (si.get("video_url") or si.get("videoUrl")):
                                            p["videoUrl"] = si.get("video_url") or si.get("videoUrl")
                                            break
                        except Exception:
                            pass

            if use_cache and cache is not None:
                cache.record_miss()
                if raw_posts:
                    cache.put(
                        cache_key,
                        f"{STORYNAV_BASE}/user/{clean}",
                        json.dumps({"source": "storynav", "data": raw_posts}, ensure_ascii=False).encode("utf-8"),
                        category="api",
                        ttl_seconds=api_ttl,
                        content_type="application/json; charset=utf-8",
                    )

            return self.parse_storynav_posts(
                raw_posts,
                site_id=site_id,
                handle=clean,
                member_id=member_id,
                member_name_ja=member_name_ja,
                member_name_zh=member_name_zh,
            )
        except Exception as exc:
            last_err = exc
            logger.debug("storynavigation fetch for @%s failed: %s", clean, exc)

        # Secondary fallback: official public web_profile_info when user configured http_proxy
        has_proxy = bool(str(self.config.get("http_proxy", default="") or "").strip())
        if has_proxy:
            try:
                api_url = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={quote(clean)}"
                resp = self.http._get_session(api_url).get(
                    api_url,
                    headers={
                        "x-ig-app-id": "936619743392459",
                        "Referer": f"https://www.instagram.com/{clean}/",
                        "Accept": "application/json",
                    },
                    timeout=18.0,
                )
                resp.raise_for_status()
                obj = resp.json()
                posts = self.parse_official_web_profile(
                    obj,
                    site_id=site_id,
                    handle=clean,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                )
                if use_cache and cache is not None and posts:
                    cache.put(
                        cache_key,
                        api_url,
                        json.dumps({"source": "official", "data": obj}, ensure_ascii=False).encode("utf-8"),
                        category="api",
                        ttl_seconds=api_ttl,
                        content_type="application/json; charset=utf-8",
                    )
                return posts
            except Exception as exc2:
                last_err = exc2
                logger.debug("Official IG API fallback for @%s failed: %s", clean, exc2)

        if stale is not None and stale.data and stale_on_error and cache is not None:
            logger.warning("IG profile fetch failed for @%s (%s); serving stale cache", clean, last_err)
            cache.record_stale_fallback(cache_key, len(stale.data))
            cached_obj = json.loads(stale.data.decode("utf-8"))
            if cached_obj.get("source") == "official":
                return self.parse_official_web_profile(
                    cached_obj.get("data") or {},
                    site_id=site_id,
                    handle=clean,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                )
            return self.parse_storynav_posts(
                cached_obj.get("data") or [],
                site_id=site_id,
                handle=clean,
                member_id=member_id,
                member_name_ja=member_name_ja,
                member_name_zh=member_name_zh,
            )

        raise RuntimeError(f"拉取 @{clean} 的 Instagram 动态失败: {last_err}")

    def fetch_post_by_shortcode(
        self,
        shortcode: str,
        *,
        site_id: str = "custom",
        handle: str = "",
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
    ) -> IgPost:
        """Fetch a single Instagram post by shortcode (uses handle profile when known, else direct shortcode lookup)."""
        if handle:
            posts = self.fetch_user_posts(
                handle,
                site_id=site_id,
                member_id=member_id,
                member_name_ja=member_name_ja,
                member_name_zh=member_name_zh,
            )
            for p in posts:
                if p.shortcode == shortcode:
                    return p

        sc_items = self._sn_post_json("/get-post-by-short-code", {"short_code": shortcode}, referer_handle=handle)
        if not isinstance(sc_items, list) or not sc_items:
            raise RuntimeError(f"未能解析 Instagram 帖子 ({shortcode})，请尝试输入成员简称或附带用户名的链接")

    # ---- Instagram Stories (24h Ephemeral Stories -> Permanent Local Archive) ----
    def _insnoop_request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{INSNOOP_BASE}{path}"
        sess = self.http._get_session()
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{INSNOOP_BASE}/",
            "Origin": INSNOOP_BASE,
        }
        with self._insnoop_lock:
            now = time.monotonic()
            wait = 0.8 - (now - self._insnoop_last_req_ts)
            if wait > 0:
                time.sleep(wait)
            self._insnoop_last_req_ts = time.monotonic()
            resp = sess.request(method, url, json=payload, headers=headers, timeout=18.0)
            resp.raise_for_status()
            return resp.json()

    def parse_insnoop_stories(
        self,
        raw_items: list[dict[str, Any]],
        *,
        site_id: str,
        handle: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
    ) -> list[IgPost]:
        """Parse insnoop /api/stories/<handle> items into normalized IgPost(post_type='story') sorted newest-first."""
        clean_handle = clean_ig_handle(handle) or handle.strip().lstrip("@")
        h6 = hashlib.md5(clean_handle.lower().encode("utf-8")).hexdigest()[:6]
        parsed: list[IgPost] = []
        used: set[str] = set()

        for idx_raw, item in enumerate(raw_items or []):
            if not isinstance(item, dict):
                continue
            raw_id = re.sub(r"[^0-9A-Za-z_-]", "", str(item.get("id") or "").strip())[:26]
            raw_ts = item.get("taken_at") or item.get("updated_at") or 0
            try:
                ts_num = int(float(raw_ts))
            except (TypeError, ValueError):
                ts_num = 0
            ts_sec = ts_num // 1000 if ts_num > 10_000_000_000 else ts_num

            dl_vid_u = str(item.get("download_video_url") or "").strip()
            stream_vid_u = str(item.get("video_url") or "").strip()
            vid_u = dl_vid_u or stream_vid_u
            img_u = str(item.get("image_url") or item.get("cover_url") or "").strip()

            try:
                mtype = int(item.get("media_type") or (2 if vid_u else 1))
            except (TypeError, ValueError):
                mtype = 2 if vid_u else 1
            is_video = (mtype == 2) or bool(vid_u)
            if not img_u and not vid_u:
                continue

            base_sc = f"story_{raw_id}" if raw_id else f"story_{h6}_{ts_sec or idx_raw}_{2 if is_video else 1}"
            sc = base_sc
            dup_idx = 2
            while sc in used:
                sc = f"{base_sc}_{dup_idx}"
                dup_idx += 1
            used.add(sc)

            mentions: list[str] = []
            seen_m: set[str] = set()
            for mu in item.get("mentioned_users") or []:
                if isinstance(mu, dict):
                    un = str(mu.get("username") or "").strip().lstrip("@")
                    if un and un.lower() not in seen_m:
                        seen_m.add(un.lower())
                        mentions.append(un)

            cap_lines = []
            if mentions:
                cap_lines.append("快拍提及: " + " ".join(f"@{u}" for u in mentions))
            caption = "\n".join(cap_lines)

            published_at = normalize_ig_datetime(ts_num) if ts_num > 1_000_000_000 else ""
            if not published_at:
                published_at = datetime.now(tz=_UTC8).strftime("%Y-%m-%d %H:%M")

            story_url = (
                f"https://www.instagram.com/stories/{clean_handle}/{raw_id}/"
                if raw_id
                else f"https://www.instagram.com/stories/{clean_handle}/"
            )
            media_item = IgImageItem(
                site_id=site_id,
                shortcode=sc,
                idx=1,
                url=img_u,
                b64_url="",
                is_video=is_video,
                video_url=vid_u,
                video_b64="",
            )
            parsed.append(
                IgPost(
                    site_id=site_id,
                    shortcode=sc,
                    handle=clean_handle,
                    url=story_url,
                    post_type="story",
                    caption=caption,
                    published_at=published_at,
                    member_id=member_id,
                    member_name_ja=member_name_ja,
                    member_name_zh=member_name_zh,
                    cover_url=img_u,
                    cover_b64="",
                    image_urls=[img_u] if img_u else [],
                    image_b64s=[""] if img_u else [],
                    video_url=vid_u,
                    video_b64="",
                    video_count=1 if is_video else 0,
                    images=[media_item],
                )
            )

        parsed.sort(key=lambda p: (p.published_at or "", p.shortcode), reverse=True)
        return parsed

    def fetch_user_stories(
        self,
        handle: str,
        *,
        site_id: str,
        member_id: str = "",
        member_name_ja: str = "",
        member_name_zh: str = "",
        bypass_cache: bool = False,
    ) -> list[IgPost]:
        """Fetch active 24h public Instagram Stories for a handle (cached cleanly in DiskCache)."""
        clean = clean_ig_handle(handle)
        if not clean:
            raise ValueError(f"无效的 Instagram 用户名: {handle}")

        cache = getattr(self.http, "cache", None)
        stories_ttl = max(30.0, float(self.config.get("instagram", "stories_ttl_seconds", default=180)))
        stale_on_error = bool(self.config.get("cache", "stale_on_error", default=True))
        use_cache = bool(cache is not None and cache.enabled and stories_ttl > 0)
        cache_key = f"IG:STORIES:{clean.lower()}"

        if use_cache and not bypass_cache and cache is not None:
            hit = cache.get(cache_key)
            if hit is not None:
                try:
                    raw_cached = json.loads(hit.data.decode("utf-8"))
                    if isinstance(raw_cached, list):
                        return self.parse_insnoop_stories(
                            raw_cached,
                            site_id=site_id,
                            handle=clean,
                            member_id=member_id,
                            member_name_ja=member_name_ja,
                            member_name_zh=member_name_zh,
                        )
                except Exception:
                    pass

        stale = cache.peek(cache_key) if (use_cache and cache is not None) else None
        try:
            info_resp = self._insnoop_request_json("GET", f"/api/info/{quote(clean)}")
            if not isinstance(info_resp, dict) or str(info_resp.get("code")) != "1":
                return []
            info = info_resp.get("info") or {}
            pk = str(info.get("pk") or "").strip()
            if not pk or bool(info.get("is_private")):
                return []
            req_id = str(info.get("storyRequestID") or "").strip()

            st_resp = self._insnoop_request_json(
                "POST",
                f"/api/stories/{quote(clean)}",
                payload={"token": "", "pk": pk, "storyRequestID": req_id},
            )
            if not isinstance(st_resp, dict):
                raise RuntimeError("Instagram 快拍数据源返回格式异常")
            if str(st_resp.get("code")) != "1":
                raise RuntimeError(f"Instagram 快拍数据源返回错误码: {st_resp.get('code')}")
            raw_items = st_resp.get("data") or []
            if not isinstance(raw_items, list):
                raw_items = []

            if use_cache and cache is not None:
                cache.record_miss()
                cache.put(
                    cache_key,
                    f"{INSNOOP_BASE}/api/stories/{clean}",
                    json.dumps(raw_items, ensure_ascii=False).encode("utf-8"),
                    category="api",
                    ttl_seconds=stories_ttl,
                    content_type="application/json; charset=utf-8",
                )

            return self.parse_insnoop_stories(
                raw_items,
                site_id=site_id,
                handle=clean,
                member_id=member_id,
                member_name_ja=member_name_ja,
                member_name_zh=member_name_zh,
            )
        except Exception as exc:
            if stale is not None and stale.data and stale_on_error and cache is not None:
                logger.warning("IG stories fetch failed for @%s (%s); serving stale cache", clean, exc)
                cache.record_stale_fallback(cache_key, len(stale.data))
                try:
                    raw_stale = json.loads(stale.data.decode("utf-8"))
                    if isinstance(raw_stale, list):
                        return self.parse_insnoop_stories(
                            raw_stale,
                            site_id=site_id,
                            handle=clean,
                            member_id=member_id,
                            member_name_ja=member_name_ja,
                            member_name_zh=member_name_zh,
                        )
                except Exception:
                    pass
            raise RuntimeError(f"拉取 @{clean} 的 Instagram 快拍失败: {exc}")

        image_urls: list[str] = []
        image_b64s: list[str] = []
        media_items: list[IgImageItem] = []
        vid_plain = ""
        vid_b64 = ""
        video_count = 0
        for sc in sc_items:
            if not isinstance(sc, dict):
                continue
            raw_u = str(sc.get("display_url") or sc.get("displayUrl") or sc.get("thumbnailUrl") or "")
            p_u, b_u = decode_ig_b64_url(raw_u)
            raw_v = str(sc.get("video_url") or sc.get("videoUrl") or "")
            pv_u, bv_u = decode_ig_b64_url(raw_v)
            is_v = bool(sc.get("is_video") or sc.get("isVideo") or pv_u or bv_u)
            if p_u or b_u or pv_u or bv_u:
                eff_u = p_u or (f"{STORYNAV_CDN}{b_u}" if b_u else "")
                image_urls.append(eff_u)
                image_b64s.append(b_u)
                if is_v:
                    video_count += 1
                    if not vid_plain and (pv_u or bv_u):
                        vid_plain, vid_b64 = pv_u, bv_u
                media_items.append(
                    IgImageItem(
                        site_id=site_id,
                        shortcode=shortcode,
                        idx=len(image_urls),
                        url=eff_u,
                        b64_url=b_u,
                        is_video=is_v,
                        video_url=pv_u,
                        video_b64=bv_u,
                    )
                )

        post_type = "sidecar" if len(media_items) > 1 else ("video" if video_count > 0 else "image")
        return IgPost(
            site_id=site_id,
            shortcode=shortcode,
            handle=handle,
            url=f"https://www.instagram.com/p/{shortcode}/",
            post_type=post_type,
            published_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            member_id=member_id,
            member_name_ja=member_name_ja,
            member_name_zh=member_name_zh,
            cover_url=image_urls[0] if image_urls else "",
            cover_b64=image_b64s[0] if image_b64s else "",
            image_urls=image_urls,
            image_b64s=image_b64s,
            video_url=vid_plain,
            video_b64=vid_b64,
            video_count=video_count,
            images=media_items,
        )

    # ---- Image Fetching & Concurrent Archive Download ----
    def fetch_image_bytes(
        self,
        img_url: str = "",
        b64_url: str = "",
        timeout: float = 18.0,
    ) -> tuple[bytes, str, bool]:
        """
        Fetch full-resolution Instagram photo via storynavigation CDN / wsrv.nl / direct CDN
        (backed by 10 GB DiskCache). Returns (data, content_type, from_cache).
        """
        plain_u, norm_b64 = decode_ig_b64_url(b64_url or img_url)
        if not plain_u and img_url.startswith(("http://", "https://")):
            plain_u = img_url
        if not norm_b64 and plain_u:
            norm_b64 = base64.b64encode(plain_u.encode("utf-8")).decode("ascii")

        has_proxy = bool(str(self.config.get("http_proxy", default="") or "").strip())
        candidates: list[tuple[str, str]] = []  # (url, referer)
        if plain_u and INSNOOP_MEDIA_HOST in plain_u:
            candidates.append((plain_u, f"{INSNOOP_BASE}/"))
        if has_proxy and plain_u and "cdn.storynavigation.com" not in plain_u and INSNOOP_MEDIA_HOST not in plain_u:
            candidates.append((plain_u, "https://www.instagram.com/"))
        if norm_b64 and INSNOOP_MEDIA_HOST not in plain_u:
            candidates.append((f"{STORYNAV_CDN}{norm_b64}", f"{STORYNAV_BASE}/"))
        if plain_u and "cdn.storynavigation.com" not in plain_u and INSNOOP_MEDIA_HOST not in plain_u:
            candidates.append((f"https://wsrv.nl/?url={quote(plain_u, safe='')}&q=100", ""))
            if not has_proxy:
                candidates.append((plain_u, "https://www.instagram.com/"))

        last_err: Exception | None = None
        for cand_url, ref in candidates:
            try:
                if hasattr(self.http, "get_bytes_with_meta"):
                    data, ctype, from_cache = self.http.get_bytes_with_meta(
                        cand_url,
                        referer=ref,
                        timeout=timeout,
                        cache_category="image",
                    )
                else:
                    data, ctype = self.http.get_bytes(cand_url, referer=ref, timeout=timeout)
                    from_cache = False
                if _is_valid_image_bytes(data, ctype):
                    ct_clean = (ctype or "image/jpeg").split(";")[0].strip().lower()
                    if not ct_clean.startswith("image/"):
                        ct_clean = _detect_image_mime(data)
                    return data, ct_clean or "image/jpeg", from_cache
                last_err = ValueError(f"非有效图片响应 ({ctype}, {len(data)} bytes)")
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"下载 Instagram 图片失败: {last_err}")

    def download_video_file(
        self,
        *,
        video_url: str = "",
        video_b64: str = "",
        target_path: Path,
        timeout: float = 60.0,
    ) -> int:
        """
        Stream-download an Instagram MP4 video via insnoop / storynavigation CDN / stories-cdn.fun / direct CDN
        to target_path atomically. Returns saved file size in bytes.
        """
        plain_v, norm_b64 = decode_ig_b64_url(video_b64 or video_url)
        if not plain_v and video_url.startswith(("http://", "https://")):
            plain_v = video_url
        if not norm_b64 and plain_v:
            norm_b64 = base64.b64encode(plain_v.encode("utf-8")).decode("ascii")

        has_proxy = bool(str(self.config.get("http_proxy", default="") or "").strip())
        pending: list[tuple[str, str]] = []
        if plain_v and INSNOOP_MEDIA_HOST in plain_v:
            pending.append((plain_v, f"{INSNOOP_BASE}/"))
        if has_proxy and plain_v and "cdn.storynavigation.com" not in plain_v and "stories-cdn.fun" not in plain_v and INSNOOP_MEDIA_HOST not in plain_v:
            pending.append((plain_v, "https://www.instagram.com/"))
        if norm_b64 and INSNOOP_MEDIA_HOST not in plain_v:
            pending.append((f"{STORYNAV_CDN}{norm_b64}", f"{STORYNAV_BASE}/"))
            pending.append((f"{STORYNAV_VIDEO_CDN}?{norm_b64}", f"{STORYNAV_BASE}/"))
            pending.append((f"{STORYNAV_VIDEO_CDN}{norm_b64}", f"{STORYNAV_BASE}/"))
        if plain_v and not has_proxy and "cdn.storynavigation.com" not in plain_v and INSNOOP_MEDIA_HOST not in plain_v:
            pending.append((plain_v, "https://www.instagram.com/"))

        if not pending:
            raise ValueError("该动态未包含可用的视频下载地址")

        last_err: Exception | None = None
        seen_cands: set[str] = set()
        idx_cand = 0
        while idx_cand < len(pending):
            cand_url, ref = pending[idx_cand]
            idx_cand += 1
            if cand_url in seen_cands:
                continue
            seen_cands.add(cand_url)
            sess = self.http._get_session(cand_url)
            tmp = target_path.parent / f".{target_path.name}.{threading.get_ident()}.part"
            try:
                headers = {"Accept": "*/*"}
                if ref:
                    headers["Referer"] = ref
                with sess.get(cand_url, headers=headers, timeout=timeout, stream=True, allow_redirects=False) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                        loc = urljoin(cand_url, resp.headers["Location"])
                        loc_b64 = base64.b64encode(loc.encode("utf-8")).decode("ascii")
                        if has_proxy:
                            pending.append((loc, "https://www.instagram.com/"))
                        pending.append((f"{STORYNAV_CDN}{loc_b64}", f"{STORYNAV_BASE}/"))
                        pending.append((f"{STORYNAV_VIDEO_CDN}?{loc_b64}", f"{STORYNAV_BASE}/"))
                        if not has_proxy:
                            pending.append((loc, "https://www.instagram.com/"))
                        last_err = RuntimeError(f"Redirected to {loc[:80]}")
                        continue
                    resp.raise_for_status()
                    ctype = resp.headers.get("Content-Type", "")
                    written = 0
                    first_chunk = b""
                    with tmp.open("wb") as fp:
                        for chunk in resp.iter_content(chunk_size=131072):
                            if not chunk:
                                continue
                            if not first_chunk:
                                first_chunk = chunk[:256]
                                if not _is_valid_mp4_header(first_chunk, ctype):
                                    raise ValueError(f"非有效视频响应 ({ctype}, head={first_chunk[:20]!r})")
                            fp.write(chunk)
                            written += len(chunk)
                    if written < 4096:
                        raise ValueError(f"视频文件过小 ({written} bytes)")
                tmp.replace(target_path)
                return written
            except Exception as exc:
                last_err = exc
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
        raise RuntimeError(f"下载 Instagram 视频失败: {last_err}")

    def build_post_dir(self, post: IgPost) -> Path:
        root = self.config.download_dir / "Instagram"
        site_cls = PROVIDER_CLASSES.get(post.site_id)
        site_label = sanitize_filename(site_cls.site_info.name_zh if site_cls else post.site_id) or post.site_id
        member_label = (
            sanitize_filename(post.member_name_zh or post.member_name_ja or post.handle)
            or f"ig_{post.handle or 'unknown'}"
        )
        date_part = sanitize_filename((post.published_at or "unknown")[:10].replace("/", "-").replace(".", "-")) or "unknown"
        first_line = ""
        for raw_ln in (post.caption or "").splitlines():
            cleaned_ln = _INVISIBLE_SPACERS_RE.sub("", raw_ln)
            cleaned_ln = re.sub(r"#\S+", "", cleaned_ln).strip()
            if cleaned_ln:
                first_line = cleaned_ln
                break
        cap_part = sanitize_filename(first_line, max_len=28)
        folder_name = f"{date_part}_{sanitize_filename(post.shortcode)}"
        if cap_part:
            folder_name = f"{folder_name}_{cap_part}"

        layout = self.config.get("folder_layout", default="by_member")
        if post.post_type == "story":
            if layout == "by_date":
                dest = root / date_part / "Stories" / sanitize_filename(f"{site_label}_{member_label}_{post.shortcode}")
            else:
                dest = root / site_label / member_label / "Stories" / folder_name
        elif layout == "by_date":
            dest = root / date_part / sanitize_filename(f"{site_label}_{member_label}_{post.shortcode}")
        else:
            dest = root / site_label / member_label / folder_name
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    def download_post(self, post: IgPost) -> IgDownloadResult:
        """Download all original images and MP4 videos for an Instagram post concurrently."""
        post_dir = self.build_post_dir(post)

        if self.config.get("save_meta_json", default=True):
            meta_payload = {
                "platform": "instagram",
                "site_id": post.site_id,
                "shortcode": post.shortcode,
                "handle": post.handle,
                "url": post.url,
                "post_type": post.post_type,
                "is_story": post.post_type == "story",
                "caption": post.caption,
                "published_at": post.published_at,
                "member_id": post.member_id,
                "member_name_ja": post.member_name_ja,
                "member_name_zh": post.member_name_zh,
                "likes_count": post.likes_count,
                "comments_count": post.comments_count,
                "image_urls": post.image_urls,
                "video_url": post.video_url,
                "video_count": post.video_count,
            }
            (post_dir / "meta.json").write_text(
                json.dumps(meta_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if self.config.get("save_post_text", default=True) and post.caption:
            header = (
                f"成员: {post.member_name_zh or post.member_name_ja or post.handle} (@{post.handle})\n"
                f"时间: {post.published_at}\n"
                f"链接: {post.url}\n"
                f"{'=' * 40}\n\n"
            )
            (post_dir / "post.txt").write_text(header + post.caption + "\n", encoding="utf-8")

        # Build canonical per-slide media metadata from post.images + post.image_urls + top-level video_url
        existing_meta_by_idx: dict[int, IgImageItem] = {int(it.idx): it for it in (post.images or [])}
        total_slots = max(
            len(post.image_urls),
            len(existing_meta_by_idx),
            1 if (post.cover_url or post.cover_b64 or post.video_url or post.video_b64) else 0,
        )
        if total_slots == 0:
            post.saved_dir = str(post_dir)
            post.images = []
            post.downloaded_count = 0
            return IgDownloadResult(
                post=post,
                saved_dir=str(post_dir),
                total_images=0,
                downloaded_now=0,
                skipped_existing=0,
                failed_count=0,
            )

        slot_specs: list[tuple[int, str, str, bool, str, str]] = []
        any_slide_video = False
        for idx in range(1, total_slots + 1):
            prev = existing_meta_by_idx.get(idx)
            img_u = (
                post.image_urls[idx - 1]
                if idx - 1 < len(post.image_urls)
                else (prev.url if prev else (post.cover_url if idx == 1 else ""))
            )
            b64_u = (
                post.image_b64s[idx - 1]
                if idx - 1 < len(post.image_b64s)
                else (prev.b64_url if prev else (post.cover_b64 if idx == 1 else ""))
            )
            is_vid = bool(prev.is_video) if prev else False
            v_u = prev.video_url if prev else ""
            v_b64 = prev.video_b64 if prev else ""
            if idx == 1 and not is_vid and (post.post_type == "video" or (total_slots == 1 and (post.video_url or post.video_b64))):
                is_vid = True
                v_u = v_u or post.video_url
                v_b64 = v_b64 or post.video_b64
            if is_vid:
                any_slide_video = True
            slot_specs.append((idx, img_u, b64_u, is_vid, v_u, v_b64))

        # If a sidecar post only recorded top-level video_url (legacy DB row before per-slide migration),
        # attach it to the last slot or a dedicated video slot if no slide has a video URL yet.
        if not any_slide_video and (post.video_url or post.video_b64):
            idx0, iu0, bu0, _, _, _ = slot_specs[0]
            slot_specs[0] = (idx0, iu0, bu0, True, post.video_url, post.video_b64)

        workers = max(1, min(int(self.config.get("max_download_workers", default=8)), 8))
        results_by_idx: dict[int, tuple[IgImageItem, bool, bool]] = {}  # item, img_skipped, vid_skipped
        errors: list[str] = []

        def _fetch_one(
            idx: int,
            img_url: str,
            b64_url: str,
            is_video: bool,
            vid_url: str,
            vid_b64: str,
        ) -> tuple[IgImageItem, bool, bool]:
            prefix = f"{idx:02d}_{sanitize_filename(post.shortcode, max_len=24)}"
            item = IgImageItem(
                site_id=post.site_id,
                shortcode=post.shortcode,
                idx=idx,
                url=img_url,
                b64_url=b64_url,
                is_video=is_video,
                video_url=vid_url,
                video_b64=vid_b64,
            )
            img_skipped = False
            vid_skipped = False
            item_errs: list[str] = []

            # 1. Download cover / photo image
            if img_url or b64_url:
                existing = _find_existing_image(post_dir, prefix)
                if existing is not None:
                    item.local_path = str(existing)
                    item.filename = existing.name
                    item.size_bytes = existing.stat().st_size
                    item.downloaded = True
                    img_skipped = True
                else:
                    tmp: Path | None = None
                    try:
                        data, content_type, _ = self.fetch_image_bytes(img_url=img_url, b64_url=b64_url)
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
                    except Exception as exc:
                        if tmp is not None and tmp.exists():
                            try:
                                tmp.unlink()
                            except Exception:
                                pass
                        item.filename = f"{prefix}.jpg"
                        item_errs.append(f"图#{idx}: {exc}")

            # 2. Download MP4 video when this slide/post is a video
            if is_video and (vid_url or vid_b64):
                existing_vid = _find_existing_video(post_dir, prefix)
                if existing_vid is not None:
                    item.video_local_path = str(existing_vid)
                    item.video_filename = existing_vid.name
                    item.video_size_bytes = existing_vid.stat().st_size
                    item.video_downloaded = True
                    vid_skipped = True
                else:
                    vid_filename = f"{prefix}.mp4"
                    vid_target = post_dir / vid_filename
                    try:
                        v_size = self.download_video_file(
                            video_url=vid_url,
                            video_b64=vid_b64,
                            target_path=vid_target,
                        )
                        item.video_local_path = str(vid_target)
                        item.video_filename = vid_filename
                        item.video_size_bytes = v_size
                        item.video_downloaded = True
                    except Exception as exc:
                        item_errs.append(f"视频#{idx}: {exc}")
            elif is_video:
                item_errs.append(f"视频#{idx}: 未获取到有效视频直链")

            item.error = "; ".join(item_errs)
            return item, img_skipped, vid_skipped

        with ThreadPoolExecutor(max_workers=min(workers, len(slot_specs))) as pool:
            futs = {
                pool.submit(_fetch_one, idx, iu, bu, isv, vu, vb): idx
                for idx, iu, bu, isv, vu, vb in slot_specs
            }
            for fut in as_completed(futs):
                idx = futs[fut]
                item, img_skip, vid_skip = fut.result()
                results_by_idx[idx] = (item, img_skip, vid_skip)
                if item.error:
                    errors.append(item.error)

        ordered: list[IgImageItem] = []
        downloaded_now = 0
        skipped_existing = 0
        failed_count = 0
        total_videos = 0
        videos_downloaded_now = 0
        videos_skipped_existing = 0
        videos_failed_count = 0
        first_vid_path = ""
        first_vid_name = ""
        first_vid_size = 0

        for idx in sorted(results_by_idx):
            item, img_skip, vid_skip = results_by_idx[idx]
            ordered.append(item)
            if item.downloaded:
                if img_skip:
                    skipped_existing += 1
                else:
                    downloaded_now += 1
            elif item.url or item.b64_url:
                failed_count += 1

            if item.is_video:
                total_videos += 1
                if item.video_downloaded:
                    if vid_skip:
                        videos_skipped_existing += 1
                    else:
                        videos_downloaded_now += 1
                    if not first_vid_path and item.video_local_path:
                        first_vid_path = item.video_local_path
                        first_vid_name = item.video_filename
                        first_vid_size = item.video_size_bytes
                else:
                    videos_failed_count += 1

        post.images = ordered
        post.saved_dir = str(post_dir)
        post.downloaded_count = downloaded_now + skipped_existing
        post.video_count = total_videos
        if first_vid_path:
            post.video_local_path = first_vid_path
            post.video_filename = first_vid_name
            post.video_size_bytes = first_vid_size
            post.video_downloaded = True

        return IgDownloadResult(
            post=post,
            saved_dir=str(post_dir),
            total_images=len(ordered),
            downloaded_now=downloaded_now,
            skipped_existing=skipped_existing,
            failed_count=failed_count,
            total_videos=total_videos,
            videos_downloaded_now=videos_downloaded_now,
            videos_skipped_existing=videos_skipped_existing,
            videos_failed_count=videos_failed_count,
            errors=errors,
        )
