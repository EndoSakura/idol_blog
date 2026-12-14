"""Multi-threaded local HTTP + SSE Web server supporting PC browsers & iOS Safari PWA."""
from __future__ import annotations

import errno
import gzip
import hashlib
import json
import logging
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from .net_utils import build_access_urls, make_qr_svg
from .service import BlogService
from .thumbnails import ThumbnailCache

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_PROXY_IMAGE_BYTES = 15 * 1024 * 1024
_POST_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_TWEET_ID_RE = re.compile(r"^\d{10,25}$")
_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)
_COMPRESSIBLE_CTYPES = (
    "application/json",
    "text/",
    "application/javascript",
    "image/svg+xml",
    "application/manifest+json",
)
# Cache static assets in memory keyed by resolved path -> (mtime_ns, size, etag, raw_bytes, gzip_bytes)
_STATIC_CACHE: dict[Path, tuple[int, int, str, bytes, bytes]] = {}
_STATIC_CACHE_LOCK = threading.Lock()

ALLOWED_PROXY_HOSTS = frozenset({
    "sakurazaka46.com",
    "www.sakurazaka46.com",
    "cdn.sakurazaka46.com",
    "hinatazaka46.com",
    "www.hinatazaka46.com",
    "cdn.hinatazaka46.com",
    "nogizaka46.com",
    "www.nogizaka46.com",
    "cdn.nogizaka46.com",
    "bokuao.com",
    "www.bokuao.com",
    "s3-aop.plusmember.jp",
})


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


class _PayloadTooLarge(Exception):
    pass


class BlogHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, SO_REUSEADDR allows a second process to silently bind an
    # already-listening port, causing split traffic and duplicate monitors.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, server_address: tuple[str, int], service: BlogService, host_display: str, port_display: int):
        self.service = service
        self.thumb_cache = ThumbnailCache(service.config.path.parent / "cache")
        self.host_display = host_display
        self.port_display = port_display
        self.shutting_down = threading.Event()
        super().__init__(server_address, BlogRequestHandler)
        try:
            from .notifier import set_local_server_port

            set_local_server_port(int(self.server_address[1]))
        except Exception:
            pass

    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if isinstance(exc, _CLIENT_DISCONNECT_ERRORS):
            logger.debug("Client %s closed connection: %s", client_address, exc)
            return
        super().handle_error(request, client_address)


class BlogRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30.0
    server: BlogHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("HTTP %s - %s", self.address_string(), format % args)

    @property
    def service(self) -> BlogService:
        return self.server.service

    def _client_accepts_gzip(self) -> bool:
        ae = (self.headers.get("Accept-Encoding") or "").lower()
        return "gzip" in ae

    @staticmethod
    def _is_compressible(content_type: str) -> bool:
        ct = (content_type or "").split(";")[0].strip().lower()
        return any(ct.startswith(p) for p in _COMPRESSIBLE_CTYPES)

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        use_gz = len(raw) >= 1024 and self._client_accepts_gzip()
        body = gzip.compress(raw, compresslevel=5) if use_gz else raw
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = 200,
        cache_control: str = "no-cache",
        download_filename: str = "",
        extra_headers: dict[str, str] | None = None,
        already_gzipped: bool = False,
    ) -> None:
        payload = data
        use_gz = False
        if (
            not already_gzipped
            and status == 200
            and not download_filename
            and len(data) >= 1024
            and self._is_compressible(content_type)
            and self._client_accepts_gzip()
        ):
            payload = gzip.compress(data, compresslevel=5)
            use_gz = True

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        if use_gz or already_gzipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        if download_filename:
            ascii_fallback = "download" + Path(download_filename).suffix
            encoded = quote(download_filename)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}",
            )
        self.end_headers()
        self.wfile.write(payload)

    def _serve_local_image(
        self,
        p: Path,
        download: bool = False,
        thumb: bool = False,
        thumb_width: int = 480,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        st = p.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}-{"t" + str(thumb_width) if (thumb and not download) else "o"}"'
        if not download and (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return
        headers = {"ETag": etag, **(extra_headers or {})}
        if thumb and not download:
            tc = self.server.thumb_cache.get_or_create_for_file(p, max_width=thumb_width)
            if tc is not None:
                tdata, tctype = tc
                headers.setdefault("X-Thumb", "HIT")
                self._send_bytes(
                    tdata,
                    tctype,
                    cache_control="public, max-age=86400",
                    extra_headers=headers,
                )
                return
        ctype = mimetypes.guess_type(str(p))[0] or "image/jpeg"
        self._send_bytes(
            p.read_bytes(),
            ctype,
            cache_control="public, max-age=86400",
            download_filename=p.name if download else "",
            extra_headers=headers,
        )

    def _serve_image_bytes(
        self,
        data: bytes,
        ctype: str,
        cache_id: str,
        thumb: bool = False,
        thumb_width: int = 480,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        headers = dict(extra_headers or {})
        if thumb:
            tc = self.server.thumb_cache.get_or_create_for_bytes(cache_id, data, max_width=thumb_width)
            if tc is not None:
                tdata, tctype = tc
                headers.setdefault("X-Thumb", "HIT")
                self._send_bytes(
                    tdata,
                    tctype,
                    cache_control="public, max-age=86400",
                    extra_headers=headers,
                )
                return
        self._send_bytes(
            data,
            ctype,
            cache_control="public, max-age=86400",
            extra_headers=headers,
        )

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_len)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise _PayloadTooLarge("Request body too large")
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _serve_static(self, rel_path: str) -> None:
        clean = unquote(rel_path).lstrip("/") or "index.html"
        target = (STATIC_DIR / clean).resolve()
        if not (STATIC_DIR.resolve() in target.parents or target == STATIC_DIR.resolve()):
            self._send_json({"error": "Forbidden"}, status=403)
            return
        if not target.exists() or not target.is_file():
            self._send_json({"error": "Not found"}, status=404)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif target.suffix == ".json":
            ctype = "application/manifest+json; charset=utf-8"
        elif target.suffix == ".svg":
            ctype = "image/svg+xml"
        else:
            ctype = ctype or "application/octet-stream"

        st = target.stat()
        with _STATIC_CACHE_LOCK:
            cached = _STATIC_CACHE.get(target)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                _, _, etag, raw_bytes, gz_bytes = cached
            else:
                raw_bytes = target.read_bytes()
                etag = f'"{hashlib.md5(raw_bytes).hexdigest()[:16]}"'
                gz_bytes = (
                    gzip.compress(raw_bytes, compresslevel=6)
                    if len(raw_bytes) >= 1024 and self._is_compressible(ctype)
                    else b""
                )
                _STATIC_CACHE[target] = (st.st_mtime_ns, st.st_size, etag, raw_bytes, gz_bytes)

        cc = (
            "public, max-age=604800"
            if target.name in ("echarts.min.js", "fullcalendar.min.js") or target.suffix in (".png", ".svg", ".ico", ".woff2")
            else "no-cache"
        )
        inm = (self.headers.get("If-None-Match") or "").strip()
        if inm == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cc)
            self.end_headers()
            return

        if gz_bytes and self._client_accepts_gzip():
            self._send_bytes(
                gz_bytes,
                ctype,
                cache_control=cc,
                extra_headers={"ETag": etag},
                already_gzipped=True,
            )
        else:
            self._send_bytes(raw_bytes, ctype, cache_control=cc, extra_headers={"ETag": etag})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        def q1(key: str, default: str = "") -> str:
            vals = qs.get(key)
            return vals[0] if vals else default

        try:
            # Static & PWA files
            if path in ("/", "/index.html"):
                self._serve_static("index.html")
                return
            if path in ("/manifest.json", "/icon.svg", "/apple-touch-icon.png", "/style.css", "/app.js") or path.startswith("/static/"):
                rel = path.removeprefix("/static/").lstrip("/")
                self._serve_static(rel)
                return

            # SSE real-time stream
            if path == "/api/events":
                self._handle_sse()
                return

            if path == "/api/open-folder":
                ok, msg = self.service.open_local_folder(q1("path"))
                html = (
                    "<!doctype html><html><head><meta charset='utf-8'><title>打开文件夹</title></head>"
                    "<body><script>window.close();</script>"
                    f"<p>{'已在资源管理器中打开文件夹，可关闭此页面。' if ok else '打开失败：' + msg}</p>"
                    "</body></html>"
                ).encode("utf-8")
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            # Bootstrap payload
            if path == "/api/bootstrap":
                urls = build_access_urls(self.server.host_display, self.server.port_display)
                qr_svg = make_qr_svg(urls["primary_lan_url"])
                self._send_json({
                    "sites": self.service.sites_info(),
                    "tiktok_accounts": self.service.tiktok_accounts_info(),
                    "youtube_channels": self.service.youtube_channels_info(),
                    "ig_group_accounts": self.service.instagram_group_accounts_info(),
                    "x_sources": self.service.get_x_sources(),
                    "stats": self.service.storage.stats(),
                    "cache": self.service.get_cache_stats(),
                    "monitor": self.service.monitor.status(),
                    "access": {**urls, "qr_svg": qr_svg},
                    "config": self.service.config.get_all(),
                })
                return

            if path == "/api/cache/stats":
                self._send_json(self.service.get_cache_stats())
                return

            # Members search/list
            if path == "/api/members":
                q = q1("q")
                site_id = q1("site_id") or None
                starred_only = q1("starred_only") in ("1", "true", "yes")
                if q:
                    matches = self.service.search_member(q, site_id=site_id, limit=30)
                    items = [
                        {**m.member.to_dict(), "match_score": m.score, "matched_term": m.matched_term}
                        for m in matches
                        if (not starred_only or m.member.starred)
                    ]
                else:
                    members = self.service.list_members(site_id=site_id, starred_only=starred_only)
                    items = [m.to_dict() for m in members]
                self._send_json({"members": items, "total": len(items)})
                return

            # Dedicated Member Hub: GET /api/members/<site_id>/<member_id>/hub
            if path.startswith("/api/members/") and path.endswith("/hub") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, member_id = parts[3], parts[4]
                if not _POST_ID_RE.match(member_id):
                    self._send_json({"error": "无效的成员 ID"}, status=400)
                    return
                hub = self.service.get_member_hub(site_id, member_id)
                self._send_json(hub)
                return

            # Posts list (contiguous chronological global feed with has_more flag)
            if path == "/api/posts":
                site_id = q1("site_id") or None
                member_id = q1("member_id") or None
                starred_only = q1("starred_only") in ("1", "true", "yes")
                downloaded_only = q1("downloaded_only") in ("1", "true", "yes")
                limit = _safe_int(q1("limit", "20"), 20, 1, 100)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                feed = self.service.get_blog_feed(
                    site_id=site_id,
                    member_id=member_id,
                    starred_only=starred_only,
                    downloaded_only=downloaded_only,
                    limit=limit,
                    offset=offset,
                )
                self._send_json({
                    "posts": feed["posts"],
                    "has_more": feed["has_more"],
                    "frontier": feed["frontier"],
                    "stats": self.service.storage.stats(),
                })
                return

            # Single post detail
            if path.startswith("/api/posts/") and path.count("/") == 4:
                parts = [unquote(x) for x in path.split("/")]
                site_id, post_id = parts[3], parts[4]
                if site_id not in self.service.providers or not _POST_ID_RE.match(post_id):
                    self._send_json({"error": "无效的站点或文章 ID"}, status=400)
                    return
                post = self.service.storage.get_post(site_id, post_id)
                if not post or not post.get("detail_fetched"):
                    self.service.fetch_and_store_post(site_id, post_id, url=(post or {}).get("url", ""))
                    post = self.service.storage.get_post(site_id, post_id)
                if not post:
                    self._send_json({"error": "Post not found"}, status=404)
                    return
                self._send_json({"post": post})
                return

            # iOS Shortcuts & quick one-shot URL grab: /api/quick-grab?q=瞳月&count=1&format=json|zip
            if path == "/api/quick-grab":
                q = q1("q")
                site_id = q1("site_id") or None
                count = _safe_int(q1("count", "1"), 1, 1, 20)
                fmt = q1("format", "json").lower()
                res = self.service.grab_member_latest(query=q, site_id=site_id, count=count)
                if fmt == "zip" and res.get("ok") and res.get("results"):
                    first_post = res["results"][0]["post"]
                    zip_res = self.service.get_post_zip(first_post["site_id"], first_post["post_id"])
                    if zip_res:
                        data, fname = zip_res
                        self._send_bytes(data, "application/zip", download_filename=fname)
                        return
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            # Gallery of downloaded images (source=blog|ig|all)
            if path == "/api/gallery":
                site_id = q1("site_id") or None
                member_id = q1("member_id") or None
                source = (q1("source") or "blog").lower()
                limit = _safe_int(q1("limit", "120"), 120, 1, 300)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                if source == "all":
                    images = self.service.storage.list_combined_downloaded_images(
                        site_id=site_id,
                        member_id=member_id,
                        limit=limit,
                        offset=offset,
                    )
                elif source == "ig":
                    images = self.service.storage.list_downloaded_ig_images(
                        site_id=site_id,
                        member_id=member_id,
                        limit=limit,
                        offset=offset,
                    )
                else:
                    images = self.service.storage.list_downloaded_images(
                        site_id=site_id,
                        member_id=member_id,
                        limit=limit,
                        offset=offset,
                    )
                self._send_json({"images": images})
                return

            # Serve local downloaded image: /api/image/<site_id>/<post_id>/<idx>
            if path.startswith("/api/image/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, post_id, idx_s = parts[3], parts[4], parts[5]
                post = self.service.storage.get_post(site_id, post_id)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                target_img = next((i for i in post.get("images", []) if str(i["idx"]) == idx_s), None)
                if not target_img or not target_img.get("local_path"):
                    self._send_json({"error": "Image not downloaded"}, status=404)
                    return
                p = Path(target_img["local_path"])
                if not p.exists():
                    self._send_json({"error": "Image file missing on disk"}, status=404)
                    return
                dl = q1("download") in ("1", "true")
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                self._serve_local_image(p, download=dl, thumb=is_thumb, thumb_width=tw)
                return

            # Safe proxy for official member portraits / blog cover previews (backed by 10 GB DiskCache + downloads/)
            if path == "/api/proxy-image":
                target_url = q1("url")
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                u = urlparse(target_url)
                if u.scheme not in ("http", "https") or u.hostname not in ALLOWED_PROXY_HOSTS:
                    self._send_json({"error": "Host not allowed"}, status=403)
                    return

                # 1. Serve directly from permanent downloads/ if this official image was already saved
                local_img = self.service.storage.find_local_image_by_url(target_url)
                if local_img is not None:
                    self._serve_local_image(
                        local_img,
                        download=False,
                        thumb=is_thumb,
                        thumb_width=tw,
                        extra_headers={"X-Cache": "LOCAL-DOWNLOAD"},
                    )
                    return

                # 2. Otherwise fetch through 10 GB DiskCache + single-flight coalescing
                if hasattr(self.service.http, "get_bytes_with_meta"):
                    data, ctype, from_cache = self.service.http.get_bytes_with_meta(
                        target_url,
                        referer=f"{u.scheme}://{u.hostname}/",
                        timeout=15,
                        allow_redirects=False,
                        max_bytes=MAX_PROXY_IMAGE_BYTES,
                        cache_category="image",
                    )
                else:
                    data, ctype = self.service.http.get_bytes(
                        target_url,
                        referer=f"{u.scheme}://{u.hostname}/",
                        timeout=15,
                        allow_redirects=False,
                        max_bytes=MAX_PROXY_IMAGE_BYTES,
                    )
                    from_cache = False
                ct_clean = (ctype or "").split(";")[0].strip().lower()
                if ct_clean and not ct_clean.startswith("image/"):
                    self._send_json({"error": "Upstream did not return an image"}, status=502)
                    return
                self._serve_image_bytes(
                    data,
                    ct_clean or "image/jpeg",
                    cache_id=f"proxy:{target_url}",
                    thumb=is_thumb,
                    thumb_width=tw,
                    extra_headers={"X-Cache": "HIT" if from_cache else "MISS"},
                )
                return

            # Download ZIP for a post: /api/zip/<site_id>/<post_id>
            if path.startswith("/api/zip/") and path.count("/") == 4:
                parts = [unquote(x) for x in path.split("/")]
                site_id, post_id = parts[3], parts[4]
                if site_id not in self.service.providers or not _POST_ID_RE.match(post_id):
                    self._send_json({"error": "无效的站点或文章 ID"}, status=400)
                    return
                zip_res = self.service.get_post_zip(site_id, post_id)
                if not zip_res:
                    self._send_json({"error": "该博客暂无可打包的图片"}, status=404)
                    return
                data, fname = zip_res
                self._send_bytes(data, "application/zip", download_filename=fname)
                return

            if path == "/api/monitor/status":
                self._send_json(self.service.monitor.status())
                return

            if path == "/api/notifications":
                limit = _safe_int(q1("limit", "50"), 50, 1, 200)
                self._send_json({"notifications": self.service.storage.list_notifications(limit=limit)})
                return

            if path == "/api/config":
                self._send_json(self.service.config.get_all())
                return

            # ---- TikTok GET Endpoints ----
            if path == "/api/tiktok/auth/status":
                self._send_json(self.service.tiktok_auth_status())
                return

            if path == "/api/tiktok/auto-download-members":
                self._send_json({"members": self.service.list_tiktok_auto_dl_members()})
                return

            if path == "/api/tiktok/videos":
                site_id = q1("site_id") or None
                member_key = q1("member_key") or None
                q = q1("q")
                downloaded_only = q1("downloaded_only") in ("1", "true", "yes")
                limit = _safe_int(q1("limit", "60"), 60, 1, 200)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                videos_probe = self.service.list_tiktok_videos(
                    site_id=site_id,
                    member_key=member_key,
                    query=q,
                    downloaded_only=downloaded_only,
                    limit=limit + 1,
                    offset=offset,
                )
                has_local_more = len(videos_probe) > limit
                videos = videos_probe[:limit]
                can_remote = not downloaded_only and not member_key and not q
                target_sites = [site_id] if (site_id and site_id in self.service.providers) else list(self.service.providers.keys())
                has_remote_more = can_remote and any(
                    int(self.service.storage.get_state(f"tiktok_synced_pages:{sid}", "2") or "2") < 8
                    for sid in target_sites
                )
                self._send_json({
                    "videos": videos,
                    "has_more": has_local_more or has_remote_more,
                    "stats": self.service.storage.stats(),
                })
                return

            if path.startswith("/api/tiktok/cover/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, video_id = parts[4], parts[5]
                row = self.service.storage.get_tiktok_video(site_id, video_id)
                if not row:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                lp = row.get("cover_local_path", "")
                p = Path(lp) if lp else None
                if not p or not p.exists():
                    if row.get("cover_url"):
                        cached = self.service.tiktok.download_cover(site_id, video_id, row["cover_url"])
                        if cached:
                            vid_obj = self.service._dict_to_tiktok_video(row)
                            vid_obj.cover_local_path = cached
                            self.service.storage.upsert_tiktok_video(vid_obj)
                            p = Path(cached)
                p = Path(row["cover_local_path"] or "") if row.get("cover_local_path") else None
                if not p or not p.exists():
                    self._send_json({"error": "Cover unavailable"}, status=404)
                    return
                self._serve_local_image(p, download=False)
                return

            if path.startswith("/api/tiktok/video/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, video_id = parts[4], parts[5]
                row = self.service.storage.get_tiktok_video(site_id, video_id)
                if not row or not row.get("hd_local_path"):
                    self._send_json({"error": "Video not downloaded"}, status=404)
                    return
                p = Path(row["hd_local_path"])
                if not p.exists():
                    self._send_json({"error": "Video file missing on disk"}, status=404)
                    return
                dl = q1("download") in ("1", "true")
                self._serve_video_file(p, download=dl)
                return

            # ---- YouTube GET Endpoints (Browse-Only) ----
            if path == "/api/youtube/videos":
                site_id = q1("site_id") or None
                channel_key = q1("channel_key") or None
                member_key = q1("member_key") or None
                q = q1("q")
                limit = _safe_int(q1("limit", "80"), 80, 1, 200)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                # Fetch one extra row so the client can tell whether older videos remain.
                videos = self.service.list_youtube_videos(
                    site_id=site_id,
                    channel_key=channel_key,
                    member_key=member_key,
                    query=q,
                    limit=limit + 1,
                    offset=offset,
                )
                has_more = len(videos) > limit
                self._send_json({
                    "videos": videos[:limit],
                    "has_more": has_more,
                    "channels": self.service.youtube_channels_info(),
                    "stats": self.service.storage.stats(),
                })
                return

            if path.startswith("/api/youtube/cover/") and path.count("/") == 4:
                vid = unquote(path.split("/")[4])
                if not re.match(r"^[A-Za-z0-9_-]{11}$", vid):
                    self._send_json({"error": "Invalid video_id"}, status=400)
                    return
                try:
                    data, ctype, from_cache = self.service.youtube.fetch_thumbnail(vid)
                    self._send_bytes(
                        data,
                        ctype,
                        cache_control="public, max-age=86400",
                        extra_headers={"X-Cache": "HIT" if from_cache else "MISS"},
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=502)
                return

            # ---- Hinatazaka Message GET Endpoints ----
            if path == "/api/stats/dashboard":
                self._send_json(self.service.get_analytics_dashboard())
                return

            if path == "/api/risk-stats":
                self._send_json(self.service.storage.get_risk_stats())
                return

            if path == "/api/live-events":
                res = self.service.list_live_events(
                    site_id=q1("site_id") or None,
                    category=q1("category") or None,
                    include_past=q1("include_past") in ("1", "true", "yes"),
                    month=q1("month"),
                )
                self._send_json(res)
                return

            if path == "/api/hinata-msg/status":
                self._send_json(self.service.hinata_msg_status())
                return

            if path == "/api/hinata-msg/avatar":
                av_path = self.service.get_hinata_avatar_path()
                if av_path and av_path.is_file():
                    self._serve_local_image(av_path)
                    return
                self._send_json({"error": "头像尚未抓取"}, status=404)
                return

            if path == "/api/hinata-msg/messages":
                group_id = _safe_int(q1("group_id", "84"), 84, 1, 999999)
                msg_type = q1("msg_type")
                query = q1("q")
                limit = _safe_int(q1("limit", "60"), 60, 1, 200)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                msgs = self.service.list_hinata_messages(
                    group_id=group_id,
                    msg_type=msg_type,
                    query=query,
                    limit=limit,
                    offset=offset,
                )
                self._send_json({"messages": msgs, "status": self.service.hinata_msg_status()})
                return

            if path.startswith("/api/hinata-msg/media/"):
                raw_id = path.removeprefix("/api/hinata-msg/media/").strip("/")
                if raw_id.isdigit():
                    msg = self.service.get_hinata_message(int(raw_id))
                    is_thumb = q1("thumb") in ("1", "true", "yes")
                    as_dl = q1("download") in ("1", "true", "yes")
                    local_path = (msg or {}).get("local_thumb_path" if is_thumb else "local_file_path") or ""
                    if local_path and Path(local_path).is_file():
                        fp = Path(local_path)
                        if fp.suffix.lower() in (".mp4", ".mov", ".m4v", ".webm"):
                            self._serve_video_file(fp, download=as_dl)
                        else:
                            tw = _safe_int(q1("w", "480"), 480, 160, 960)
                            self._serve_local_image(fp, download=as_dl, thumb=is_thumb, thumb_width=tw)
                        return
                self._send_json({"error": "媒体文件不存在"}, status=404)
                return

            # ---- Instagram GET Endpoints (Blog-Parity) ----
            # ---- Hinatazaka Message POST Endpoints ----
            if path == "/api/hinata-msg/login":
                res = self.service.hinata_msg_login(timeout_seconds=_safe_int(body.get("timeout", 300), 300, 30, 600))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/hinata-msg/sync":
                res = self.service.sync_hinata_messages(
                    group_id=_safe_int(body.get("group_id", 84), 84, 1, 999999),
                    count=_safe_int(body.get("count", 200), 200, 1, 200),
                    incremental=bool(body.get("incremental", True)),
                    backfill=bool(body.get("backfill", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else (401 if res.get("auth_expired") else 502))
                return

            if path == "/api/hinata-msg/translate":
                msg_id = _safe_int(body.get("msg_id", 0), 0, 1, 999999999)
                res = self.service.translate_hinata_message(
                    msg_id=msg_id,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/auth/status":
                self._send_json(self.service.ig_auth_status())
                return

            if path == "/api/ig/auth/login":
                res = self.service.ig_auth_login(timeout_seconds=_safe_int(body.get("timeout", 300), 300, 30, 600))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/auth/logout":
                self._send_json(self.service.ig_auth_logout())
                return

            if path == "/api/ig/following/refresh":
                res = self.service.refresh_ig_following_feed(
                    scroll_rounds=_safe_int(body.get("scroll_rounds", 3), 3, 1, 6)
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/custom-accounts":
                self._send_json({"accounts": self.service.list_custom_ig_accounts()})
                return

            if path == "/api/ig/accounts":
                site_id = q1("site_id") or None
                starred_only = q1("starred_only") in ("1", "true", "yes")
                accounts = self.service.list_instagram_accounts(site_id=site_id, starred_only=starred_only)
                self._send_json({
                    "accounts": accounts,
                    "group_accounts": self.service.instagram_group_accounts_info(),
                    "total": len(accounts),
                })
                return

            if path == "/api/ig/posts":
                site_id = q1("site_id") or None
                member_id = q1("member_id") or None
                handle = q1("handle") or None
                starred_only = q1("starred_only") in ("1", "true", "yes")
                downloaded_only = q1("downloaded_only") in ("1", "true", "yes")
                content_kind = (q1("content_kind") or "all").strip().lower()
                if content_kind not in ("all", "posts", "stories"):
                    content_kind = "all"
                q = q1("q")
                limit = _safe_int(q1("limit", "36"), 36, 1, 100)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                posts_probe = self.service.list_ig_posts(
                    site_id=site_id,
                    member_id=member_id,
                    handle=handle,
                    starred_only=starred_only,
                    downloaded_only=downloaded_only,
                    content_kind=content_kind,
                    query=q,
                    limit=limit + 1,
                    offset=offset,
                )
                has_local_more = len(posts_probe) > limit
                posts = posts_probe[:limit]
                has_remote_more = False
                if not has_local_more and not handle and not downloaded_only and not q and not member_id:
                    ig_mems = [m for m in self.service.list_members(site_id=site_id, starred_only=starred_only) if m.instagram_handle]
                    probe_kind = "stories" if content_kind == "stories" else "all"
                    has_remote_more = any(
                        not self.service.storage.list_ig_posts(site_id=m.site_id, handle=m.instagram_handle, content_kind=probe_kind, limit=1)
                        for m in ig_mems
                    )
                self._send_json({
                    "posts": posts,
                    "has_more": has_local_more or has_remote_more,
                    "stats": self.service.storage.stats(),
                })
                return

            if path == "/api/ig/stories":
                site_id = q1("site_id") or None
                member_id = q1("member_id") or None
                handle = q1("handle") or None
                starred_only = q1("starred_only") in ("1", "true", "yes")
                downloaded_only = q1("downloaded_only") in ("1", "true", "yes")
                limit = _safe_int(q1("limit", "48"), 48, 1, 120)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                stories = self.service.list_ig_posts(
                    site_id=site_id,
                    member_id=member_id,
                    handle=handle,
                    starred_only=starred_only,
                    downloaded_only=downloaded_only,
                    content_kind="stories",
                    limit=limit,
                    offset=offset,
                )
                self._send_json({
                    "stories": stories,
                    "stats": self.service.storage.stats(),
                })
                return

            if path.startswith("/api/ig/posts/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, shortcode = parts[4], parts[5]
                if not _POST_ID_RE.match(shortcode):
                    self._send_json({"error": "无效的 Instagram shortcode"}, status=400)
                    return
                post = self.service.storage.get_ig_post(site_id, shortcode)
                if not post:
                    self._send_json({"error": "Instagram post not found"}, status=404)
                    return
                self._send_json({"post": post})
                return

            if path == "/api/ig/gallery":
                site_id = q1("site_id") or None
                member_id = q1("member_id") or None
                limit = _safe_int(q1("limit", "120"), 120, 1, 300)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                images = self.service.storage.list_downloaded_ig_images(
                    site_id=site_id,
                    member_id=member_id,
                    limit=limit,
                    offset=offset,
                )
                self._send_json({"images": images})
                return

            if path.startswith("/api/ig/image/") and path.count("/") == 6:
                parts = [unquote(x) for x in path.split("/")]
                site_id, shortcode, idx_s = parts[4], parts[5], parts[6]
                post = self.service.storage.get_ig_post(site_id, shortcode)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                target_img = next((i for i in post.get("images", []) if str(i["idx"]) == idx_s), None)
                if not target_img or not target_img.get("local_path"):
                    self._send_json({"error": "Image not downloaded"}, status=404)
                    return
                p = Path(target_img["local_path"])
                if not p.exists():
                    self._send_json({"error": "Image file missing on disk"}, status=404)
                    return
                dl = q1("download") in ("1", "true")
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                self._serve_local_image(p, download=dl, thumb=is_thumb, thumb_width=tw)
                return

            if path.startswith("/api/ig/preview/") and path.count("/") == 6:
                parts = [unquote(x) for x in path.split("/")]
                site_id, shortcode, idx_s = parts[4], parts[5], parts[6]
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                post = self.service.storage.get_ig_post(site_id, shortcode)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                idx_num = _safe_int(idx_s, 1, 1, 50)
                # 1. Serve from permanent local downloads/ if already saved
                target_img = next((i for i in post.get("images", []) if int(i["idx"]) == idx_num), None)
                if target_img and target_img.get("local_path"):
                    p = Path(target_img["local_path"])
                    if p.exists():
                        self._serve_local_image(
                            p,
                            download=False,
                            thumb=is_thumb,
                            thumb_width=tw,
                            extra_headers={"X-Cache": "LOCAL-DOWNLOAD"},
                        )
                        return
                # 2. Otherwise fetch via DiskCache-backed IG image proxy (strictly using DB-stored URL)
                img_url = ""
                b64_url = ""
                if target_img:
                    img_url = target_img.get("url") or ""
                    b64_url = target_img.get("b64_url") or ""
                if not img_url and not b64_url:
                    urls_list = post.get("image_urls") or []
                    b64s_list = post.get("image_b64s") or []
                    if 0 <= idx_num - 1 < len(urls_list):
                        img_url = urls_list[idx_num - 1]
                    if 0 <= idx_num - 1 < len(b64s_list):
                        b64_url = b64s_list[idx_num - 1]
                if not img_url and not b64_url:
                    img_url = post.get("cover_url") or ""
                    b64_url = post.get("cover_b64") or ""
                if not img_url and not b64_url:
                    self._send_json({"error": "No preview image"}, status=404)
                    return
                try:
                    data, ctype, from_cache = self.service.instagram.fetch_image_bytes(
                        img_url=img_url,
                        b64_url=b64_url,
                    )
                    self._serve_image_bytes(
                        data,
                        ctype,
                        cache_id=f"ig:{site_id}:{shortcode}:{idx_num}",
                        thumb=is_thumb,
                        thumb_width=tw,
                        extra_headers={"X-Cache": "HIT" if from_cache else "MISS"},
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=502)
                return

            if path.startswith("/api/ig/video/") and path.count("/") in (5, 6):
                parts = [unquote(x) for x in path.split("/")]
                site_id, shortcode = parts[4], parts[5]
                idx_s = parts[6] if len(parts) > 6 else ""
                post = self.service.storage.get_ig_post(site_id, shortcode)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                v_path = ""
                if idx_s:
                    target_item = next((i for i in post.get("images", []) if str(i["idx"]) == idx_s), None)
                    if target_item:
                        v_path = target_item.get("video_local_path") or ""
                if not v_path:
                    v_path = post.get("video_local_path") or ""
                if not v_path:
                    first_v = next((i for i in post.get("images", []) if i.get("video_local_path")), None)
                    if first_v:
                        v_path = first_v.get("video_local_path") or ""
                if not v_path:
                    self._send_json({"error": "Video not downloaded"}, status=404)
                    return
                p = Path(v_path)
                if not p.exists():
                    self._send_json({"error": "Video file missing on disk"}, status=404)
                    return
                dl = q1("download") in ("1", "true")
                self._serve_video_file(p, download=dl)
                return

            if path.startswith("/api/ig/zip/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, shortcode = parts[4], parts[5]
                if not _POST_ID_RE.match(shortcode):
                    self._send_json({"error": "无效的 Instagram shortcode"}, status=400)
                    return
                zip_res = self.service.get_ig_post_zip(site_id, shortcode)
                if not zip_res:
                    self._send_json({"error": "该动态暂无可打包的图片"}, status=404)
                    return
                data, fname = zip_res
                self._send_bytes(data, "application/zip", download_filename=fname)
                return

            if path == "/api/ig/quick-grab":
                q = q1("q")
                site_id = q1("site_id") or None
                handle = q1("handle")
                count = _safe_int(q1("count", "1"), 1, 1, 12)
                fmt = q1("format", "json").lower()
                res = self.service.grab_member_ig_latest(query=q, site_id=site_id, handle=handle, count=count)
                if fmt == "zip" and res.get("ok") and res.get("results"):
                    first_post = res["results"][0]["post"]
                    zip_res = self.service.get_ig_post_zip(first_post["site_id"], first_post["shortcode"])
                    if zip_res:
                        data, fname = zip_res
                        self._send_bytes(data, "application/zip", download_filename=fname)
                        return
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            # ---- X (Third-Party) GET Endpoints ----
            if path == "/api/x/sources":
                site_id = q1("site_id") or None
                self._send_json(self.service.get_x_sources(site_id=site_id))
                return

            if path == "/api/x/posts":
                site_id = q1("site_id") or None
                source_type = q1("source_type") or None
                source_key = q1("source_key") or None
                member_key = q1("member_key") or None
                has_media = q1("has_media") in ("1", "true", "yes")
                downloaded_only = q1("downloaded_only") in ("1", "true", "yes")
                q = q1("q")
                limit = _safe_int(q1("limit", "20"), 20, 1, 100)
                offset = _safe_int(q1("offset", "0"), 0, 0, 100000)
                posts_probe = self.service.list_x_posts(
                    site_id=site_id,
                    source_type=source_type,
                    source_key=source_key,
                    member_key=member_key,
                    has_media=has_media,
                    downloaded_only=downloaded_only,
                    query=q,
                    limit=limit + 1,
                    offset=offset,
                )
                has_local_more = len(posts_probe) > limit
                posts = posts_probe[:limit]
                can_remote = not downloaded_only and not q
                target_sites = [site_id] if (site_id and site_id in self.service.providers) else list(self.service.providers.keys())
                has_remote_more = can_remote and any(
                    int(self.service.storage.get_state(f"x_synced_page:{sid}", "1") or "1") < 6
                    for sid in target_sites
                )
                self._send_json({
                    "posts": posts,
                    "has_more": has_local_more or has_remote_more,
                    "stats": self.service.storage.stats(),
                })
                return

            if path.startswith("/api/x/posts/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, tweet_id = parts[4], parts[5]
                if not _TWEET_ID_RE.match(tweet_id):
                    self._send_json({"error": "无效的 X 推文 ID"}, status=400)
                    return
                post = self.service.storage.get_x_post(site_id, tweet_id)
                if not post:
                    self._send_json({"error": "X post not found"}, status=404)
                    return
                self._send_json({"post": post})
                return

            if path.startswith("/api/x/image/") and path.count("/") == 6:
                parts = [unquote(x) for x in path.split("/")]
                site_id, tweet_id, idx_s = parts[4], parts[5], parts[6]
                post = self.service.storage.get_x_post(site_id, tweet_id)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                target_img = next((i for i in post.get("images", []) if str(i["idx"]) == idx_s), None)
                if not target_img or not target_img.get("local_path"):
                    self._send_json({"error": "Image not downloaded"}, status=404)
                    return
                p = Path(target_img["local_path"])
                if not p.exists():
                    self._send_json({"error": "Image file missing on disk"}, status=404)
                    return
                dl = q1("download") in ("1", "true")
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                self._serve_local_image(p, download=dl, thumb=is_thumb, thumb_width=tw)
                return

            if path.startswith("/api/x/preview/") and path.count("/") == 6:
                parts = [unquote(x) for x in path.split("/")]
                site_id, tweet_id, idx_s = parts[4], parts[5], parts[6]
                is_thumb = q1("thumb") in ("1", "true", "yes")
                tw = _safe_int(q1("w", "480"), 480, 160, 960)
                post = self.service.storage.get_x_post(site_id, tweet_id)
                if not post:
                    self._send_json({"error": "Not found"}, status=404)
                    return
                idx_num = _safe_int(idx_s, 1, 1, 20)
                target_img = next((i for i in post.get("images", []) if int(i["idx"]) == idx_num), None)
                if target_img and target_img.get("local_path"):
                    p = Path(target_img["local_path"])
                    if p.exists():
                        self._serve_local_image(
                            p,
                            download=False,
                            thumb=is_thumb,
                            thumb_width=tw,
                            extra_headers={"X-Cache": "LOCAL-DOWNLOAD"},
                        )
                        return
                img_url = (target_img or {}).get("url") or ""
                if not img_url:
                    urls_list = post.get("image_urls") or []
                    if 0 <= idx_num - 1 < len(urls_list):
                        img_url = urls_list[idx_num - 1]
                if not img_url:
                    self._send_json({"error": "No preview image"}, status=404)
                    return
                try:
                    data, ctype, from_cache = self.service.x_client.fetch_image_bytes(img_url)
                    self._serve_image_bytes(
                        data,
                        ctype,
                        cache_id=f"x:{site_id}:{tweet_id}:{idx_num}",
                        thumb=is_thumb,
                        thumb_width=tw,
                        extra_headers={"X-Cache": "HIT" if from_cache else "MISS"},
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=502)
                return

            if path == "/api/x/avatar":
                target_url = q1("url")
                if not target_url:
                    self._send_json({"error": "Missing url"}, status=400)
                    return
                try:
                    data, ctype, from_cache = self.service.x_client.fetch_image_bytes(target_url)
                    self._send_bytes(
                        data,
                        ctype,
                        cache_control="public, max-age=86400",
                        extra_headers={"X-Cache": "HIT" if from_cache else "MISS"},
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=403)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=502)
                return

            if path.startswith("/api/x/zip/") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, tweet_id = parts[4], parts[5]
                if not _TWEET_ID_RE.match(tweet_id):
                    self._send_json({"error": "无效的 X 推文 ID"}, status=400)
                    return
                zip_res = self.service.get_x_post_zip(site_id, tweet_id)
                if not zip_res:
                    self._send_json({"error": "该 X 动态暂无可打包的图片"}, status=404)
                    return
                data, fname = zip_res
                self._send_bytes(data, "application/zip", download_filename=fname)
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)
        except _CLIENT_DISCONNECT_ERRORS:
            return
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
        except Exception as exc:
            logger.exception("GET %s failed", path)
            try:
                self._send_json({"error": str(exc)}, status=500)
            except _CLIENT_DISCONNECT_ERRORS:
                pass

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except _PayloadTooLarge as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=413)
            return

        try:
            if path == "/api/risk-stats/reset":
                self._send_json({"ok": True, "risk_control": self.service.storage.reset_risk_stats()})
                return

            if path == "/api/live-events/sync":
                res = self.service.sync_live_events(site_id=body.get("site_id") or None)
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/members/sync":
                mems = self.service.sync_members(
                    site_id=body.get("site_id") or None,
                    fetch_avatars=bool(body.get("fetch_avatars", True)),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json({"ok": True, "synced_count": len(mems)})
                return

            if path == "/api/members/star":
                member_key = str(body.get("member_key", ""))
                starred = bool(body.get("starred", False))
                updated = self.service.toggle_star(member_key, starred)
                self._send_json({"ok": True, "starred_members": updated})
                return

            if path == "/api/members/aliases":
                member_key = str(body.get("member_key", ""))
                aliases = body.get("aliases", [])
                if isinstance(aliases, str):
                    aliases = [x.strip() for x in aliases.replace("，", ",").split(",") if x.strip()]
                saved = self.service.set_member_aliases(member_key, list(aliases))
                self._send_json({"ok": True, "aliases": saved})
                return

            if path == "/api/members/ig-handle":
                member_key = str(body.get("member_key", ""))
                handle = str(body.get("handle", ""))
                saved = self.service.set_member_ig_handle(member_key, handle)
                self._send_json({"ok": True, "instagram_handle": saved})
                return

            if path.startswith("/api/members/") and path.endswith("/sync-blog") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, member_id = parts[3], parts[4]
                if site_id not in self.service.providers or not _POST_ID_RE.match(member_id):
                    self._send_json({"ok": False, "error": "无效的站点或成员 ID"}, status=400)
                    return
                res = self.service.sync_member_blog_list(
                    site_id,
                    member_id,
                    pages=_safe_int(body.get("pages", 2), 2, 1, 5),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res)
                return

            if path.startswith("/api/members/") and path.endswith("/auto-sync") and path.count("/") == 5:
                parts = [unquote(x) for x in path.split("/")]
                site_id, member_id = parts[3], parts[4]
                if not _POST_ID_RE.match(member_id):
                    self._send_json({"ok": False, "error": "无效的成员 ID"}, status=400)
                    return
                res = self.service.auto_sync_member_hub(
                    site_id,
                    member_id,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res)
                return

            if path == "/api/posts/refresh":
                res = self.service.refresh_latest(
                    site_id=body.get("site_id") or None,
                    page=_safe_int(body.get("page", 0), 0, 0, 20),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json({"ok": True, **res})
                return

            if path == "/api/posts/load-more":
                res = self.service.load_more_posts(
                    site_id=body.get("site_id") or None,
                    offset=_safe_int(body.get("offset", 0), 0, 0, 100000),
                    count=_safe_int(body.get("count", 10), 10, 1, 30),
                    starred_only=bool(body.get("starred_only", False)),
                    downloaded_only=bool(body.get("downloaded_only", False)),
                )
                self._send_json(res)
                return

            if path == "/api/posts/grab":
                site_id = str(body.get("site_id", ""))
                post_id = str(body.get("post_id", ""))
                url = str(body.get("url", ""))
                if site_id not in self.service.providers or not _POST_ID_RE.match(post_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / post_id"}, status=400)
                    return
                dl = self.service.grab_post(
                    site_id,
                    post_id,
                    url=url,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json({"ok": True, **dl.to_dict()})
                return

            if path == "/api/posts/copy-images":
                site_id = str(body.get("site_id", ""))
                post_id = str(body.get("post_id", ""))
                url = str(body.get("url", ""))
                if site_id not in self.service.providers or not _POST_ID_RE.match(post_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / post_id"}, status=400)
                    return
                res = self.service.copy_post_images_to_clipboard(site_id, post_id, url=url)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/posts/translate":
                site_id = str(body.get("site_id", ""))
                post_id = str(body.get("post_id", ""))
                if site_id not in self.service.providers or not _POST_ID_RE.match(post_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / post_id"}, status=400)
                    return
                res = self.service.translate_post(
                    site_id,
                    post_id,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/api/grab-member":
                res = self.service.grab_member_latest(
                    query=str(body.get("query", "")),
                    site_id=body.get("site_id") or None,
                    member_id=body.get("member_id") or None,
                    count=_safe_int(body.get("count", 1), 1, 1, 20),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/open-folder":
                folder = str(body.get("path", ""))
                ok, msg = self.service.open_local_folder(folder)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if path == "/api/monitor/start":
                self.service.update_config({"monitor": {"enabled": True}})
                self.service.monitor.start()
                self._send_json({"ok": True, "monitor": self.service.monitor.status()})
                return

            if path == "/api/monitor/stop":
                self.service.update_config({"monitor": {"enabled": False}})
                self.service.monitor.stop()
                self._send_json({"ok": True, "monitor": self.service.monitor.status()})
                return

            if path == "/api/monitor/check-now":
                res = self.service.monitor.trigger_now()
                self._send_json({"ok": True, **res, "monitor": self.service.monitor.status()})
                return

            if path == "/api/notifications/test":
                urls = build_access_urls(self.server.host_display, self.server.port_display)
                res = self.service.notifier.send_test_notification(web_base_url=urls["primary_lan_url"])
                self._send_json(res)
                return

            if path == "/api/proxy/test":
                self._send_json(self.service.test_proxy())
                return

            if path == "/api/config":
                updated = self.service.update_config(body)
                self._send_json({
                    "ok": True,
                    "config": updated,
                    "monitor": self.service.monitor.status(),
                    "cache": self.service.get_cache_stats(),
                })
                return

            if path == "/api/cache/clear":
                cat = body.get("category") or None
                if cat not in (None, "image", "html", "api"):
                    cat = None
                expired_only = bool(body.get("expired_only", False))
                res = self.service.clear_cache(category=cat, expired_only=expired_only)
                self._send_json({"ok": True, **res})
                return

            # ---- TikTok POST Endpoints ----
            if path == "/api/tiktok/auth/login":
                res = self.service.tiktok_auth_login(timeout_seconds=_safe_int(body.get("timeout", 300), 300, 30, 600))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/tiktok/auth/logout":
                self._send_json(self.service.tiktok_auth_logout())
                return

            if path == "/api/tiktok/auto-download-members":
                res = self.service.add_tiktok_auto_dl_member(str(body.get("query", "")))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/tiktok/auto-download-members/remove":
                res = self.service.remove_tiktok_auto_dl_member(str(body.get("member_key", "")))
                self._send_json(res)
                return

            if path == "/api/tiktok/sync":
                res = self.service.sync_tiktok(
                    site_id=body.get("site_id") or None,
                    pages=_safe_int(body.get("pages", 2), 2, 1, 8),
                    download_covers=bool(body.get("download_covers", True)),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/tiktok/download":
                site_id = str(body.get("site_id", ""))
                video_id = str(body.get("video_id", ""))
                is_async = bool(body.get("async", False))
                if not site_id or not _POST_ID_RE.match(video_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / video_id"}, status=400)
                    return
                if is_async:
                    def _bg_dl() -> None:
                        try:
                            self.service.download_tiktok_video(site_id, video_id)
                        except Exception as exc:
                            self.service.event_bus.publish(
                                "tiktok_error",
                                {"site_id": site_id, "video_id": video_id, "error": str(exc)},
                            )

                    threading.Thread(target=_bg_dl, name=f"tk-dl-{video_id}", daemon=True).start()
                    self._send_json({"ok": True, "queued": True, "site_id": site_id, "video_id": video_id})
                    return
                res = self.service.download_tiktok_video(site_id, video_id)
                self._send_json(res)
                return

            if path == "/api/tiktok/download-member":
                res = self.service.download_tiktok_member(
                    query=str(body.get("query", "")),
                    site_id=body.get("site_id") or None,
                    member_id=body.get("member_id") or None,
                    count=_safe_int(body.get("count", 1), 1, 1, 10),
                    sync_pages=_safe_int(body.get("sync_pages", 3), 3, 1, 8),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/tiktok/download-url":
                res = self.service.download_tiktok_url(str(body.get("url", "")))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/tiktok/check-now":
                urls = build_access_urls(self.server.host_display, self.server.port_display)
                res = self.service.check_tiktok_updates(force=True, web_base_url=urls["primary_lan_url"])
                self._send_json(res)
                return

            if path == "/api/tiktok/load-more":
                res = self.service.load_more_tiktok_videos(
                    site_id=body.get("site_id") or None,
                    member_key=body.get("member_key") or None,
                    query=str(body.get("q", "")),
                    downloaded_only=bool(body.get("downloaded_only", False)),
                    offset=_safe_int(body.get("offset", 0), 0, 0, 100000),
                    count=_safe_int(body.get("count", 10), 10, 1, 30),
                )
                self._send_json(res)
                return

            # ---- YouTube POST Endpoints ----
            if path == "/api/youtube/sync":
                res = self.service.sync_youtube(
                    site_id=body.get("site_id") or None,
                    channel_key=body.get("channel_key") or None,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/youtube/check-now":
                urls = build_access_urls(self.server.host_display, self.server.port_display)
                res = self.service.check_youtube_updates(force=True, web_base_url=urls["primary_lan_url"])
                self._send_json(res)
                return

            # ---- Instagram POST Endpoints ----
            # ---- Hinatazaka Message POST Endpoints ----
            if path == "/api/hinata-msg/login":
                res = self.service.hinata_msg_login(timeout_seconds=_safe_int(body.get("timeout", 300), 300, 30, 600))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/hinata-msg/sync":
                res = self.service.sync_hinata_messages(
                    group_id=_safe_int(body.get("group_id", 84), 84, 1, 999999),
                    count=_safe_int(body.get("count", 200), 200, 1, 200),
                    incremental=bool(body.get("incremental", True)),
                    backfill=bool(body.get("backfill", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else (401 if res.get("auth_expired") else 502))
                return

            if path == "/api/hinata-msg/translate":
                msg_id = _safe_int(body.get("msg_id", 0), 0, 1, 999999999)
                res = self.service.translate_hinata_message(
                    msg_id=msg_id,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/auth/status":
                self._send_json(self.service.ig_auth_status())
                return

            if path == "/api/ig/auth/login":
                res = self.service.ig_auth_login(timeout_seconds=_safe_int(body.get("timeout", 300), 300, 30, 600))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/auth/logout":
                self._send_json(self.service.ig_auth_logout())
                return

            if path == "/api/ig/following/refresh":
                res = self.service.refresh_ig_following_feed(
                    scroll_rounds=_safe_int(body.get("scroll_rounds", 3), 3, 1, 6)
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/custom-accounts":
                res = self.service.add_custom_ig_account(
                    target=str(body.get("target", "")),
                    label=str(body.get("label", "")),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/custom-accounts/remove":
                res = self.service.remove_custom_ig_account(handle=str(body.get("handle", "")))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/sync-handles":
                res = self.service.sync_instagram_handles(
                    site_id=body.get("site_id") or None,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res)
                return

            if path == "/api/ig/refresh":
                res = self.service.refresh_instagram_posts(
                    site_id=body.get("site_id") or None,
                    member_key=body.get("member_key") or None,
                    starred_only=bool(body.get("starred_only", False)),
                    limit_members=_safe_int(body.get("limit_members", 10), 10, 1, 100),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/ig/load-more":
                content_kind = str(body.get("content_kind") or "all").strip().lower()
                if content_kind not in ("all", "posts", "stories"):
                    content_kind = "all"
                res = self.service.load_more_ig_posts(
                    site_id=body.get("site_id") or None,
                    handle=body.get("handle") or None,
                    starred_only=bool(body.get("starred_only", False)),
                    downloaded_only=bool(body.get("downloaded_only", False)),
                    content_kind=content_kind,
                    offset=_safe_int(body.get("offset", 0), 0, 0, 100000),
                    count=_safe_int(body.get("count", 10), 10, 1, 30),
                )
                self._send_json(res)
                return

            if path == "/api/ig/stories/refresh":
                res = self.service.refresh_instagram_stories(
                    site_id=body.get("site_id") or None,
                    member_key=body.get("member_key") or None,
                    starred_only=bool(body.get("starred_only", False)),
                    limit_members=_safe_int(body.get("limit_members", 10), 10, 1, 100),
                    auto_download=bool(body.get("auto_download", True)),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/ig/stories/grab-member":
                res = self.service.grab_member_ig_stories(
                    query=str(body.get("query", "")),
                    site_id=body.get("site_id") or None,
                    member_id=body.get("member_id") or None,
                    handle=str(body.get("handle", "")),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/latest-link":
                res = self.service.latest_ig_link(
                    query=str(body.get("query", "")),
                    site_id=body.get("site_id") or None,
                    member_id=body.get("member_id") or None,
                    handle=str(body.get("handle", "")),
                    auto_grab=bool(body.get("auto_grab", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/grab":
                site_id = str(body.get("site_id", ""))
                shortcode = str(body.get("shortcode", ""))
                if not site_id or not _POST_ID_RE.match(shortcode):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / shortcode"}, status=400)
                    return
                dl = self.service.grab_ig_post(
                    site_id,
                    shortcode,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json({"ok": True, **dl.to_dict()})
                return

            if path == "/api/ig/posts/copy-images":
                site_id = str(body.get("site_id", ""))
                shortcode = str(body.get("shortcode", ""))
                if not site_id or not _POST_ID_RE.match(shortcode):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / shortcode"}, status=400)
                    return
                res = self.service.copy_ig_post_images_to_clipboard(site_id, shortcode)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/grab-member":
                res = self.service.grab_member_ig_latest(
                    query=str(body.get("query", "")),
                    site_id=body.get("site_id") or None,
                    member_id=body.get("member_id") or None,
                    handle=str(body.get("handle", "")),
                    count=_safe_int(body.get("count", 1), 1, 1, 12),
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/ig/translate":
                site_id = str(body.get("site_id", ""))
                shortcode = str(body.get("shortcode", ""))
                if not site_id or not _POST_ID_RE.match(shortcode):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / shortcode"}, status=400)
                    return
                res = self.service.translate_ig_post(
                    site_id,
                    shortcode,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/api/ig/check-now":
                urls = build_access_urls(self.server.host_display, self.server.port_display)
                res = self.service.check_instagram_updates(force=True, web_base_url=urls["primary_lan_url"])
                self._send_json(res)
                return

            # ---- Tab-Enter Background Refresh Governor ----
            if path == "/api/tabs/refresh":
                res = self.service.trigger_tab_refresh(
                    tab=str(body.get("tab", "")),
                    site_id=body.get("site_id") or None,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            # ---- X (Third-Party) POST Endpoints ----
            if path == "/api/x/sync":
                res = self.service.sync_x(
                    site_id=body.get("site_id") or None,
                    tag_filter=body.get("tag") or None,
                    account_filter=body.get("handle") or None,
                    page=_safe_int(body.get("page", 1), 1, 1, 10),
                    max_threads=_safe_int(body.get("max_threads", 3), 3, 1, 6),
                    force_refresh=bool(body.get("force_refresh", False)),
                    polite_limit=bool(body.get("polite_limit", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 502)
                return

            if path == "/api/x/load-more":
                res = self.service.load_more_x_posts(
                    site_id=body.get("site_id") or None,
                    source_type=body.get("source_type") or None,
                    source_key=body.get("source_key") or None,
                    member_key=body.get("member_key") or None,
                    has_media=bool(body.get("has_media", False)),
                    downloaded_only=bool(body.get("downloaded_only", False)),
                    query=str(body.get("q", "")),
                    offset=_safe_int(body.get("offset", 0), 0, 0, 100000),
                    count=_safe_int(body.get("count", 10), 10, 1, 30),
                )
                self._send_json(res)
                return

            if path == "/api/x/grab":
                site_id = str(body.get("site_id", ""))
                tweet_id = str(body.get("tweet_id", ""))
                if not site_id or not _TWEET_ID_RE.match(tweet_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / tweet_id"}, status=400)
                    return
                dl = self.service.grab_x_post(
                    site_id,
                    tweet_id,
                    force_refresh=bool(body.get("force_refresh", False)),
                )
                self._send_json({"ok": True, **dl.to_dict()})
                return

            if path == "/api/x/grab-url":
                res = self.service.grab_x_url(
                    url=str(body.get("url", "")),
                    site_id=body.get("site_id") or None,
                    download=bool(body.get("download", True)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/x/posts/copy-images":
                site_id = str(body.get("site_id", ""))
                tweet_id = str(body.get("tweet_id", ""))
                if not site_id or not _TWEET_ID_RE.match(tweet_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / tweet_id"}, status=400)
                    return
                res = self.service.copy_x_post_images_to_clipboard(site_id, tweet_id)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/x/translate":
                site_id = str(body.get("site_id", ""))
                tweet_id = str(body.get("tweet_id", ""))
                if not site_id or not _TWEET_ID_RE.match(tweet_id):
                    self._send_json({"ok": False, "error": "缺少或无效的 site_id / tweet_id"}, status=400)
                    return
                res = self.service.translate_x_post(
                    site_id,
                    tweet_id,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/api/x/sources/add":
                res = self.service.add_x_source(
                    site_id=str(body.get("site_id", "")),
                    source_type=str(body.get("source_type", "")),
                    value=str(body.get("value", "")),
                    label=str(body.get("label", "")),
                )
                self._send_json(res)
                return

            if path == "/api/x/sources/remove":
                res = self.service.remove_x_source(
                    site_id=str(body.get("site_id", "")),
                    source_type=str(body.get("source_type", "")),
                    value=str(body.get("value", "")),
                    is_preset=bool(body.get("is_preset", False)),
                )
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)
        except _CLIENT_DISCONNECT_ERRORS:
            return
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            logger.exception("POST %s failed", path)
            try:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            except _CLIENT_DISCONNECT_ERRORS:
                pass

    def _serve_video_file(self, path: Path, download: bool = False) -> None:
        """Stream local MP4 with full HTTP Range (206 Partial Content) support for iOS Safari & PC playback."""
        file_size = path.stat().st_size
        range_header = self.headers.get("Range")
        start = 0
        end = file_size - 1
        status = HTTPStatus.OK

        if range_header and range_header.startswith("bytes=") and not download:
            spec = range_header[6:].split(",")[0].strip()
            parts = spec.split("-", 1)
            try:
                if parts[0]:
                    start = int(parts[0])
                    end = int(parts[1]) if parts[1] else file_size - 1
                else:
                    suffix_len = int(parts[1])
                    start = max(0, file_size - suffix_len)
                    end = file_size - 1
            except ValueError:
                start, end = 0, file_size - 1
            if start >= file_size or start < 0 or end < start:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            end = min(end, file_size - 1)
            status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "public, max-age=86400")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        if download:
            ascii_fallback = "tiktok_hd.mp4"
            encoded = quote(path.name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}",
            )
        self.end_headers()

        with path.open("rb") as fp:
            fp.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fp.read(min(131072, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _handle_sse(self) -> None:
        self.close_connection = True
        try:
            self.connection.settimeout(None)
        except Exception:
            pass
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub = self.service.event_bus.subscribe()
        try:
            init_payload = json.dumps(self.service.monitor.status(), ensure_ascii=False)
            self.wfile.write(f"event: monitor_status\ndata: {init_payload}\n\n".encode("utf-8"))
            self.wfile.flush()

            while not self.server.shutting_down.is_set():
                try:
                    msg = sub.get(timeout=15.0)
                    if msg is None:
                        break
                    payload = json.dumps(msg["data"], ensure_ascii=False)
                    chunk = f"event: {msg['event']}\ndata: {payload}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
        except (*_CLIENT_DISCONNECT_ERRORS, OSError):
            pass
        finally:
            self.service.event_bus.unsubscribe(sub)


def start_server_in_background(service: BlogService, host: str = "0.0.0.0", port: int = 8765) -> tuple[BlogHTTPServer, threading.Thread]:
    httpd = BlogHTTPServer((host, port), service, host_display=host, port_display=port)
    t = threading.Thread(target=httpd.serve_forever, name="sakamichi-web", daemon=True)
    t.start()
    return httpd, t


def _is_port_in_use_error(exc: OSError) -> bool:
    win_err = getattr(exc, "winerror", None)
    return win_err == 10048 or exc.errno in (errno.EADDRINUSE, 10048)


def _stop_other_web_instances(current_pid: int) -> int:
    """Stop other running `blog_tool.py web` processes on Windows so restart succeeds cleanly."""
    if sys.platform != "win32":
        return 0
    ps_script = (
        f"$me = {int(current_pid)}; "
        "$procs = Get-CimInstance Win32_Process | Where-Object { "
        "$_.ProcessId -ne $me -and $_.Name -match '^(pythonw?|pyw?)\\.exe$' "
        "-and $_.CommandLine -like '*blog_tool.py*' -and $_.CommandLine -match '\\bweb\\b' "
        "}; "
        "$cnt = 0; "
        "foreach ($p in $procs) { "
        "try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; $cnt++ } catch {} "
        "}; "
        "Write-Output $cnt"
    )
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creationflags,
        )
        out = (proc.stdout or "").strip().splitlines()
        return int(out[-1]) if out and out[-1].strip().isdigit() else 0
    except Exception:
        return 0


def run_server(
    service: BlogService,
    host: str = "0.0.0.0",
    port: int = 8765,
    open_browser: bool = False,
    replace_existing: bool = False,
    start_monitor: bool = False,
) -> int:
    httpd: BlogHTTPServer | None = None
    try:
        httpd = BlogHTTPServer((host, port), service, host_display=host, port_display=port)
    except OSError as exc:
        if _is_port_in_use_error(exc) and replace_existing:
            print(f"[提示] 检测到端口 {port} 已被旧服务占用，正在平滑停止旧进程并重启...")
            stopped = _stop_other_web_instances(os.getpid())
            if stopped > 0:
                last_exc: OSError = exc
                for _ in range(15):
                    time.sleep(0.25)
                    try:
                        httpd = BlogHTTPServer((host, port), service, host_display=host, port_display=port)
                        break
                    except OSError as retry_exc:
                        last_exc = retry_exc
                if httpd is None:
                    exc = last_exc
        if httpd is None:
            if _is_port_in_use_error(exc):
                print("=" * 64)
                print(f"  [启动失败] 端口 {port} 已被占用！")
                print("  可能原因：")
                print("  1. 后台静默服务（start_bg_silent.vbs）正在运行，可先双击 stop_bg_silent.vbs 停止。")
                print(f"  2. 其他程序占用了 {port} 端口，可在 data\\config.json 中修改 web.port 后重试。")
                print("=" * 64)
            else:
                print(f"[启动失败] 无法监听 {host}:{port}：{exc}")
            return 1

    if start_monitor:
        service.monitor.start()

    urls = build_access_urls(host, port)
    print("=" * 64)
    print("  坂道博客极速抓图 & 实时监控服务已启动（PC + iOS 通用）")
    print("=" * 64)
    print(f"  PC 本机访问 : {urls['local_url']}")
    for u in urls["lan_urls"]:
        print(f"  iOS 手机访问: {u}  (同一Wi-Fi下 Safari 打开或点右上角扫码)")
    cache_stats = service.get_cache_stats()
    print(f"  图片保存目录: {service.config.download_dir}")
    print(f"  本地磁盘缓存: {cache_stats['cache_dir']} (上限 {cache_stats['max_size_gb']} GB)")
    print("  按 Ctrl+C 停止服务")
    print("=" * 64)
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(urls["local_url"])).start()
    try:
        httpd.serve_forever()
    finally:
        httpd.shutting_down.set()
        service.event_bus.close_all()
        httpd.shutdown()
        httpd.server_close()
    return 0
