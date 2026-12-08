"""Sakurazaka46 (櫻坂46) official blog provider."""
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

BASE_URL = "https://sakurazaka46.com"
LIST_URL = f"{BASE_URL}/s/s46/diary/blog/list?ima=0000"
ARTIST_URL = f"{BASE_URL}/s/s46/search/artist?ima=0000"

_OPTION_UPDATE_RE = re.compile(r"^(.+?)\(([^)]+?)\s*更新\)\s*\|\s*(.*)$")
_CT_RE = re.compile(r"[?&]ct=(\d+)")
_DETAIL_ID_RE = re.compile(r"/diary/detail/(\d+)")
_ARTIST_ID_RE = re.compile(r"/artist/(\d+)")


class SakurazakaProvider(BaseBlogProvider):
    site_info = SiteInfo(
        site_id="sakurazaka46",
        name_zh="樱坂46",
        name_ja="櫻坂46",
        base_url=BASE_URL,
        blog_list_url=LIST_URL,
        theme_color="#f19db5",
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
                blog_url=f"{BASE_URL}/s/s46/diary/blog/list?ima=0000&ct={ct}",
                is_active=True,
            )
        return list(members.values())

    def _fetch_artist_avatars(self, bypass_cache: bool = False) -> dict[str, str]:
        """Return mapping from member_id (and normalized Japanese name) to official portrait URL."""
        avatars: dict[str, str] = {}
        try:
            html = self._get_html(ARTIST_URL, category="html_artist", bypass_cache=bypass_cache)
            doc = parse_html(html)
        except Exception:
            return avatars

        for li in doc.find_all("li", class_="box"):
            a = li.find("a")
            img = li.find("img")
            if not a or not img:
                continue
            href = a.attr("href")
            src = img.attr("src")
            if not src:
                continue
            full_img = urljoin(BASE_URL, src)
            m_id = _ARTIST_ID_RE.search(href)
            if m_id and m_id.group(1) != "00":
                avatars[m_id.group(1)] = full_img
            name_node = li.find("p", class_="name")
            if name_node:
                norm_name = normalize_whitespace(name_node.get_text()).replace(" ", "")
                if norm_name:
                    avatars[norm_name] = full_img
        return avatars

    def sync_members(self, fetch_avatars: bool = True, bypass_cache: bool = False) -> list[MemberInfo]:
        html = self._get_html(LIST_URL, category="html_list", bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)

        # Also extract avatar URLs seen directly on the blog list cards as fallback
        card_avatars: dict[str, str] = {}
        for li in doc.find_all("li", class_="box"):
            name_node = li.find("p", class_="name")
            ph = li.find("p", class_="ph")
            if name_node and ph:
                img = ph.find("img")
                if img and img.attr("src"):
                    key = normalize_whitespace(name_node.get_text()).replace(" ", "")
                    card_avatars[key] = urljoin(BASE_URL, img.attr("src"))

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

    def _parse_list_cards(
        self,
        doc: DOMNode,
        forced_member_id: str = "",
        allow_time_hint: bool = True,
    ) -> list[BlogSummary]:
        # Build quick name -> (ct, update_hint) lookup from dropdown options on the same page
        name_to_meta: dict[str, tuple[str, str]] = {}
        for mem in self._parse_member_options(doc):
            name_to_meta[mem.name_ja.replace(" ", "")] = (mem.member_id, mem.latest_update_hint)

        ul = doc.find("ul", class_="com-blog-part")
        cards = ul.find_all("li", class_="box") if ul else doc.find_all("li", class_="box")
        summaries: list[BlogSummary] = []
        seen_ids: set[str] = set()
        used_hint_members: set[str] = set()

        for li in cards:
            a = li.find("a")
            if not a:
                continue
            href = a.attr("href")
            m_id = _DETAIL_ID_RE.search(href)
            if not m_id:
                continue
            post_id = m_id.group(1)
            if post_id in seen_ids:
                continue
            seen_ids.add(post_id)

            name_node = li.find("p", class_="name")
            member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""
            compact_name = member_name_ja.replace(" ", "")
            meta_id, meta_hint = name_to_meta.get(compact_name, ("", ""))
            member_id = forced_member_id or meta_id

            title_node = li.find("h3", class_="title")
            title = normalize_whitespace(title_node.get_text()) if title_node else ""

            date_node = li.find("p", class_="date")
            published_at = normalize_datetime(date_node.get_text()) if date_node else ""
            # Enrich latest post per member on page 0 with exact HH:MM from dropdown hint
            if (
                allow_time_hint
                and published_at
                and len(published_at) == 10
                and meta_hint
                and compact_name not in used_hint_members
            ):
                hm = re.match(r"(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})", meta_hint)
                if hm:
                    h_mo, h_d, h_hh, h_mm = (int(x) for x in hm.groups())
                    if published_at.endswith(f"-{h_mo:02d}-{h_d:02d}"):
                        published_at = f"{published_at} {h_hh:02d}:{h_mm:02d}"
                        used_hint_members.add(compact_name)

            lead_node = li.find("p", class_="lead")
            excerpt = normalize_whitespace(lead_node.get_text()) if lead_node else ""

            cover_url = ""
            cover_span = li.find("span", class_="img")
            if cover_span:
                bg = extract_bg_url(cover_span.attr("style"))
                if bg:
                    cover_url = urljoin(BASE_URL, bg)

            summaries.append(
                BlogSummary(
                    site_id=self.site_id,
                    post_id=post_id,
                    url=urljoin(BASE_URL, href),
                    title=title,
                    published_at=published_at,
                    member_name_ja=member_name_ja,
                    member_id=member_id,
                    cover_url=cover_url,
                    excerpt=excerpt,
                )
            )
        return summaries

    def fetch_latest_posts(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        url = LIST_URL if page <= 0 else f"{LIST_URL}&page={page}"
        html = self._get_html(url, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        summaries = self._parse_list_cards(doc, allow_time_hint=(page <= 0))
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
        html = self._get_html(url, category="html_member", bypass_cache=bypass_cache)
        doc = parse_html(html)
        return self._parse_list_cards(doc, forced_member_id=member_id, allow_time_hint=(page <= 0))

    def fetch_post_detail(self, post_id: str, url: str = "", bypass_cache: bool = False) -> BlogPost:
        detail_url = url or f"{BASE_URL}/s/s46/diary/detail/{post_id}?ima=0000&cd=blog"
        html = self._get_html(detail_url, referer=LIST_URL, category="html_detail", bypass_cache=bypass_cache)
        doc = parse_html(html)

        article = doc.find("article") or doc

        # Title
        title_node = article.find("h1", class_="title")
        title = normalize_whitespace(title_node.get_text()) if title_node else ""

        # Author & exact publish time from .blog-foot
        member_name_ja = ""
        published_at = ""
        blog_foot = article.find("div", class_="blog-foot") or doc.find("div", class_="blog-foot")
        if blog_foot:
            n_node = blog_foot.find("p", class_="name")
            d_node = blog_foot.find("p", class_="date")
            if n_node:
                member_name_ja = normalize_whitespace(n_node.get_text())
            if d_node:
                published_at = normalize_datetime(d_node.get_text())

        # Member ct ID from .blog-foot-nav
        member_id = ""
        foot_nav = article.find("div", class_="blog-foot-nav") or doc.find("div", class_="blog-foot-nav")
        if foot_nav:
            for a in foot_nav.find_all("a"):
                m_ct = _CT_RE.search(a.attr("href"))
                if m_ct:
                    member_id = m_ct.group(1)
                    break

        # Body, Images & original interleaved blocks strictly inside .box-article
        box = article.find("div", class_="box-article")
        image_urls, body_text, content_blocks = extract_article_content(
            box,
            BASE_URL,
            lambda src: (
                "/common/" not in src
                and "app_icon" not in src
                and "com-logo" not in src
                and not src.lower().endswith(".svg")
            ),
        )

        return BlogPost(
            site_id=self.site_id,
            post_id=str(post_id),
            url=detail_url,
            title=title,
            published_at=published_at,
            member_id=member_id,
            member_name_ja=member_name_ja,
            body_text=body_text,
            image_urls=image_urls,
            content_blocks=content_blocks,
        )
