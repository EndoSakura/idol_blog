from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

API_BASE = "https://api.message.hinatazaka46.com/v2"
TALK_URL = "https://message.hinatazaka46.com/organization/1/talk"
DEFAULT_GROUP_ID = 84
DEFAULT_MEMBER_NAME = "大野 愛実"


class HinataAuthExpiredError(RuntimeError):
    """Raised when the saved Hinatazaka Message token is missing or expired (401/403)."""


@dataclass
class HinataMessageItem:
    msg_id: int
    group_id: int
    member_id: int
    msg_type: str
    text: str
    file_url: str
    thumbnail_url: str
    published_at: str
    updated_at: str
    local_file_path: str = ""
    local_thumb_path: str = ""
    file_downloaded: bool = False
    error: str = ""


class HinataMsgClient:
    """Client for https://message.hinatazaka46.com with persistent Playwright auth capture."""

    def __init__(self, config: Any, http_client: Any):
        self.config = config
        self.http = http_client
        self._auth_lock = threading.Lock()
        self._login_lock = threading.Lock()
        self._login_in_progress = False

    @property
    def auth_file(self) -> Path:
        return self.config.path.parent / "hinata_msg_auth.json"

    @property
    def profile_dir(self) -> Path:
        p = self.config.path.parent / "hinata_msg_profile"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def media_dir(self) -> Path:
        p = self.config.download_dir / "HinataMsg" / "大野愛実"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def images_dir(self) -> Path:
        p = self.media_dir / "images"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def thumbs_dir(self) -> Path:
        p = self.media_dir / "thumbs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def videos_dir(self) -> Path:
        p = self.media_dir / "videos"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def texts_dir(self) -> Path:
        p = self.media_dir / "texts"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def avatar_file(self) -> Path:
        return self.media_dir / "avatar.jpg"

    def ensure_member_avatar(self, member_id: int = 136, force: bool = False) -> Path | None:
        if not force and self.avatar_file.exists() and self.avatar_file.stat().st_size > 0:
            return self.avatar_file
        try:
            headers = self._api_headers()
            resp = requests.get(f"{API_BASE}/members/{member_id}", headers=headers, timeout=15)
            if resp.status_code in (401, 403):
                return self.avatar_file if self.avatar_file.exists() else None
            resp.raise_for_status()
            thumb_url = str((resp.json() or {}).get("thumbnail") or "").strip()
            if not thumb_url:
                return None
            img_resp = requests.get(thumb_url, timeout=30)
            img_resp.raise_for_status()
            tmp = self.avatar_file.with_suffix(".jpg.part")
            tmp.write_bytes(img_resp.content)
            tmp.replace(self.avatar_file)
            return self.avatar_file
        except Exception as exc:
            logger.warning("Failed fetching hinata msg member avatar: %s", exc)
            return self.avatar_file if self.avatar_file.exists() else None

    def load_auth(self) -> dict[str, Any]:
        with self._auth_lock:
            if not self.auth_file.exists():
                return {}
            try:
                data = json.loads(self.auth_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_auth(self, auth: dict[str, Any]) -> None:
        with self._auth_lock:
            self.auth_file.parent.mkdir(parents=True, exist_ok=True)
            self.auth_file.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")

    def clear_auth(self) -> None:
        with self._auth_lock:
            if self.auth_file.exists():
                self.auth_file.unlink(missing_ok=True)

    def auth_status(self) -> dict[str, Any]:
        auth = self.load_auth()
        has_token = bool(auth.get("authorization"))
        return {
            "logged_in": has_token,
            "updated_at": auth.get("updated_at", ""),
            "login_in_progress": self._login_in_progress,
            "expired": bool(auth.get("expired", False)),
        }

    def mark_expired(self) -> None:
        auth = self.load_auth()
        if auth:
            auth["expired"] = True
            self.save_auth(auth)
        cb = getattr(self, "_risk_cb", None)
        if cb:
            try:
                cb("hinata_msg", "auth_expired", "日向坂 MSG 登录凭证已失效（HTTP 401/403）")
            except Exception:
                pass

    def _capture_auth_from_browser(self, *, headless: bool, timeout_seconds: int) -> dict[str, Any]:
        """Launch persistent Edge/Chrome context to capture fresh Firebase Bearer headers."""
        if not self._login_lock.acquire(blocking=False):
            return {"ok": False, "message": "登录窗口已在运行中，请在弹出的浏览器窗口中完成登录"}

        self._login_in_progress = not headless
        captured: dict[str, str] = {}
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                context = None
                last_err: Exception | None = None
                for ch in ("msedge", "chrome", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "user_data_dir": str(self.profile_dir),
                            "headless": headless,
                            "args": ["--disable-blink-features=AutomationControlled"],
                        }
                        if ch:
                            kwargs["channel"] = ch
                        context = p.chromium.launch_persistent_context(**kwargs)
                        break
                    except Exception as exc:
                        last_err = exc
                        continue

                if context is None:
                    return {"ok": False, "message": f"无法启动浏览器进行登录：{last_err}"}

                try:
                    page = context.pages[0] if context.pages else context.new_page()

                    def _on_request(req: Any) -> None:
                        try:
                            url = req.url or ""
                            if not url.startswith(API_BASE):
                                return
                            headers = {k.lower(): v for k, v in (req.headers or {}).items()}
                            auth_val = headers.get("authorization", "")
                            if auth_val and auth_val.lower().startswith("bearer "):
                                captured["authorization"] = auth_val
                                if headers.get("x-talk-app-id"):
                                    captured["x_talk_app_id"] = headers["x-talk-app-id"]
                                if headers.get("x-talk-app-platform"):
                                    captured["x_talk_app_platform"] = headers["x-talk-app-platform"]
                                if headers.get("user-agent"):
                                    captured["user_agent"] = headers["user-agent"]
                        except Exception:
                            pass

                    page.on("request", _on_request)
                    page.goto(TALK_URL, wait_until="domcontentloaded", timeout=60000)

                    deadline = time.time() + max(10, timeout_seconds)
                    while time.time() < deadline:
                        if captured.get("authorization"):
                            page.wait_for_timeout(1000 if headless else 1500)
                            break
                        if not context.pages:
                            break
                        page.wait_for_timeout(500)

                    if not captured.get("authorization"):
                        return {"ok": False, "message": "未检测到登录凭证（可能已关闭窗口或超时）"}

                    auth_data = {
                        "authorization": captured["authorization"],
                        "x_talk_app_id": captured.get("x_talk_app_id", "jp.co.sonymusic.communication.hinatazaka.web"),
                        "x_talk_app_platform": captured.get("x_talk_app_platform", "web"),
                        "user_agent": captured.get("user-agent", ""),
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "expired": False,
                    }
                    self.save_auth(auth_data)
                    return {"ok": True, "message": "登录成功，已保存凭证", "updated_at": auth_data["updated_at"]}
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except ImportError:
            return {"ok": False, "message": "未安装 playwright，请先运行 pip install playwright"}
        except Exception as exc:
            logger.warning("HinataMsg browser auth capture (headless=%s) failed: %s", headless, exc)
            return {"ok": False, "message": f"登录失败：{exc}"}
        finally:
            self._login_in_progress = False
            self._login_lock.release()

    def login_interactive(self, timeout_seconds: int = 300) -> dict[str, Any]:
        """Launch a visible persistent Edge/Chrome window for user login and capture API headers."""
        return self._capture_auth_from_browser(headless=False, timeout_seconds=timeout_seconds)

    def refresh_auth_silent(self, timeout_seconds: int = 25) -> bool:
        """Silently refresh the short-lived Firebase Bearer token using the saved browser profile."""
        res = self._capture_auth_from_browser(headless=True, timeout_seconds=timeout_seconds)
        return bool(res.get("ok"))

    def _api_headers(self) -> dict[str, str]:
        auth = self.load_auth()
        token = str(auth.get("authorization") or "").strip()
        if token and auth.get("expired"):
            if self.refresh_auth_silent():
                auth = self.load_auth()
                token = str(auth.get("authorization") or "").strip()
        if not token or auth.get("expired"):
            raise HinataAuthExpiredError("尚未登录或凭证已失效，请先登录")
        headers = {
            "Authorization": token,
            "Accept": "application/json",
            "Origin": "https://message.hinatazaka46.com",
            "Referer": "https://message.hinatazaka46.com/",
            "X-Talk-App-Id": str(auth.get("x_talk_app_id") or "jp.co.sonymusic.communication.hinatazaka.web"),
            "X-Talk-App-Platform": str(auth.get("x_talk_app_platform") or "web"),
        }
        if auth.get("user_agent"):
            headers["User-Agent"] = str(auth["user_agent"])
        return headers

    def fetch_timeline(
        self,
        group_id: int = DEFAULT_GROUP_ID,
        count: int = 200,
        updated_from: str = "",
        updated_to: str = "",
    ) -> dict[str, Any]:
        headers = self._api_headers()
        params: dict[str, Any] = {
            "count": max(1, min(int(count), 200)),
            "order": "asc" if updated_from else "desc",
            "clear_unread": "true",
        }
        if updated_from:
            params["updated_from"] = updated_from
        if updated_to:
            params["created_to"] = updated_to

        url = f"{API_BASE}/groups/{group_id}/timeline"
        resp = requests.get(url, headers=headers, params=params, timeout=25)
        if resp.status_code in (401, 403):
            if self.refresh_auth_silent():
                headers = self._api_headers()
                resp = requests.get(url, headers=headers, params=params, timeout=25)
            if resp.status_code in (401, 403):
                self.mark_expired()
                raise HinataAuthExpiredError("登录凭证已失效（HTTP 401/403），请重新登录")
        resp.raise_for_status()
        data = resp.json()
        raw_msgs = data.get("messages") or []
        items: list[HinataMessageItem] = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            items.append(
                HinataMessageItem(
                    msg_id=int(m.get("id") or 0),
                    group_id=int(m.get("group_id") or group_id),
                    member_id=int(m.get("member_id") or 136),
                    msg_type=str(m.get("type") or "text"),
                    text=str(m.get("text") or ""),
                    file_url=str(m.get("file") or ""),
                    thumbnail_url=str(m.get("thumbnail") or ""),
                    published_at=str(m.get("published_at") or ""),
                    updated_at=str(m.get("updated_at") or ""),
                )
            )
        return {
            "queried_at": str(data.get("queried_at") or ""),
            "messages": items,
        }

    def download_media_file(
        self,
        url: str,
        msg_id: int,
        is_thumb: bool = False,
        msg_type: str = "",
    ) -> str:
        if not url:
            return ""
        try:
            parsed = urlparse(url)
            name = Path(parsed.path).name
            if not name:
                name = f"{msg_id}_{'thumb' if is_thumb else 'file'}.bin"
            if is_thumb and not name.startswith("thumb_"):
                name = f"thumb_{name}"
            if is_thumb:
                target_dir = self.thumbs_dir
            else:
                is_video = msg_type == "video" or Path(name).suffix.lower() in (".mp4", ".mov", ".m4v", ".webm")
                target_dir = self.videos_dir if is_video else self.images_dir
            dest = target_dir / name
            if dest.exists() and dest.stat().st_size > 0:
                return str(dest)
            resp = requests.get(url, timeout=60, stream=True)
            resp.raise_for_status()
            tmp = dest.with_suffix(dest.suffix + ".part")
            with tmp.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
            tmp.replace(dest)
            return str(dest)
        except Exception as exc:
            logger.warning("Failed downloading hinata msg media %s: %s", url, exc)
            return ""

    def save_text_file(
        self,
        msg_id: int,
        published_at: str,
        text: str,
        text_zh: str = "",
    ) -> str:
        clean_text = (text or "").strip()
        if not clean_text:
            return ""
        try:
            date_prefix = (published_at or "")[:10].replace("-", "") or "unknown"
            dest = self.texts_dir / f"{date_prefix}_{msg_id}.txt"
            lines = [f"时间: {published_at}", "", clean_text]
            if (text_zh or "").strip():
                lines.extend(["", "----- 中文翻译 -----", "", text_zh.strip()])
            dest.write_text("\n".join(lines), encoding="utf-8")
            return str(dest)
        except Exception as exc:
            logger.warning("Failed saving hinata msg text %s: %s", msg_id, exc)
            return ""
