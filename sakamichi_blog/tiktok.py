"""TikTok video collector (Sakurazaka46 & Hinatazaka46 official accounts) + tiksave.io HD downloader."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .aliases import normalize_text
from .config import ConfigManager
from .downloader import _is_valid_image_bytes, sanitize_filename
from .html_dom import parse_html
from .http_client import HttpClient
from .models import MemberInfo

logger = logging.getLogger(__name__)

# Official TikTok handles for both groups (extensible)
TIKTOK_ACCOUNTS: dict[str, dict[str, str]] = {
    "sakurazaka46": {
        "site_id": "sakurazaka46",
        "name_zh": "樱坂46",
        "handle": "sakurazaka46.officialtk",
        "profile_url": "https://www.tiktok.com/@sakurazaka46.officialtk",
    },
    "hinatazaka46": {
        "site_id": "hinatazaka46",
        "name_zh": "日向坂46",
        "handle": "hinatazakanews",
        "profile_url": "https://www.tiktok.com/@hinatazakanews",
    },
    "nogizaka46": {
        "site_id": "nogizaka46",
        "name_zh": "乃木坂46",
        "handle": "nogizaka46_official",
        "profile_url": "https://www.tiktok.com/@nogizaka46_official",
    },
    "bokuao": {
        "site_id": "bokuao",
        "name_zh": "仆青",
        "handle": "bokuao_official",
        "profile_url": "https://www.tiktok.com/@bokuao_official",
    },
}

SAVETIKPRO_SEARCH_URL = "https://savetikpro.com/api/ajaxSearch"
TIKSAVE_SEARCH_URL = "https://tiksave.io/api/ajaxSearch"

_VIDEO_ID_RE = re.compile(r"(\d{15,22})")
_HASHTAG_RE = re.compile(r"#([^\s#\u3000]+)")
_TIKTOK_URL_RE = re.compile(r"https?://(?:www\.|m\.|vm\.|vt\.)?tiktok\.com/[^\s]+", re.I)


def extract_tiktok_timestamp(video_id: str) -> str:
    """Decode exact publish datetime from TikTok's 64-bit Snowflake video ID."""
    try:
        vid_int = int(video_id)
        ts = vid_int >> 32
        # Sanity check: valid TikTok unix epoch (2016 .. 2035)
        if 1451606400 <= ts <= 2082758400:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    return ""


def extract_hashtags(caption: str) -> list[str]:
    if not caption:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in _HASHTAG_RE.finditer(caption):
        tag = m.group(1).strip(".,!?;:()[]{}「」『』")
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            out.append(tag)
    return out


def match_members_in_caption(
    site_id: str,
    caption: str,
    hashtags: list[str],
    members: list[MemberInfo],
) -> list[MemberInfo]:
    """
    Detect all members referenced in a TikTok caption or hashtags.
    Supports Japanese full name (e.g. #山田桃実, 藤吉夏鈴, 上村ひなの),
    Romaji full name hashtags (e.g. #TaniguchiAiri, #OdakuraReina, #InagumaHina),
    and unique member surname/given-name hashtags.
    """
    group_members = [m for m in members if m.site_id == site_id] if site_id else list(members)
    if not group_members or not (caption or hashtags):
        return []

    cap_norm = normalize_text(caption)
    tag_norms = {normalize_text(t) for t in hashtags if t}

    # Pre-compute unique surnames/given names within the same group to avoid ambiguous single-surname hits
    surname_counts: dict[str, int] = {}
    given_counts: dict[str, int] = {}
    member_parts: dict[str, tuple[str, str]] = {}
    for m in group_members:
        parts = re.split(r"[\s\u3000]+", m.name_ja.strip())
        if len(parts) >= 2:
            sn = normalize_text(parts[0])
            gn = normalize_text(parts[-1])
            member_parts[m.member_key] = (sn, gn)
            if sn:
                surname_counts[sn] = surname_counts.get(sn, 0) + 1
            if gn:
                given_counts[gn] = given_counts.get(gn, 0) + 1

    matched: list[MemberInfo] = []
    seen_keys: set[str] = set()

    for m in group_members:
        hit = False
        # 1. Exact full Japanese name or full Chinese name in caption or hashtags
        ja_norm = normalize_text(m.name_ja)
        zh_norm = normalize_text(m.name_zh)
        if ja_norm and len(ja_norm) >= 2 and (ja_norm in cap_norm or ja_norm in tag_norms):
            hit = True
        elif zh_norm and len(zh_norm) >= 2 and (zh_norm in cap_norm or zh_norm in tag_norms):
            hit = True

        # 2. Full romaji aliases (length >= 6 ASCII like taniguchiairi / odakurareina / yamashitashizuki)
        if not hit:
            for alias in m.aliases:
                a_norm = normalize_text(alias)
                if not a_norm:
                    continue
                if a_norm in tag_norms and len(a_norm) >= 3:
                    # Guard against generic group words like "sakura" matching #Sakurazaka46 (already exact tag match)
                    if a_norm in ("sakura", "hina", "run", "ten", "yu", "ui"):
                        continue
                    hit = True
                    break
                if a_norm.isascii() and len(a_norm) >= 7 and a_norm in cap_norm:
                    hit = True
                    break

        # 3. Unique surname / given-name check (e.g. "小田倉" in caption or "#瞳月" in hashtags)
        if not hit and m.member_key in member_parts:
            sn, gn = member_parts[m.member_key]
            if gn and len(gn) >= 2 and given_counts.get(gn, 0) == 1:
                if gn in tag_norms or (len(gn) >= 3 and gn in cap_norm):
                    hit = True
            if not hit and sn and len(sn) >= 2 and surname_counts.get(sn, 0) == 1:
                if sn in tag_norms or (len(sn) >= 3 and sn in cap_norm):
                    hit = True

        if hit and m.member_key not in seen_keys:
            seen_keys.add(m.member_key)
            matched.append(m)

    return matched


