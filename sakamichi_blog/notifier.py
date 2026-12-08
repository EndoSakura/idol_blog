"""Multi-channel notification dispatcher (SSE real-time push, Windows Toast, Bark iOS, Webhooks)."""
from __future__ import annotations

import base64
import logging
import queue
import subprocess
import sys
import threading
from typing import Any
from urllib.parse import quote

from .config import ConfigManager
from .http_client import HttpClient
from .models import BlogPost, IgPost
from .providers import PROVIDER_CLASSES

logger = logging.getLogger(__name__)


class EventBus:
    """In-memory pub/sub bus powering Server-Sent Events (SSE) to PC & iOS Web UI clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any] | None]] = set()

    def subscribe(self) -> queue.Queue[dict[str, Any] | None]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        msg: dict[str, Any] = {"event": event_type, "data": data}
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    pass

    def close_all(self) -> None:
        """Signal all active SSE subscribers to disconnect cleanly during shutdown."""
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except Exception:
                    pass


_LOCAL_SERVER_PORT: int = 0


def set_local_server_port(port: int) -> None:
    global _LOCAL_SERVER_PORT
    _LOCAL_SERVER_PORT = int(port or 0)


def _send_windows_toast(title: str, body: str, open_path: str = "", action_label: str = "打开文件夹") -> bool:
    """Show a native Windows 10/11 Toast notification safely with optional click-to-open-folder action."""
    if sys.platform != "win32":
        return False

    def _xml_escape(s: str) -> str:
        # Remove control chars & single-quoted here-string terminator sequences
        cleaned = "".join(ch for ch in s if ch >= " " or ch == "\t")
        cleaned = cleaned.replace("'@", "' @")
        return (
            cleaned.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&apos;")
        )

    t_esc = _xml_escape(title[:80])
    b_esc = _xml_escape(body[:200])

    launch_attr = ""
    actions_xml = ""
    if open_path:
        from pathlib import Path

        try:
            p = Path(open_path).resolve()
            folder_p = p.parent if p.is_file() else p
            if folder_p.exists():
                if _LOCAL_SERVER_PORT > 0:
                    from urllib.parse import quote

                    target_uri = f"http://127.0.0.1:{_LOCAL_SERVER_PORT}/api/open-folder?path={quote(str(folder_p))}"
                else:
                    target_uri = folder_p.as_uri()
                uri_esc = _xml_escape(target_uri)
                lbl_esc = _xml_escape(action_label)
                launch_attr = f' activationType="protocol" launch="{uri_esc}"'
                actions_xml = (
                    f'<actions>'
                    f'<action content="{lbl_esc}" activationType="protocol" arguments="{uri_esc}" />'
                    f'</actions>'
                )
        except Exception:
            pass

    # Single-quoted PowerShell here-string (@'...'@) performs ZERO variable/expression expansion!
    ps_script = (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
        "$xml = @'\n"
        f"<toast{launch_attr}><visual><binding template=\"ToastGeneric\">"
        f"<text>{t_esc}</text><text>{b_esc}</text>"
        f"</binding></visual>{actions_xml}</toast>\n"
        "'@\n"
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        "$doc.LoadXml($xml)\n"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)\n"
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Windows PowerShell')\n"
        "$notifier.Show($toast)\n"
    )
    encoded_cmd = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", encoded_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        return True
    except Exception as exc:
        logger.debug("Windows toast failed: %s", exc)
        return False


def _resp_ok(resp: Any, ok_field: tuple[str, Any] | None = None) -> bool:
    """Verify HTTP 2xx and optional JSON API status code."""
    if getattr(resp, "status_code", 500) >= 400:
        return False
    if ok_field is None:
        return True
    key, expected = ok_field
    try:
        data = resp.json()
        if isinstance(data, dict) and key in data:
            return data[key] == expected
    except Exception:
        pass
    return True


class Notifier:
    def __init__(self, config: ConfigManager, http: HttpClient, event_bus: EventBus) -> None:
        self.config = config
        self.http = http
        self.event_bus = event_bus

    def is_quiet_hours(self) -> bool:
        """Return True if quiet hours are enabled and current local time is inside [start, end)."""
        cfg = self.config.get("notifications", default={}) or {}
        if not bool(cfg.get("quiet_hours_enabled", False)):
            return False
        start_h = int(cfg.get("quiet_start_hour", 22)) % 24
        end_h = int(cfg.get("quiet_end_hour", 9)) % 24
        from datetime import datetime

        now_h = datetime.now().hour
        if start_h == end_h:
            return False
        if start_h > end_h:
            return now_h >= start_h or now_h < end_h
        return start_h <= now_h < end_h

    def notify_new_post(self, post: BlogPost, web_base_url: str = "") -> list[str]:
        """Dispatch update notification across all enabled channels. Returns list of channels triggered."""
        cfg = self.config.get("notifications", default={}) or {}
        site_cls = PROVIDER_CLASSES.get(post.site_id)
        group_name = site_cls.site_info.name_zh if site_cls else post.site_id
        member_name = post.member_name_zh or post.member_name_ja
        title_str = post.title or "(无标题)"
        img_cnt = len(post.image_urls)

        headline = f"[{group_name}] {member_name} 更新博客啦！"
        summary = f"《{title_str}》· 共 {img_cnt} 张图片"
        if post.downloaded_count > 0:
            summary += f"（已自动保存 {post.downloaded_count} 张）"
        jump_url = web_base_url or post.url

        channels: list[str] = []

        # 1. Live Web UI SSE push
        self.event_bus.publish(
            "new_post",
            {
                "site_id": post.site_id,
                "group_name": group_name,
                "post_id": post.post_id,
                "member_id": post.member_id,
                "member_name_zh": post.member_name_zh,
                "member_name_ja": post.member_name_ja,
                "title": title_str,
                "published_at": post.published_at,
                "image_count": img_cnt,
                "downloaded_count": post.downloaded_count,
                "saved_dir": post.saved_dir,
                "url": post.url,
                "headline": headline,
                "summary": summary,
            },
        )
        channels.append("web_sse")

        # 2. Windows desktop toast (click toast or action button to open saved blog folder)
        if self.is_quiet_hours():
            return channels

        if cfg.get("windows_toast", True):
            if _send_windows_toast(headline, summary, open_path=post.saved_dir or "", action_label="打开图片文件夹"):
                channels.append("windows_toast")

        # 3. Webhook / Mobile push
        wh_type = (cfg.get("webhook_type") or "none").lower()
        if wh_type != "none":
            ok, err = self._send_webhook(wh_type, cfg, headline, summary, jump_url, post)
            if ok:
                channels.append(wh_type)
            elif err:
                logger.warning("Webhook (%s) failed: %s", wh_type, err)

        return channels

    def notify_tiktok_downloaded(self, video: dict[str, Any]) -> None:
        """Show Windows desktop toast with one-click '打开视频文件夹' button when a TikTok HD download completes."""
        cfg = self.config.get("notifications", default={}) or {}
        if not cfg.get("windows_toast", True):
            return
        names = " / ".join(video.get("matched_member_names") or [])
        site_cls = PROVIDER_CLASSES.get(video.get("site_id", ""))
        group_name = site_cls.site_info.name_zh if site_cls else (video.get("site_id") or "TikTok")
        label = names or group_name
        sz_mb = (int(video.get("hd_size_bytes") or 0)) / (1024 * 1024)
        qual = video.get("quality_label") or "HD"
        headline = f"[TikTok {qual}] {label} 原视频下载完成"
        title_snippet = (video.get("title") or "").strip()[:60]
        summary = f"{sz_mb:.1f} MB · {title_snippet}" if title_snippet else f"大小 {sz_mb:.1f} MB，点击打开视频文件夹"
        _send_windows_toast(
            headline,
            summary,
            open_path=video.get("saved_dir") or video.get("hd_local_path") or "",
            action_label="打开视频文件夹",
        )

    def notify_new_ig_post(self, post: IgPost, web_base_url: str = "") -> list[str]:
        """Dispatch update notification when a member posts a new Instagram update or Story."""
        cfg = self.config.get("notifications", default={}) or {}
        site_cls = PROVIDER_CLASSES.get(post.site_id)
        group_name = site_cls.site_info.name_zh if site_cls else post.site_id
        member_name = post.member_name_zh or post.member_name_ja or f"@{post.handle}"
        is_story = getattr(post, "post_type", "") == "story"
        img_cnt = len(post.image_urls)
        vid_cnt = int(getattr(post, "video_count", 0) or 0)

        if is_story:
            cap_snippet = (post.caption or "").strip().replace("\n", " ")[:48] or "Instagram 24小时快拍"
            headline = f"[{group_name} IG 快拍] {member_name} 发布新快拍！"
            media_desc = "🎬 快拍视频" if vid_cnt > 0 else "📷 快拍原图"
        else:
            cap_snippet = (post.caption or "").strip().replace("\n", " ")[:48] or "Instagram 新动态"
            headline = f"[{group_name} IG] {member_name} 发布新动态！"
            media_desc = (
                f"🎬 {vid_cnt} 个视频"
                if (vid_cnt > 0 and img_cnt <= 1 and post.post_type == "video")
                else f"共 {img_cnt} 张图片" + (f" + {vid_cnt} 个视频" if vid_cnt > 0 else "")
            )
        summary = f"{cap_snippet} · {media_desc}"
        if post.downloaded_count > 0 or getattr(post, "video_downloaded", False):
            saved_bits = []
            if post.downloaded_count > 0:
                saved_bits.append(f"{post.downloaded_count} 图")
            if getattr(post, "video_downloaded", False):
                saved_bits.append("视频已存")
            summary += f"（已永久保存 {' / '.join(saved_bits)}）"
        jump_url = web_base_url or post.url

        channels: list[str] = []

        self.event_bus.publish(
            "new_ig_post",
            {
                "site_id": post.site_id,
                "group_name": group_name,
                "shortcode": post.shortcode,
                "handle": post.handle,
                "post_type": post.post_type,
                "is_story": is_story,
                "member_id": post.member_id,
                "member_name_zh": post.member_name_zh,
                "member_name_ja": post.member_name_ja,
                "caption": post.caption,
                "published_at": post.published_at,
                "image_count": img_cnt,
                "downloaded_count": post.downloaded_count,
                "saved_dir": post.saved_dir,
                "url": post.url,
                "headline": headline,
                "summary": summary,
            },
        )
        channels.append("web_sse")

        if self.is_quiet_hours():
            return channels

        if cfg.get("windows_toast", True):
            if _send_windows_toast(headline, summary, open_path=post.saved_dir or "", action_label="打开 IG 图片文件夹"):
                channels.append("windows_toast")

        wh_type = (cfg.get("webhook_type") or "none").lower()
        if wh_type != "none":
            pseudo = BlogPost(
                site_id=post.site_id,
                post_id=f"ig:{post.shortcode}",
                url=post.url,
                title=cap_snippet,
                published_at=post.published_at,
                member_id=post.member_id,
                member_name_ja=post.member_name_ja,
                member_name_zh=post.member_name_zh,
                image_urls=post.image_urls,
                saved_dir=post.saved_dir,
                downloaded_count=post.downloaded_count,
            )
            ok, err = self._send_webhook(wh_type, cfg, headline, summary, jump_url, pseudo)
            if ok:
                channels.append(wh_type)
            elif err:
                logger.warning("IG Webhook (%s) failed: %s", wh_type, err)

        return channels

    def notify_new_tiktok_video(self, video: dict[str, Any], web_base_url: str = "") -> list[str]:
        """Dispatch update notification when background monitor detects a new official TikTok video."""
        cfg = self.config.get("notifications", default={}) or {}
        site_id = str(video.get("site_id") or "")
        site_cls = PROVIDER_CLASSES.get(site_id)
        group_name = site_cls.site_info.name_zh if site_cls else site_id
        names = " / ".join(video.get("matched_member_names") or [])
        who = names or group_name
        title_snippet = (video.get("title") or "").strip().replace("\n", " ")[:48] or "TikTok 新视频"

        headline = f"[{group_name} TikTok] {who} 发布新视频！"
        summary = title_snippet + ("（已自动保存 HD 原视频）" if video.get("downloaded") else "")
        jump_url = web_base_url or str(video.get("video_url") or "")

        channels: list[str] = []
        self.event_bus.publish(
            "new_tiktok_video",
            {
                "site_id": site_id,
                "group_name": group_name,
                "video_id": video.get("video_id", ""),
                "title": title_snippet,
                "published_at": video.get("published_at", ""),
                "matched_member_names": video.get("matched_member_names") or [],
                "downloaded": bool(video.get("downloaded")),
                "saved_dir": video.get("saved_dir") or "",
                "hd_local_path": video.get("hd_local_path") or "",
                "url": video.get("video_url") or "",
                "headline": headline,
                "summary": summary,
            },
        )
        channels.append("web_sse")

        if self.is_quiet_hours():
            return channels

        if cfg.get("windows_toast", True):
            if _send_windows_toast(
                headline,
                summary,
                open_path=video.get("saved_dir") or video.get("hd_local_path") or "",
                action_label="打开视频文件夹",
            ):
                channels.append("windows_toast")

        wh_type = (cfg.get("webhook_type") or "none").lower()
        if wh_type != "none":
            pseudo = BlogPost(
                site_id=site_id,
                post_id=f"tt:{video.get('video_id', '')}",
                url=str(video.get("video_url") or ""),
                title=title_snippet,
                published_at=str(video.get("published_at") or ""),
                member_id="",
                member_name_ja=who,
                member_name_zh=who,
                image_urls=[video["cover_url"]] if video.get("cover_url") else [],
                saved_dir=str(video.get("saved_dir") or ""),
                downloaded_count=1 if video.get("downloaded") else 0,
            )
            ok, err = self._send_webhook(wh_type, cfg, headline, summary, jump_url, pseudo)
            if ok:
                channels.append(wh_type)
            elif err:
                logger.warning("TikTok Webhook (%s) failed: %s", wh_type, err)

        return channels

    def notify_new_youtube_video(self, video: dict[str, Any], web_base_url: str = "") -> list[str]:
        """Dispatch update notification when background monitor detects a new official YouTube video."""
        cfg = self.config.get("notifications", default={}) or {}
        site_id = str(video.get("site_id") or "")
        site_cls = PROVIDER_CLASSES.get(site_id)
        group_name = site_cls.site_info.name_zh if site_cls else site_id
        ch_name = str(video.get("channel_name") or group_name)
        names = " / ".join(video.get("matched_member_names") or [])
        title_snippet = (video.get("title") or "").strip()[:56] or "YouTube 新视频"

        headline = f"[{ch_name}] 发布新视频！"
        summary = f"{title_snippet}" + (f" · #{names}" if names else "")
        jump_url = web_base_url or str(video.get("video_url") or "")

        channels: list[str] = []
        self.event_bus.publish(
            "new_youtube_video",
            {
                "site_id": site_id,
                "group_name": group_name,
                "channel_name": ch_name,
                "video_id": video.get("video_id", ""),
                "title": title_snippet,
                "published_at": video.get("published_at", ""),
                "matched_member_names": video.get("matched_member_names") or [],
                "url": video.get("video_url") or "",
                "headline": headline,
                "summary": summary,
            },
        )
        channels.append("web_sse")

        if self.is_quiet_hours():
            return channels

        if cfg.get("windows_toast", True):
            if _send_windows_toast(headline, summary):
                channels.append("windows_toast")

        wh_type = (cfg.get("webhook_type") or "none").lower()
        if wh_type != "none":
            pseudo = BlogPost(
                site_id=site_id,
                post_id=f"yt:{video.get('video_id', '')}",
                url=str(video.get("video_url") or ""),
                title=title_snippet,
                published_at=str(video.get("published_at") or ""),
                member_id="",
                member_name_ja=ch_name,
                member_name_zh=names or ch_name,
                image_urls=[video["thumbnail_url"]] if video.get("thumbnail_url") else [],
            )
            ok, err = self._send_webhook(wh_type, cfg, headline, summary, jump_url, pseudo)
            if ok:
                channels.append(wh_type)
            elif err:
                logger.warning("YouTube Webhook (%s) failed: %s", wh_type, err)

        return channels

    def send_test_notification(self, web_base_url: str = "") -> dict[str, Any]:
        cfg = self.config.get("notifications", default={}) or {}
        wh_type = (cfg.get("webhook_type") or "none").lower()
        dummy = BlogPost(
            site_id="sakurazaka46",
            post_id="test",
            url=web_base_url or "https://sakurazaka46.com/s/s46/diary/blog/list?ima=0000",
            title="测试通知：博客更新监控已就绪",
            published_at="刚刚",
            member_id="00",
            member_name_ja="坂道ブログ通知",
            member_name_zh="坂道博客助手",
            image_urls=[],
        )
        channels = self.notify_new_post(dummy, web_base_url=web_base_url)
        warning = ""
        if wh_type != "none" and wh_type not in channels:
            warning = f"外部推送渠道 ({wh_type}) 发送失败，请检查配置的地址或密钥是否正确"
        return {"ok": True, "channels": channels, "warning": warning}

    def _send_webhook(
        self,
        wh_type: str,
        cfg: dict[str, Any],
        headline: str,
        summary: str,
        jump_url: str,
        post: BlogPost,
    ) -> tuple[bool, str]:
        try:
            if wh_type == "bark":
                bark_base = (cfg.get("bark_url") or cfg.get("webhook_url") or "").strip().rstrip("/")
                if not bark_base:
                    return False, "bark_url is empty"
                payload: dict[str, Any] = {
                    "title": headline,
                    "body": summary,
                    "group": "坂道博客",
                    "url": jump_url,
                }
                if post.image_urls:
                    payload["icon"] = post.image_urls[0]
                resp = self.http.post_json(bark_base, payload)
                if _resp_ok(resp, ("code", 200)):
                    return True, ""
                # Fallback GET style: https://api.day.app/<key>/<title>/<body>
                get_url = f"{bark_base}/{quote(headline, safe='')}/{quote(summary, safe='')}?group={quote('坂道博客')}&url={quote(jump_url, safe='')}"
                self.http.get_text(get_url, timeout=10)
                return True, ""

            if wh_type == "telegram":
                token = (cfg.get("telegram_bot_token") or "").strip()
                chat_id = (cfg.get("telegram_chat_id") or "").strip()
                if not token or not chat_id:
                    return False, "telegram_bot_token or telegram_chat_id is empty"
                api_url = f"https://api.telegram.org/bot{token}/sendMessage"
                text = f"{headline}\n{summary}\n{post.url}"
                resp = self.http.post_json(api_url, {"chat_id": chat_id, "text": text})
                return (_resp_ok(resp, ("ok", True)), f"HTTP {resp.status_code}")

            if wh_type == "discord":
                url = (cfg.get("webhook_url") or "").strip()
                if not url:
                    return False, "webhook_url is empty"
                embed: dict[str, Any] = {
                    "title": headline,
                    "description": f"{summary}\n[查看原文]({post.url})",
                    "url": jump_url,
                }
                if post.image_urls:
                    embed["thumbnail"] = {"url": post.image_urls[0]}
                resp = self.http.post_json(url, {"embeds": [embed]})
                return (_resp_ok(resp), f"HTTP {resp.status_code}")

            if wh_type == "serverchan":
                sendkey = (cfg.get("serverchan_key") or "").strip()
                if not sendkey:
                    return False, "serverchan_key is empty"
                api_url = f"https://sctapi.ftqq.com/{sendkey}.send"
                resp = self.http.post_json(api_url, {"title": headline, "desp": f"{summary}\n\n[原文链接]({post.url})"})
                return (_resp_ok(resp, ("code", 0)), f"HTTP {resp.status_code}")

            if wh_type == "pushplus":
                token = (cfg.get("pushplus_token") or "").strip()
                if not token:
                    return False, "pushplus_token is empty"
                resp = self.http.post_json(
                    "https://www.pushplus.plus/send",
                    {"token": token, "title": headline, "content": f"{summary}<br><a href='{post.url}'>查看原文</a>"},
                )
                return (_resp_ok(resp, ("code", 200)), f"HTTP {resp.status_code}")

            if wh_type == "feishu":
                url = (cfg.get("webhook_url") or "").strip()
                if not url:
                    return False, "webhook_url is empty"
                resp = self.http.post_json(url, {"msg_type": "text", "content": {"text": f"{headline}\n{summary}\n{post.url}"}})
                return (_resp_ok(resp, ("code", 0)), f"HTTP {resp.status_code}")

            if wh_type == "dingtalk":
                url = (cfg.get("webhook_url") or "").strip()
                if not url:
                    return False, "webhook_url is empty"
                resp = self.http.post_json(url, {"msgtype": "text", "text": {"content": f"{headline}\n{summary}\n{post.url}"}})
                return (_resp_ok(resp, ("errcode", 0)), f"HTTP {resp.status_code}")

            if wh_type == "wecom":
                url = (cfg.get("webhook_url") or "").strip()
                if not url:
                    return False, "webhook_url is empty"
                resp = self.http.post_json(url, {"msgtype": "text", "text": {"content": f"{headline}\n{summary}\n{post.url}"}})
                return (_resp_ok(resp, ("errcode", 0)), f"HTTP {resp.status_code}")

            if wh_type == "custom":
                url = (cfg.get("webhook_url") or "").strip()
                if not url:
                    return False, "webhook_url is empty"
                resp = self.http.post_json(
                    url,
                    {
                        "event": "blog_update",
                        "headline": headline,
                        "summary": summary,
                        "post": post.to_dict(),
                    },
                )
                return (_resp_ok(resp), f"HTTP {resp.status_code}")
        except Exception as exc:
            return False, str(exc)
        return False, f"unknown webhook_type: {wh_type}"
