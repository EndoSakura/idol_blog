"""Abstract base interface for blog site providers (extensible to any blog site)."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any, Callable
from urllib.parse import urljoin

from ..html_dom import DOMNode
from ..http_client import HttpClient
from ..models import BlogPost, BlogSummary, MemberInfo, SiteInfo


def normalize_whitespace(text: str) -> str:
    """Trim normal and full-width spaces."""
    if not text:
        return ""
    return re.sub(r"[\s\u3000]+", " ", text).strip()


def clean_body_text(text: str) -> str:
    """Collapse excessive blank lines in blog body text while keeping paragraphs readable."""
    if not text:
        return ""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 2:
                out.append("")
        else:
            blank_run = 0
            out.append(line)
    return "\n".join(out).strip()


def normalize_datetime(raw: str) -> str:
    """Normalize '2026/11/25 20:50' or '2026.11.25 21:06' or '2026/11/25' -> 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD'."""
    s = normalize_whitespace(raw)
    m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", s)
    if not m:
        return s
    y, mo, d, hh, mm = m.groups()
    base = f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    if hh is not None and mm is not None:
        return f"{base} {int(hh):02d}:{int(mm):02d}"
    return base


def extract_bg_url(style: str) -> str:
    m = re.search(r'url\(["\']?([^"\')]+)["\']?\)', style or "")
    return m.group(1).strip() if m else ""


def split_text_to_blocks(text: str) -> list[dict[str, Any]]:
    """Split cleaned blog text into line-level text blocks preserving blank-line gaps."""
    if not text:
        return []
    blocks: list[dict[str, Any]] = []
    blank_seen = False
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            if blocks:
                blank_seen = True
            continue
        item: dict[str, Any] = {"type": "text", "text": line}
        if blank_seen:
            item["gap"] = True
            blank_seen = False
        blocks.append(item)
    return blocks


def extract_article_content(
    container: DOMNode | None,
    base_url: str,
    image_src_filter: Callable[[str], bool],
) -> tuple[list[str], str, list[dict[str, Any]]]:
    """
    Extract (image_urls, body_text, content_blocks) from an official blog body container
    while preserving exact original text-and-photo interleaving (matching official site & 46log.com).
    """
    if not container:
        return [], "", []

    image_urls: list[str] = []
    url_to_idx: dict[str, int] = {}
    blocks: list[dict[str, Any]] = []
    text_buf: list[str] = []
    body_parts: list[str] = []

    def _flush_text() -> None:
        if not text_buf:
            return
        raw = "".join(text_buf)
        text_buf.clear()
        cleaned = clean_body_text(raw)
        if not cleaned:
            return
        body_parts.append(cleaned)
        blocks.extend(split_text_to_blocks(cleaned))

    def _walk(node: DOMNode) -> None:
        if node.tag == "#text":
            text_buf.append(node.text_parts[0])
            return
        if node.tag in ("script", "style", "noscript"):
            return
        if node.tag == "br":
            text_buf.append("\n")
            return
        if node.tag == "img":
            src = (node.attr("src") or node.attr("data-src") or node.attr("data-original")).strip()
            if src and not src.startswith("data:") and image_src_filter(src):
                full_url = urljoin(base_url, src)
                if full_url not in url_to_idx:
                    image_urls.append(full_url)
                    url_to_idx[full_url] = len(image_urls)
                _flush_text()
                blocks.append({
                    "type": "image",
                    "idx": url_to_idx[full_url],
                    "url": full_url,
                })
            return
        for child in node.children:
            _walk(child)
        if node.tag in ("p", "div", "li"):
            text_buf.append("\n")

    _walk(container)
    _flush_text()
    body_text = clean_body_text("\n\n".join(body_parts))
    return image_urls, body_text, blocks


class BaseBlogProvider(ABC):
    """Interface that any blog site adapter implements."""

    site_info: SiteInfo

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    @property
    def site_id(self) -> str:
        return self.site_info.site_id

    def _get_html(
        self,
        url: str,
        *,
        referer: str = "",
        category: str | None = None,
        ttl: float | None = None,
        bypass_cache: bool = False,
    ) -> str:
        try:
            return self.http.get_text(
                url,
                referer=referer,
                cache_category=category,
                cache_ttl=ttl,
                bypass_cache=bypass_cache,
            )
        except TypeError:
            # Backward compatibility for simple mock HttpClient subclasses
            return self.http.get_text(url, referer=referer)

    @abstractmethod
    def sync_members(self, fetch_avatars: bool = True, bypass_cache: bool = False) -> list[MemberInfo]:
        """Fetch current active member list (and optional portraits) from the site."""

    @abstractmethod
    def fetch_latest_posts(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        """
        Fetch latest global blog posts (page 0 = newest) and, when available on the same page,
        lightweight member update hints from the site dropdown.
        """

    def fetch_archive_page(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        """
        Fetch contiguous archive page `page` (0-indexed) for chronological backfill / Load More.
        Defaults to fetch_latest_posts; providers whose top page differs from paginated list override this.
        """
        return self.fetch_latest_posts(page=page, bypass_cache=bypass_cache, cache_ttl=cache_ttl)

    @abstractmethod
    def fetch_member_posts(
        self,
        member_id: str,
        page: int = 0,
        bypass_cache: bool = False,
    ) -> list[BlogSummary]:
        """Fetch blog summaries for a specific member (newest first)."""

    @abstractmethod
    def fetch_post_detail(self, post_id: str, url: str = "", bypass_cache: bool = False) -> BlogPost:
        """Fetch full detail (metadata, body text, and all full-resolution image URLs) for a post."""
