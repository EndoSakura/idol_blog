"""High-speed concurrent image downloader and local archive manager."""
from __future__ import annotations

import io
import json
import mimetypes
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse

from .config import ConfigManager
from .http_client import HttpClient
from .models import BlogPost, DownloadResult, ImageItem
from .providers import PROVIDER_CLASSES

_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_VALID_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic"})


def sanitize_filename(name: str, max_len: int = 50) -> str:
    cleaned = _ILLEGAL_WIN_CHARS.sub("_", (name or "").strip())
    cleaned = re.sub(r"[\s\u3000]+", " ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _guess_extension(url: str, content_type: str = "") -> str:
    path = urlparse(url).path
    ext = Path(path).suffix.lower()
    if ext in _VALID_IMAGE_EXTS:
        return ".jpg" if ext == ".jpeg" else ext
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        guessed = mimetypes.guess_extension(ct) or ""
        if guessed in (".jpe", ".jpeg"):
            return ".jpg"
        if guessed in _VALID_IMAGE_EXTS:
            return guessed
    return ".jpg"


def _is_valid_image_bytes(data: bytes, content_type: str = "") -> bool:
    """Reject empty bodies or HTML/JSON error pages returned with HTTP 200."""
    if not data or len(data) < 12:
        return False
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith(("text/", "application/json", "application/xml")):
        return False
    # Check common image magic bytes
    if data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a", b"BM")):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return True  # HEIC/AVIF
    # Fallback: trust explicit image/* Content-Type if non-HTML
    return ct.startswith("image/")


def _find_existing_image(post_dir: Path, prefix: str) -> Path | None:
    """Find an already-downloaded image matching prefix with any valid image extension."""
    for ext in (".jpg", ".png", ".webp", ".gif", ".bmp", ".heic"):
        candidate = post_dir / f"{prefix}{ext}"
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate
    return None


class ImageDownloader:
    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config

    def build_post_dir(self, post: BlogPost) -> Path:
        root = self.config.download_dir
        site_cls = PROVIDER_CLASSES.get(post.site_id)
        site_label = sanitize_filename(site_cls.site_info.name_zh if site_cls else post.site_id) or post.site_id

        member_label = (
            sanitize_filename(post.member_name_zh or post.member_name_ja)
            or f"member_{post.member_id or 'unknown'}"
        )
        date_part = sanitize_filename((post.published_at or "unknown")[:10].replace("/", "-").replace(".", "-")) or "unknown"
        title_part = sanitize_filename(post.title, max_len=36)
        folder_name = f"{date_part}_{sanitize_filename(str(post.post_id))}"
        if title_part:
            folder_name = f"{folder_name}_{title_part}"

        layout = self.config.get("folder_layout", default="by_member")
        if layout == "by_date":
            post_dir = root / date_part / sanitize_filename(f"{site_label}_{member_label}_{post.post_id}")
        else:
            post_dir = root / site_label / member_label / folder_name
        post_dir.mkdir(parents=True, exist_ok=True)
        return post_dir

    def download_post(self, post: BlogPost) -> DownloadResult:
        post_dir = self.build_post_dir(post)
        site_cls = PROVIDER_CLASSES.get(post.site_id)
        referer = site_cls.site_info.base_url + "/" if site_cls else ""

        # Save metadata & optional blog text atomically
        if self.config.get("save_meta_json", default=True):
            meta_file = post_dir / "meta.json"
            meta_payload = {
                "site_id": post.site_id,
                "post_id": post.post_id,
                "url": post.url,
                "title": post.title,
                "published_at": post.published_at,
                "member_id": post.member_id,
                "member_name_ja": post.member_name_ja,
                "member_name_zh": post.member_name_zh,
                "image_urls": post.image_urls,
            }
            meta_file.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if self.config.get("save_post_text", default=True) and post.body_text:
            txt_file = post_dir / "post.txt"
            header = (
                f"成员: {post.member_name_zh or post.member_name_ja} ({post.member_name_ja})\n"
                f"标题: {post.title or '(无标题)'}\n"
                f"时间: {post.published_at}\n"
                f"链接: {post.url}\n"
                f"{'=' * 40}\n\n"
            )
            txt_file.write_text(header + post.body_text + "\n", encoding="utf-8")

        if not post.image_urls:
            post.saved_dir = str(post_dir)
            post.images = []
            post.downloaded_count = 0
            return DownloadResult(
                post=post,
                saved_dir=str(post_dir),
                total_images=0,
                downloaded_now=0,
                skipped_existing=0,
                failed_count=0,
            )

        workers = max(1, min(int(self.config.get("max_download_workers", default=8)), 16))
        results_by_idx: dict[int, tuple[ImageItem, bool]] = {}
        errors: list[str] = []

        def _fetch_one(idx: int, img_url: str) -> tuple[ImageItem, bool]:
            orig_stem = sanitize_filename(Path(urlparse(img_url).path).stem, max_len=28) or f"img{idx}"
            prefix = f"{idx:02d}_{orig_stem}"
            existing = _find_existing_image(post_dir, prefix)
            if existing is not None:
                return (
                    ImageItem(
                        site_id=post.site_id,
                        post_id=post.post_id,
                        idx=idx,
                        url=img_url,
                        local_path=str(existing),
                        filename=existing.name,
                        size_bytes=existing.stat().st_size,
                        downloaded=True,
                    ),
                    True,
                )

            ext = _guess_extension(img_url)
            filename = f"{prefix}{ext}"
            target = post_dir / filename
            tmp: Path | None = None

            try:
                data, content_type = self.http.get_bytes(img_url, referer=referer)
                if not _is_valid_image_bytes(data, content_type):
                    raise ValueError(f"非有效图片响应 (Content-Type={content_type or 'unknown'}, {len(data)} bytes)")
                real_ext = _guess_extension(img_url, content_type)
                if real_ext != ext:
                    filename = f"{prefix}{real_ext}"
                    target = post_dir / filename
                tmp = post_dir / f".{filename}.{threading.get_ident()}.part"
                tmp.write_bytes(data)
                tmp.replace(target)
                return (
                    ImageItem(
                        site_id=post.site_id,
                        post_id=post.post_id,
                        idx=idx,
                        url=img_url,
                        local_path=str(target),
                        filename=filename,
                        size_bytes=len(data),
                        downloaded=True,
                    ),
                    False,
                )
            except Exception as exc:
                if tmp is not None and tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                return (
                    ImageItem(
                        site_id=post.site_id,
                        post_id=post.post_id,
                        idx=idx,
                        url=img_url,
                        local_path="",
                        filename=filename,
                        size_bytes=0,
                        downloaded=False,
                        error=str(exc),
                    ),
                    False,
                )

        with ThreadPoolExecutor(max_workers=min(workers, len(post.image_urls))) as pool:
            futs = {
                pool.submit(_fetch_one, idx, u): idx
                for idx, u in enumerate(post.image_urls, start=1)
            }
            for fut in as_completed(futs):
                idx = futs[fut]
                item, skipped = fut.result()
                results_by_idx[idx] = (item, skipped)
                if not item.downloaded:
                    errors.append(f"#{idx} {item.url}: {item.error}")

        ordered_items: list[ImageItem] = []
        downloaded_now = 0
        skipped_existing = 0
        failed_count = 0
        for idx in sorted(results_by_idx):
            item, skipped = results_by_idx[idx]
            ordered_items.append(item)
            if item.downloaded:
                if skipped:
                    skipped_existing += 1
                else:
                    downloaded_now += 1
            else:
                failed_count += 1

        post.images = ordered_items
        post.saved_dir = str(post_dir)
        post.downloaded_count = downloaded_now + skipped_existing

        return DownloadResult(
            post=post,
            saved_dir=str(post_dir),
            total_images=len(ordered_items),
            downloaded_now=downloaded_now,
            skipped_existing=skipped_existing,
            failed_count=failed_count,
            errors=errors,
        )

    @staticmethod
    def build_zip_bytes(file_paths: list[Path]) -> bytes:
        buf = io.BytesIO()
        seen_names: set[str] = set()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            for p in file_paths:
                if p.exists() and p.is_file():
                    arc = p.name
                    if arc in seen_names:
                        arc = f"{p.stem}_{len(seen_names)}{p.suffix}"
                    seen_names.add(arc)
                    zf.write(p, arcname=arc)
        return buf.getvalue()