@dataclass
class TikTokVideo:
    site_id: str
    video_id: str
    handle: str
    video_url: str
    title: str = ""
    hashtags: list[str] = field(default_factory=list)
    views_text: str = ""
    channel_name: str = ""
    published_at: str = ""
    cover_url: str = ""
    cover_local_path: str = ""
    fallback_dl_url: str = ""
    matched_member_keys: list[str] = field(default_factory=list)
    matched_member_names: list[str] = field(default_factory=list)
    hd_local_path: str = ""
    hd_filename: str = ""
    hd_size_bytes: int = 0
    quality_label: str = ""
    downloaded: bool = False
    saved_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TikSaveLinkSet:
    video_url: str
    title: str = ""
    cover_url: str = ""
    hd_url: str = ""
    sd_urls: list[str] = field(default_factory=list)
    mp3_url: str = ""
    all_buttons: list[dict[str, str]] = field(default_factory=list)


class TikTokClient:
    """Fetches official profile videos (savetikpro.com) & resolves HD MP4 via tiksave.io."""

    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config
        self._tiksave_lock = threading.Lock()
        self._last_tiksave_ts = 0.0
        self._savetikpro_lock = threading.Lock()
        self._last_savetikpro_ts = 0.0
        self._tk_auth_lock = threading.Lock()
        self._tk_login_lock = threading.Lock()
        self._tk_login_in_progress = False
        self._tk_direct_down_until = 0.0

    # ---- Persistent TikTok Session Auth (Playwright) ----
    @property
    def tiktok_auth_file(self) -> Path:
        return self.config.path.parent / "tiktok_auth.json"

    @property
    def tiktok_profile_dir(self) -> Path:
        p = self.config.path.parent / "tiktok_profile"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def load_tiktok_auth(self) -> dict[str, Any]:
        with self._tk_auth_lock:
            if not self.tiktok_auth_file.exists():
                return {}
            try:
                data = json.loads(self.tiktok_auth_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_tiktok_auth(self, auth: dict[str, Any]) -> None:
        with self._tk_auth_lock:
            self.tiktok_auth_file.parent.mkdir(parents=True, exist_ok=True)
            self.tiktok_auth_file.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")

    def clear_tiktok_auth(self) -> None:
        with self._tk_auth_lock:
            if self.tiktok_auth_file.exists():
                self.tiktok_auth_file.unlink(missing_ok=True)

    def _emit_risk(self, kind: str, detail: str = "") -> None:
        cb = getattr(self, "_risk_cb", None)
        if cb:
            try:
                cb("tiktok", kind, detail)
            except Exception:
                pass

    def tiktok_auth_status(self) -> dict[str, Any]:
        auth = self.load_tiktok_auth()
        has_sess = bool(auth.get("has_session"))
        return {
            "logged_in": has_sess,
            "updated_at": auth.get("updated_at", ""),
            "expired": bool(auth.get("expired", False)),
            "login_in_progress": self._tk_login_in_progress,
        }

    def keepalive_tiktok_session(self) -> bool:
        """Lightly visit tiktok.com with the persistent profile to keep session cookies fresh."""
        auth = self.load_tiktok_auth()
        if not auth.get("has_session") or auth.get("expired"):
            return False
        if not self._tk_login_lock.acquire(blocking=False):
            return False
        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.tiktok_profile_dir),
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
                    page.goto("https://www.tiktok.com/", wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(3000)
                    cks = context.cookies(["https://www.tiktok.com"])
                    ck_names = {c.get("name") for c in cks if c.get("value")}
                    if "sessionid" in ck_names or "sid_tt" in ck_names or "sessionid_ss" in ck_names:
                        auth["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        auth["expired"] = False
                        self.save_tiktok_auth(auth)
                        return True
                    auth["expired"] = True
                    self.save_tiktok_auth(auth)
                    self._emit_risk("auth_expired", "TikTok 登录凭证已失效")
                    return False
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("TikTok keepalive failed: %s", exc)
            return False
        finally:
            self._tk_login_lock.release()

    def login_tiktok_interactive(self, timeout_seconds: int = 300) -> dict[str, Any]:
        """Launch a visible persistent Edge/Chrome window for TikTok login and persist profile."""
        if not self._tk_login_lock.acquire(blocking=False):
            return {"ok": False, "message": "TikTok 登录窗口已在运行中，请在弹出的浏览器中完成登录"}
        self._tk_login_in_progress = True
        try:
            from playwright.sync_api import sync_playwright

            proxy_url = str(self.config.get("http_proxy", default="") or "").strip()
            with sync_playwright() as p:
                context = None
                last_err: Exception | None = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.tiktok_profile_dir),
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
                    page.goto("https://www.tiktok.com/login", wait_until="domcontentloaded", timeout=60000)

                    deadline = time.time() + max(30, timeout_seconds)
                    logged = False
                    while time.time() < deadline:
                        if not context.pages:
                            break
                        try:
                            cks = context.cookies(["https://www.tiktok.com"])
                            ck_names = {c.get("name") for c in cks if c.get("value")}
                            if "sessionid" in ck_names or "sid_tt" in ck_names or "sessionid_ss" in ck_names:
                                logged = True
                                page.wait_for_timeout(1500)
                                break
                        except Exception:
                            pass
                        page.wait_for_timeout(800)

                    if not logged:
                        return {"ok": False, "message": "未检测到 TikTok 登录 Cookie（可能已关闭窗口或超时）"}

                    auth_data = {
                        "has_session": True,
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "expired": False,
                    }
                    self.save_tiktok_auth(auth_data)
                    self._tk_direct_down_until = 0.0
                    return {"ok": True, "message": "TikTok 登录成功，已启用官网直连模式", "updated_at": auth_data["updated_at"]}
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except ImportError:
            return {"ok": False, "message": "未安装 playwright，请先运行 pip install playwright"}
        except Exception as exc:
            logger.warning("TikTok interactive login failed: %s", exc)
            return {"ok": False, "message": f"TikTok 登录失败：{exc}"}
        finally:
            self._tk_login_in_progress = False
            self._tk_login_lock.release()

    def fetch_profile_videos_via_playwright(self, site_id: str, scroll_rounds: int = 1) -> list[TikTokVideo]:
        """Fetch real-time TikTok profile videos directly from tiktok.com using the saved Playwright session."""
        acct = TIKTOK_ACCOUNTS.get(site_id)
        if not acct:
            return []
        handle = acct["handle"]
        profile_url = acct["profile_url"]
        if not self._tk_login_lock.acquire(blocking=False):
            return []

        raw_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        def _on_resp(r: Any) -> None:
            if "/api/post/item_list/" not in (r.url or ""):
                return
            try:
                j = r.json()
                for it in j.get("itemList") or []:
                    if not isinstance(it, dict):
                        continue
                    vid = str(it.get("id") or "").strip()
                    if vid and vid not in seen_ids:
                        seen_ids.add(vid)
                        raw_items.append(it)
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
                            "user_data_dir": str(self.tiktok_profile_dir),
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
                    return []
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.on("response", _on_resp)
                    page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(4000)
                    for _ in range(max(0, min(int(scroll_rounds), 3))):
                        if len(raw_items) >= 24:
                            break
                        page.evaluate("window.scrollBy(0, 1600)")
                        page.wait_for_timeout(1800)
                    # Keep TikTok auth status accurate based on live cookies
                    try:
                        auth = self.load_tiktok_auth()
                        if auth.get("has_session"):
                            cks = context.cookies(["https://www.tiktok.com"])
                            ck_names = {c.get("name") for c in cks if c.get("value")}
                            alive = bool(ck_names & {"sessionid", "sid_tt", "sessionid_ss"})
                            if alive and auth.get("expired"):
                                auth["expired"] = False
                                auth["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                                self.save_tiktok_auth(auth)
                            elif not alive and not auth.get("expired"):
                                auth["expired"] = True
                                self.save_tiktok_auth(auth)
                                self._emit_risk("auth_expired", "TikTok 登录凭证已失效")
                    except Exception:
                        pass
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        finally:
            self._tk_login_lock.release()

        videos: list[TikTokVideo] = []
        for it in raw_items:
            vid = str(it.get("id") or "").strip()
            if not vid:
                continue
            title = str(it.get("desc") or "").strip()
            hashtags = extract_hashtags(title)
            try:
                ts = int(it.get("createTime") or 0)
                published_at = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts > 0 else extract_tiktok_timestamp(vid)
            except Exception:
                published_at = extract_tiktok_timestamp(vid)
            vobj = it.get("video") or {}
            cover_url = str(vobj.get("originCover") or vobj.get("cover") or "").strip()
            stats = it.get("stats") or {}
            play_cnt = stats.get("playCount")
            views_text = str(play_cnt) if play_cnt is not None else ""
            author = it.get("author") or {}
            channel_name = str(author.get("nickname") or acct.get("name_zh") or "").strip()
            videos.append(
                TikTokVideo(
                    site_id=site_id,
                    video_id=vid,
                    handle=handle,
                    video_url=f"https://www.tiktok.com/@{handle}/video/{vid}",
                    title=title,
                    hashtags=hashtags,
                    views_text=views_text,
                    channel_name=channel_name,
                    published_at=published_at,
                    cover_url=cover_url,
                )
            )
        videos.sort(key=lambda x: x.published_at or "", reverse=True)
        return videos

    def _post_form_polite(
        self,
        url: str,
        origin: str,
        referer: str,
        data: dict[str, str],
        lock: threading.Lock,
        ts_attr: str,
        min_gap: float = 1.6,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "*/*",
            "Origin": origin,
            "Referer": referer,
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        last_err: Exception | None = None
        for attempt in range(1, 4):
            with lock:
                now = time.monotonic()
                prev = getattr(self, ts_attr, 0.0)
                wait = min_gap - (now - prev)
                if wait > 0:
                    time.sleep(wait)
                setattr(self, ts_attr, time.monotonic())
            try:
                resp = self.http._get_session(url).post(url, data=data, headers=headers, timeout=timeout)
                if resp.status_code == 429:
                    self._emit_risk("429", f"TikTok 镜像接口返回 HTTP 429")
                    backoff = 2.5 * attempt
                    logger.warning("Rate limited (429) from %s; waiting %.1fs...", url, backoff)
                    time.sleep(backoff)
                    continue
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_err = exc
                if attempt < 3:
                    time.sleep(1.5 * attempt)
        raise RuntimeError(f"请求 {url} 失败: {last_err}")

    def parse_profile_html(self, site_id: str, handle: str, html: str) -> list[TikTokVideo]:
        doc = parse_html(html)
        videos: list[TikTokVideo] = []
        seen: set[str] = set()
        for item in doc.find_all("div", class_="video-item"):
            dl_a = item.find("a", class_="pro-dl-link")
            if not dl_a:
                continue
            data_name = dl_a.attr("data-name")
            m_vid = _VIDEO_ID_RE.search(data_name)
            if not m_vid:
                continue
            video_id = m_vid.group(1)
            if video_id in seen:
                continue
            seen.add(video_id)

            thumb = item.find("div", class_="pro-thumbnail")
            img = thumb.find("img") if thumb else item.find("img")
            cover_url = img.attr("src").strip() if img else ""

            view_box = item.find("div", class_="view-text")
            view_span = view_box.find("span") if view_box else None
            views_text = view_span.get_text(strip=True) if view_span else ""

            title_p = item.find("p", class_="text-title")
            title = title_p.get_text(strip=True) if title_p else ""

            chan_p = item.find("p", class_="text-channel")
            channel_name = chan_p.get_text(strip=True) if chan_p else ""

            fallback_dl_url = dl_a.attr("href").strip()
            hashtags = extract_hashtags(title)
            published_at = extract_tiktok_timestamp(video_id)
            video_url = f"https://www.tiktok.com/@{handle}/video/{video_id}"

            videos.append(
                TikTokVideo(
                    site_id=site_id,
                    video_id=video_id,
                    handle=handle,
                    video_url=video_url,
                    title=title,
                    hashtags=hashtags,
                    views_text=views_text,
                    channel_name=channel_name,
                    published_at=published_at,
                    cover_url=cover_url,
                    fallback_dl_url=fallback_dl_url,
                )
            )
        return videos

    def fetch_profile_videos(self, site_id: str, pages: int = 2, bypass_cache: bool = False) -> list[TikTokVideo]:
        acct = TIKTOK_ACCOUNTS.get(site_id)
        if not acct:
            raise ValueError(f"未配置该团体的 TikTok 账号: {site_id}")
        handle = acct["handle"]
        profile_url = acct["profile_url"]
        # Cursor paging supports deep history; keep a configurable ceiling so "加载更多" can
        # keep walking backwards instead of stopping after the first few pages.
        max_pages = int(self.config.get("tiktok", "max_backfill_pages", default=20) or 20)
        pages = max(1, min(int(pages), max(1, max_pages)))

        cache = getattr(self.http, "cache", None)
        api_ttl = max(0.0, float(self.config.get("cache", "tiktok_api_ttl_seconds", default=300)))
        stale_on_error = bool(self.config.get("cache", "stale_on_error", default=True))
        use_cache = bool(cache is not None and cache.enabled and api_ttl > 0)

        all_videos: list[TikTokVideo] = []
        seen: set[str] = set()

        # Always try official tiktok.com first (even if credentials expired or absent, public
        # profiles often still return /api/post/item_list/), then fall back to savetikpro mirror.
        if pages <= 2 and time.monotonic() >= self._tk_direct_down_until:
            try:
                direct_vids = self.fetch_profile_videos_via_playwright(site_id, scroll_rounds=max(1, pages - 1))
                if direct_vids:
                    logger.info("TikTok @%s: official Playwright fetch returned %d video(s)", handle, len(direct_vids))
                    return direct_vids
                self._tk_direct_down_until = time.monotonic() + 120.0
                self._emit_risk("fallback", f"TikTok @{handle} 官方接口未返回视频")
                self._last_fallback_warning = "TikTok 官方接口未返回视频（可能需重新登录或受限），已自动回退镜像源"
            except Exception as exc:
                self._tk_direct_down_until = time.monotonic() + 120.0
                self._emit_risk("fallback", f"TikTok @{handle} 官方接口受限: {exc}")
                self._last_fallback_warning = f"TikTok 官方接口受限（{exc}），已自动回退镜像源"
                logger.warning("TikTok official Playwright fetch failed for @%s (falling back to savetikpro): %s", handle, exc)
        cursor = ""
        for page_idx in range(pages):
            cache_key = f"POST:{SAVETIKPRO_SEARCH_URL}|{profile_url}|{cursor}|{page_idx}"
            payload: dict[str, Any] | None = None
            if use_cache and not bypass_cache and cache is not None:
                hit = cache.get(cache_key)
                if hit is not None:
                    try:
                        payload = json.loads(hit.data.decode("utf-8"))
                    except Exception:
                        payload = None

            if payload is None:
                stale = cache.peek(cache_key) if (use_cache and cache is not None) else None
                try:
                    payload = self._post_form_polite(
                        SAVETIKPRO_SEARCH_URL,
                        origin="https://savetikpro.com",
                        referer="https://savetikpro.com/",
                        data={
                            "q": profile_url,
                            "cursor": cursor,
                            "page": str(page_idx),
                            "lang": "en",
                        },
                        lock=self._savetikpro_lock,
                        ts_attr="_last_savetikpro_ts",
                        min_gap=1.4,
                    )
                    if use_cache and cache is not None:
                        cache.record_miss()
                        if payload.get("status") == "ok" and payload.get("data"):
                            cache.put(
                                cache_key,
                                SAVETIKPRO_SEARCH_URL,
                                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                category="api",
                                ttl_seconds=api_ttl,
                                content_type="application/json; charset=utf-8",
                            )
                except Exception as exc:
                    if stale is not None and stale.data and stale_on_error and cache is not None:
                        logger.warning("TikTok profile fetch failed (%s); serving stale cache", exc)
                        cache.record_stale_fallback(cache_key, len(stale.data))
                        payload = json.loads(stale.data.decode("utf-8"))
                    else:
                        raise

            if payload.get("status") != "ok":
                if page_idx == 0:
                    raise RuntimeError(payload.get("msg") or "savetikpro 返回异常")
                break
            data_html = payload.get("data") or ""
            if not data_html:
                break
            batch = self.parse_profile_html(site_id, handle, data_html)
            added = 0
            for v in batch:
                if v.video_id not in seen:
                    seen.add(v.video_id)
                    all_videos.append(v)
                    added += 1
            next_cursor = str(payload.get("next_cursor") or "").strip()
            if not next_cursor or next_cursor == cursor or added == 0:
                break
            cursor = next_cursor

        return all_videos

    def parse_tiksave_html(self, video_url: str, html: str) -> TikSaveLinkSet:
        doc = parse_html(html)
        res = TikSaveLinkSet(video_url=video_url)

        h3 = doc.find("h3")
        if h3:
            res.title = h3.get_text(strip=True)

        img_wrap = doc.find("div", class_="image-tik")
        img = img_wrap.find("img") if img_wrap else None
        if img and img.attr("src"):
            res.cover_url = img.attr("src").strip()

        dl_action = doc.find("div", class_="dl-action") or doc
        for a in dl_action.find_all("a"):
            href = a.attr("href").strip()
            if not href or not href.startswith("http"):
                continue
            label = re.sub(r"\s+", " ", a.get_text(strip=True))
            label_l = label.lower()
            res.all_buttons.append({"label": label, "href": href})

            if "mp3" in label_l or "audio" in label_l:
                if not res.mp3_url:
                    res.mp3_url = href
            elif "hd" in label_l and "mp4" in label_l:
                if not res.hd_url:
                    res.hd_url = href
            elif "mp4" in label_l or "download" in label_l:
                # Prefer snapcdn proxy links first because direct tiktokcdn-us links can reset in CN
                if "snapcdn" in href:
                    res.sd_urls.insert(0, href)
                else:
                    res.sd_urls.append(href)

        return res

    def resolve_tiksave_hd(self, video_url: str) -> TikSaveLinkSet:
        """Query https://tiksave.io/en ajaxSearch API to get the highest-definition HD MP4 download URL."""
        payload = self._post_form_polite(
            TIKSAVE_SEARCH_URL,
            origin="https://tiksave.io",
            referer="https://tiksave.io/en",
            data={"q": video_url, "lang": "en"},
            lock=self._tiksave_lock,
            ts_attr="_last_tiksave_ts",
            min_gap=1.8,
        )
        if payload.get("status") != "ok":
            raise RuntimeError(payload.get("msg") or "tiksave.io 解析失败")
        if payload.get("msg") and not payload.get("data"):
            raise RuntimeError(re.sub(r"<[^>]+>", "", str(payload["msg"])))
        return self.parse_tiksave_html(video_url, payload.get("data") or "")

    def build_cover_cache_path(self, site_id: str, video_id: str) -> Path:
        acct = TIKTOK_ACCOUNTS.get(site_id)
        group_label = sanitize_filename(acct["name_zh"] if acct else (site_id or "其他"))
        cover_dir = self.config.download_dir / "TikTok" / group_label / "_covers"
        cover_dir.mkdir(parents=True, exist_ok=True)
        return cover_dir / f"{sanitize_filename(video_id)}.jpg"

    def download_cover(self, site_id: str, video_id: str, cover_url: str) -> str:
        """Download and cache video cover locally so covers never expire (fast single attempt)."""
        if not cover_url:
            return ""
        target = self.build_cover_cache_path(site_id, video_id)
        if target.exists() and target.stat().st_size > 100:
            return str(target)
        tmp = target.with_suffix(f".{threading.get_ident()}.part")
        try:
            resp = self.http._get_session(cover_url).get(
                cover_url,
                headers={"Referer": "https://www.tiktok.com/"},
                timeout=(6.0, 12.0),
            )
            resp.raise_for_status()
            data = resp.content
            ctype = resp.headers.get("Content-Type", "")
            if not _is_valid_image_bytes(data, ctype):
                return ""
            tmp.write_bytes(data)
            tmp.replace(target)
            return str(target)
        except Exception as exc:
            logger.debug("TikTok cover fetch failed (%s): %s", video_id, exc)
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            return ""

    def build_video_dir(self, video: TikTokVideo) -> Path:
        acct = TIKTOK_ACCOUNTS.get(video.site_id)
        group_label = sanitize_filename(acct["name_zh"] if acct else (video.site_id or "其他"))
        if video.matched_member_names:
            member_folder = sanitize_filename("_".join(video.matched_member_names[:2]), max_len=36)
        else:
            member_folder = "团体综合"
        date_part = (video.published_at or "unknown")[:10].replace("/", "-")
        clean_title = re.sub(r"#\S+", "", video.title or "").strip()
        title_part = sanitize_filename(clean_title, max_len=30)
        folder = f"{date_part}_{sanitize_filename(video.video_id)}"
        if title_part:
            folder = f"{folder}_{title_part}"
        dest = self.config.download_dir / "TikTok" / group_label / member_folder / folder
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    def _download_ranged_mp4(
        self,
        url: str,
        tmp: Path,
        total_size: int,
        workers: int = 10,
        chunk_size: int = 512 * 1024,
        progress_cb: Any = None,
    ) -> int:
        """Multi-threaded HTTP 206 Range chunked download with per-chunk retry & live progress."""
        ranges: list[tuple[int, int]] = []
        pos = 0
        while pos < total_size:
            end = min(total_size - 1, pos + chunk_size - 1)
            ranges.append((pos, end))
            pos = end + 1

        with tmp.open("wb") as fp:
            fp.truncate(total_size)

        write_lock = threading.Lock()
        first_header = bytearray()
        done_bytes = 0

        def _fetch_chunk(start: int, end: int) -> int:
            nonlocal done_bytes
            expected = end - start + 1
            last_err: Exception | None = None
            for attempt in range(1, 4):
                try:
                    resp = self.http._get_session(url).get(
                        url,
                        headers={"Referer": "https://tiksave.io/", "Range": f"bytes={start}-{end}"},
                        timeout=(15.0, 90.0),
                        allow_redirects=True,
                    )
                    if resp.status_code not in (200, 206):
                        resp.raise_for_status()
                    data = resp.content
                    if len(data) != expected:
                        if resp.status_code == 200 and len(data) == total_size:
                            data = data[start : end + 1]
                        else:
                            raise ValueError(f"Chunk {start}-{end} truncated: got {len(data)}/{expected}")
                    with write_lock:
                        with tmp.open("r+b") as fp:
                            fp.seek(start)
                            fp.write(data)
                        if start == 0:
                            first_header[:] = data[:32]
                        done_bytes += expected
                        cur_done = done_bytes
                    if progress_cb:
                        try:
                            progress_cb(cur_done, total_size)
                        except Exception:
                            pass
                    return expected
                except Exception as exc:
                    last_err = exc
                    if attempt < 3:
                        time.sleep(0.8 * attempt)
            raise RuntimeError(f"分段 {start}-{end} 下载失败: {last_err}")

        with ThreadPoolExecutor(max_workers=min(workers, len(ranges))) as pool:
            futs = [pool.submit(_fetch_chunk, a, b) for a, b in ranges]
            for fut in as_completed(futs):
                fut.result()

        if b"ftyp" not in bytes(first_header[:32]):
            raise ValueError("下载内容不是有效的 MP4 视频文件")
        return total_size

    def _stream_download_mp4(
        self,
        url: str,
        target: Path,
        timeout: float = 120.0,
        progress_cb: Any = None,
    ) -> int:
        tmp = target.parent / f".{target.name}.{threading.get_ident()}.part"
        try:
            total_size = 0
            supports_range = False
            try:
                probe = self.http._get_session(url).get(
                    url,
                    headers={"Referer": "https://tiksave.io/", "Range": "bytes=0-1023"},
                    timeout=(15.0, 20.0),
                    allow_redirects=True,
                )
                ct_probe = (probe.headers.get("Content-Type") or "").lower()
                if probe.status_code == 206 and not ct_probe.startswith("text/html"):
                    cr = probe.headers.get("Content-Range") or ""
                    if "/" in cr:
                        total_str = cr.rsplit("/", 1)[-1].strip()
                        if total_str.isdigit():
                            total_size = int(total_str)
                            supports_range = total_size >= 1024 * 1024
                probe.close()
            except Exception:
                supports_range = False

            if supports_range and total_size > 0:
                workers = max(6, min(int(self.config.get("max_download_workers", default=8)) + 2, 12))
                size = self._download_ranged_mp4(url, tmp, total_size, workers=workers, progress_cb=progress_cb)
                tmp.replace(target)
                return size

            resp = self.http._get_session(url).get(
                url,
                headers={"Referer": "https://tiksave.io/"},
                stream=True,
                timeout=(15.0, timeout),
                allow_redirects=True,
            )
            resp.raise_for_status()
            ct = (resp.headers.get("Content-Type") or "").lower()
            if ct.startswith("text/html"):
                raise ValueError(f"下载链接返回 HTML 页面而非视频 ({ct})")
            content_len = int(resp.headers.get("Content-Length") or "0")
            total = 0
            header_buf = bytearray()
            with tmp.open("wb") as fp:
                for chunk in resp.iter_content(chunk_size=131072):
                    if not chunk:
                        continue
                    if len(header_buf) < 32:
                        header_buf.extend(chunk[: 32 - len(header_buf)])
                    fp.write(chunk)
                    total += len(chunk)
                    if progress_cb and content_len > 0:
                        try:
                            progress_cb(total, content_len)
                        except Exception:
                            pass
            resp.close()
            if total < 4096:
                raise ValueError(f"下载的视频文件过小 ({total} bytes)")
            if b"ftyp" not in bytes(header_buf[:32]) and not ct.startswith(("video/", "application/octet-stream")):
                raise ValueError("下载内容不是有效的 MP4 视频文件")
            tmp.replace(target)
            return total
        except Exception:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            raise

    def download_hd_video(
        self,
        video: TikTokVideo,
        pre_resolved: TikSaveLinkSet | None = None,
        progress_cb: Any = None,
    ) -> TikTokVideo:
        """Resolve highest-definition HD MP4 via tiksave.io and save locally along with cover & meta.json."""
        dest_dir = self.build_video_dir(video)
        member_prefix = sanitize_filename("_".join(video.matched_member_names[:2]), max_len=24) or video.handle or "tiktok"
        date_part = (video.published_at or "unknown")[:10]

        # Skip external tiksave.io lookup completely if HD file already exists on disk!
        existing_hd = dest_dir / f"{member_prefix}_{date_part}_{video.video_id}_HD.mp4"
        link_set: TikSaveLinkSet | None = pre_resolved

        if existing_hd.exists() and existing_hd.stat().st_size > 4096:
            video.hd_local_path = str(existing_hd)
            video.hd_filename = existing_hd.name
            video.hd_size_bytes = existing_hd.stat().st_size
            video.quality_label = "HD"
            video.downloaded = True
            video.saved_dir = str(dest_dir)
        else:
            candidates: list[tuple[str, str]] = []  # (quality_label, url)
            try:
                if link_set is None:
                    link_set = self.resolve_tiksave_hd(video.video_url)
                if link_set.title and not video.title:
                    video.title = link_set.title
                    video.hashtags = extract_hashtags(video.title)
                if link_set.cover_url and not video.cover_url:
                    video.cover_url = link_set.cover_url
                if link_set.hd_url:
                    candidates.append(("HD", link_set.hd_url))
                for sd in link_set.sd_urls:
                    candidates.append(("SD", sd))
            except Exception as exc:
                logger.warning("tiksave.io HD lookup failed for %s: %s", video.video_url, exc)

            if video.fallback_dl_url:
                candidates.append(("SD", video.fallback_dl_url))

            if not candidates:
                raise RuntimeError("未能从 tiksave.io 获取到可用视频下载链接")

            last_err: Exception | None = None
            downloaded_ok = False
            for quality, dl_url in candidates:
                fname = f"{member_prefix}_{date_part}_{video.video_id}_{quality}.mp4"
                target = dest_dir / fname
                try:
                    size = self._stream_download_mp4(dl_url, target, progress_cb=progress_cb)
                    video.hd_local_path = str(target)
                    video.hd_filename = fname
                    video.hd_size_bytes = size
                    video.quality_label = quality
                    video.downloaded = True
                    video.saved_dir = str(dest_dir)
                    downloaded_ok = True
                    break
                except Exception as exc:
                    last_err = exc
                    logger.warning("Download attempt (%s) failed for %s: %s", quality, video.video_id, exc)
            if not downloaded_ok:
                raise RuntimeError(f"视频下载失败: {last_err}")

        # Ensure cover is saved both in cache and inside the video folder
        cover_cached = video.cover_local_path
        if not cover_cached or not Path(cover_cached).exists():
            cover_cached = self.download_cover(video.site_id, video.video_id, video.cover_url)
            if not cover_cached and link_set and link_set.cover_url:
                cover_cached = self.download_cover(video.site_id, video.video_id, link_set.cover_url)
            if cover_cached:
                video.cover_local_path = cover_cached
        if cover_cached and Path(cover_cached).exists():
            local_cover_copy = dest_dir / "cover.jpg"
            if not local_cover_copy.exists():
                local_cover_copy.write_bytes(Path(cover_cached).read_bytes())

        # Write meta.json
        (dest_dir / "meta.json").write_text(
            json.dumps(video.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return video
