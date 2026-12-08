"""Hinatazaka46 (日向坂46) official blog provider."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from ..html_dom import DOMNode, parse_html
from ..models import BlogPost, BlogSummary, MemberInfo, SiteInfo
from .base import (
    BaseBlogProvider,
    clean_body_text,
    extract_article_content,
    extract_bg_url,
    normalize_datetime,
    normalize_whitespace,
)

BASE_URL = "https://www.hinatazaka46.com"
TOP_URL = f"{BASE_URL}/s/official/diary/member?ima=0000"
LIST_URL = f"{BASE_URL}/s/official/diary/member/list?ima=0000"
ARTIST_URL = f"{BASE_URL}/s/official/search/artist?ima=0000"

_OPTION_UPDATE_RE = re.compile(r"^(.+?)\(([^)]+?)\s*更新\)\s*\|\s*(.*)$")
_CT_RE = re.compile(r"[?&]ct=([0-9]+)")
_DETAIL_ID_RE = re.compile(r"/diary/detail/(\d+)")
_ARTIST_ID_RE = re.compile(r"/artist/(\d+)")


class HinatazakaProvider(BaseBlogProvider):
    site_info = SiteInfo(
        site_id="hinatazaka46",
        name_zh="日向坂46",
        name_ja="日向坂46",
        base_url=BASE_URL,
        blog_list_url=TOP_URL,
        theme_color="#7cc7e8",
    )

    def _parse_member_options(self, doc: DOMNode) -> list[MemberInfo]:
        members: dict[str, MemberInfo] = {}
        for opt in doc.find_all("option"):
            val = opt.attr("value")
            m_ct = _CT_RE.search(val)
            if not m_ct:
                continue
            ct = m_ct.group(1)
            raw_text = opt.get_text(strip=True)
            if not raw_text:
                continue
            m_up = _OPTION_UPDATE_RE.match(raw_text)
            if m_up:
                name_ja = normalize_whitespace(m_up.group(1))
                update_hint = normalize_whitespace(m_up.group(2))
                title_hint = normalize_whitespace(m_up.group(3))
            else:
                name_ja = normalize_whitespace(raw_text.split("(")[0])
                update_hint = ""
                title_hint = ""
            if not name_ja:
                continue
            members[ct] = MemberInfo(
                site_id=self.site_id,
                member_id=ct,
                name_ja=name_ja,
                latest_update_hint=update_hint,
                latest_title_hint=title_hint,
                blog_url=f"{LIST_URL}&ct={ct}",
                is_active=True,
            )
        return list(members.values())

    def _fetch_artist_avatars(self, bypass_cache: bool = False) -> dict[str, str]:
        """Return mapping from member_id / compact Japanese name to official portrait URL."""
        avatars: dict[str, str] = {}
        try:
            html = self._get_html(ARTIST_URL, category="html_artist", bypass_cache=bypass_cache)
            doc = parse_html(html)
        except Exception:
            return avatars

        for li in doc.find_all("li", class_="p-member__item"):
            a = li.find("a")
            img = li.find("img")
            if not a or not img:
                continue
            src = img.attr("src")
            if not src:
                continue
            full_img = urljoin(BASE_URL, src)
            m_id = _ARTIST_ID_RE.search(a.attr("href"))
            if m_id and m_id.group(1) != "00":
                avatars[m_id.group(1)] = full_img
            name_node = li.find("div", class_="c-member__name") or li.find("p", class_="c-member__name")
            if name_node:
                compact = normalize_whitespace(name_node.get_text()).replace(" ", "")
                if compact:
                    avatars[compact] = full_img
        return avatars

    def sync_members(self, fetch_avatars: bool = True, bypass_cache: bool = False) -> list[MemberInfo]:
        html = self._get_html(TOP_URL, category="html_list", bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)

        # Fallback icons from top page cards
        card_avatars: dict[str, str] = {}
        for item in doc.find_all("li", class_="p-blog-top__item"):
            name_node = item.find("div", class_="c-blog-top__name")
            icon_node = item.find("div", class_="c-blog__icon")
            if name_node and icon_node:
                bg = extract_bg_url(icon_node.attr("style"))
                if bg:
                    compact = normalize_whitespace(name_node.get_text()).replace(" ", "")
                    card_avatars[compact] = urljoin(BASE_URL, bg)

        artist_avatars = self._fetch_artist_avatars(bypass_cache=bypass_cache) if fetch_avatars else {}
        for m in members:
            compact = m.name_ja.replace(" ", "")
            m.avatar_url = (
                artist_avatars.get(m.member_id)
                or artist_avatars.get(compact)
                or card_avatars.get(compact)
                or ""
            )
        return members

    @staticmethod
    def _extract_images_from_text_node(text_node: DOMNode | None) -> list[str]:
        if not text_node:
            return []
        image_urls: list[str] = []
        seen: set[str] = set()
        for img in text_node.find_all("img"):
            src = (img.attr("src") or img.attr("data-src") or img.attr("data-original")).strip()
            if not src or src.startswith("data:"):
                continue
            if "/hinata/img/" in src or "jasrac" in src.lower() or src.lower().endswith(".svg"):
                continue
            full_url = urljoin(BASE_URL, src)
            if full_url not in seen:
                seen.add(full_url)
                image_urls.append(full_url)
        return image_urls

    def _parse_top_cards(self, doc: DOMNode, name_to_id: dict[str, str]) -> list[BlogSummary]:
        summaries: list[BlogSummary] = []
        seen: set[str] = set()

        # Hero latest card (.p-blog-main)
        main_box = doc.find("div", class_="p-blog-main")
        if main_box:
            head_link = main_box.find("a", class_="p-blog-main__head")
            if head_link:
                m_id = _DETAIL_ID_RE.search(head_link.attr("href"))
                if m_id:
                    post_id = m_id.group(1)
                    seen.add(post_id)
                    name_node = main_box.find("div", class_="c-blog-main__name")
                    member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""
                    prof_link = main_box.find("a", class_="c-blog__profilelink")
                    m_art = _ARTIST_ID_RE.search(prof_link.attr("href")) if prof_link else None
                    member_id = (
                        m_art.group(1)
                        if m_art
                        else name_to_id.get(member_name_ja.replace(" ", ""), "")
                    )
                    title_node = main_box.find("p", class_="c-blog-main__title")
                    date_node = main_box.find("time", class_="c-blog-main__date")
                    img_node = main_box.find("div", class_="c-blog-main__image")
                    cover = extract_bg_url(img_node.attr("style")) if img_node else ""
                    summaries.append(
                        BlogSummary(
                            site_id=self.site_id,
                            post_id=post_id,
                            url=urljoin(BASE_URL, head_link.attr("href")),
                            title=normalize_whitespace(title_node.get_text()) if title_node else "",
                            published_at=normalize_datetime(date_node.get_text()) if date_node else "",
                            member_name_ja=member_name_ja,
                            member_id=member_id,
                            cover_url=urljoin(BASE_URL, cover) if cover else "",
                        )
                    )

        # Latest grid cards (.p-blog-top__item)
        for li in doc.find_all("li", class_="p-blog-top__item"):
            a = li.find("a")
            if not a:
                continue
            m_id = _DETAIL_ID_RE.search(a.attr("href"))
            if not m_id:
                continue
            post_id = m_id.group(1)
            if post_id in seen:
                continue
            seen.add(post_id)

            name_node = li.find("div", class_="c-blog-top__name")
            member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""
            member_id = name_to_id.get(member_name_ja.replace(" ", ""), "")
            title_node = li.find("p", class_="c-blog-top__title")
            date_node = li.find("time", class_="c-blog-top__date")
            img_node = li.find("div", class_="c-blog__image")
            cover = extract_bg_url(img_node.attr("style")) if img_node else ""

            summaries.append(
                BlogSummary(
                    site_id=self.site_id,
                    post_id=post_id,
                    url=urljoin(BASE_URL, a.attr("href")),
                    title=normalize_whitespace(title_node.get_text()) if title_node else "",
                    published_at=normalize_datetime(date_node.get_text()) if date_node else "",
                    member_name_ja=member_name_ja,
                    member_id=member_id,
                    cover_url=urljoin(BASE_URL, cover) if cover else "",
                )
            )
        return summaries

    def _parse_article_blocks(
        self,
        doc: DOMNode,
        name_to_id: dict[str, str],
        forced_member_id: str = "",
    ) -> list[BlogSummary]:
        summaries: list[BlogSummary] = []
        seen: set[str] = set()
        for art in doc.find_all("div", class_="p-blog-article"):
            detail_a = art.find("a", class_="c-button-blog-detail")
            post_id = ""
            detail_url = ""
            if detail_a:
                href = detail_a.attr("href")
                m_id = _DETAIL_ID_RE.search(href)
                if m_id:
                    post_id = m_id.group(1)
                    detail_url = urljoin(BASE_URL, href)
            if not post_id or post_id in seen:
                continue
            seen.add(post_id)

            title_node = art.find("div", class_="c-blog-article__title")
            date_node = art.find("div", class_="c-blog-article__date")
            name_node = art.find("div", class_="c-blog-article__name")
            text_node = art.find("div", class_="c-blog-article__text")

            member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""
            member_id = forced_member_id
            if not member_id and name_node:
                a_mem = name_node.find("a")
                if a_mem:
                    m_ct = _CT_RE.search(a_mem.attr("href"))
                    if m_ct:
                        member_id = m_ct.group(1)
            if not member_id:
                member_id = name_to_id.get(member_name_ja.replace(" ", ""), "")

            images, body_text, content_blocks = extract_article_content(
                text_node,
                BASE_URL,
                lambda src: (
                    "/hinata/img/" not in src
                    and "jasrac" not in src.lower()
                    and not src.lower().endswith(".svg")
                ),
            )
            excerpt = normalize_whitespace(body_text)[:120]

            summaries.append(
                BlogSummary(
                    site_id=self.site_id,
                    post_id=post_id,
                    url=detail_url,
                    title=normalize_whitespace(title_node.get_text()) if title_node else "",
                    published_at=normalize_datetime(date_node.get_text()) if date_node else "",
                    member_name_ja=member_name_ja,
                    member_id=member_id,
                    cover_url=images[0] if images else "",
                    excerpt=excerpt,
                    image_urls=images,
                    body_text=body_text,
                    content_blocks=content_blocks,
                )
            )
        return summaries

    def fetch_latest_posts(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        if page <= 0:
            # Fast lightweight top page (~52KB) contains latest cards + all member update timestamps
            html = self._get_html(TOP_URL, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
            doc = parse_html(html)
            members = self._parse_member_options(doc)
            name_to_id = {m.name_ja.replace(" ", ""): m.member_id for m in members}
            summaries = self._parse_top_cards(doc, name_to_id)
            return summaries, members

        url = f"{LIST_URL}&page={page}"
        html = self._get_html(url, referer=TOP_URL, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        name_to_id = {m.name_ja.replace(" ", ""): m.member_id for m in members}
        summaries = self._parse_article_blocks(doc, name_to_id)
        return summaries, members

    def fetch_archive_page(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        """Fetch full 20-article paginated archive pages (page=0..N) with zero gap after TOP_URL's 12 cards."""
        url = f"{LIST_URL}&page={max(0, int(page))}"
        html = self._get_html(url, referer=TOP_URL, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        name_to_id = {m.name_ja.replace(" ", ""): m.member_id for m in members}
        summaries = self._parse_article_blocks(doc, name_to_id)
        return summaries, members

    def fetch_member_posts(
        self,
        member_id: str,
        page: int = 0,
        bypass_cache: bool = False,
    ) -> list[BlogSummary]:
        url = f"{LIST_URL}&ct={member_id}"
        if page > 0:
            url += f"&page={page}"
        html = self._get_html(url, referer=TOP_URL, category="html_member", bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        name_to_id = {m.name_ja.replace(" ", ""): m.member_id for m in members}
        return self._parse_article_blocks(doc, name_to_id, forced_member_id=member_id)

    def fetch_post_detail(self, post_id: str, url: str = "", bypass_cache: bool = False) -> BlogPost:
        detail_url = url or f"{BASE_URL}/s/official/diary/detail/{post_id}?ima=0000&cd=member"
        html = self._get_html(detail_url, referer=TOP_URL, category="html_detail", bypass_cache=bypass_cache)
        doc = parse_html(html)

        art = doc.find("div", class_="p-blog-article") or doc
        title_node = art.find("div", class_="c-blog-article__title")
        date_node = art.find("div", class_="c-blog-article__date")
        name_node = art.find("div", class_="c-blog-article__name")
        text_node = art.find("div", class_="c-blog-article__text")

        member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""
        member_id = ""
        if name_node:
            a_mem = name_node.find("a")
            if a_mem:
                m_ct = _CT_RE.search(a_mem.attr("href"))
                if m_ct:
                    member_id = m_ct.group(1)

        image_urls, body_text, content_blocks = extract_article_content(
            text_node,
            BASE_URL,
            lambda src: (
                "/hinata/img/" not in src
                and "jasrac" not in src.lower()
                and not src.lower().endswith(".svg")
            ),
        )

        return BlogPost(
            site_id=self.site_id,
            post_id=str(post_id),
            url=detail_url,
            title=normalize_whitespace(title_node.get_text()) if title_node else "",
            published_at=normalize_datetime(date_node.get_text()) if date_node else "",
            member_id=member_id,
            member_name_ja=member_name_ja,
            body_text=body_text,
            image_urls=image_urls,
            content_blocks=content_blocks,
        )
