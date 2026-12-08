"""Boku ga Mitakatta Aozora (僕が見たかった青空 / 仆青) official blog provider."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from ..html_dom import DOMNode, parse_html
from ..models import BlogPost, BlogSummary, MemberInfo, SiteInfo
from .base import (
    BaseBlogProvider,
    extract_article_content,
    extract_bg_url,
    normalize_datetime,
    normalize_whitespace,
)

BASE_URL = "https://bokuao.com"
LIST_URL = f"{BASE_URL}/blog/list/1/0/"
PROFILE_URL = f"{BASE_URL}/feature/profile"

_WRITER_RE = re.compile(r"[?&]writer=(\d+)")
_DETAIL_ID_RE = re.compile(r"/blog/detail/(\d+)")


class BokuaoProvider(BaseBlogProvider):
    site_info = SiteInfo(
        site_id="bokuao",
        name_zh="仆青",
        name_ja="僕が見たかった青空",
        base_url=BASE_URL,
        blog_list_url=LIST_URL,
        theme_color="#2563eb",
    )

    def _parse_member_options(self, doc: DOMNode) -> list[MemberInfo]:
        members: dict[str, MemberInfo] = {}
        for opt in doc.find_all("option"):
            val = opt.attr("value")
            m_w = _WRITER_RE.search(val)
            if not m_w:
                continue
            writer_id = m_w.group(1)
            if writer_id == "0":
                continue
            name_ja = normalize_whitespace(opt.get_text(strip=True))
            if not name_ja or name_ja.upper() == "ALL":
                continue
            members[writer_id] = MemberInfo(
                site_id=self.site_id,
                member_id=writer_id,
                name_ja=name_ja,
                blog_url=f"{LIST_URL}?writer={writer_id}",
                is_active=True,
            )
        return list(members.values())

    def _fetch_profile_avatars(self, bypass_cache: bool = False) -> dict[str, str]:
        """Return mapping from compact Japanese name to official portrait URL on bokuao.com/feature/profile."""
        avatars: dict[str, str] = {}
        try:
            html = self._get_html(PROFILE_URL, category="html_artist", bypass_cache=bypass_cache)
            doc = parse_html(html)
        except Exception:
            return avatars

        prof_ul = doc.find("ul", class_="list--profile") or doc
        for li in prof_ul.find_all("li"):
            name_p = li.find("p", class_="name")
            ph = li.find("figure", class_="ph")
            if not name_p or not ph:
                continue
            img = ph.find("img")
            if not img:
                continue
            bg = extract_bg_url(img.attr("style"))
            src = bg or img.attr("src")
            if not src or "dummy.gif" in src or "blank_thumb.gif" in src:
                continue
            full_img = urljoin(BASE_URL, src)
            # Extract Japanese name excluding nested <span class="rubi"> romaji
            rubi = name_p.find("span", class_="rubi")
            rubi_txt = rubi.get_text(strip=True) if rubi else ""
            raw_name = name_p.get_text(strip=True)
            if rubi_txt and raw_name.endswith(rubi_txt):
                raw_name = raw_name[: -len(rubi_txt)]
            compact = normalize_whitespace(raw_name).replace(" ", "")
            if compact:
                avatars[compact] = full_img
        return avatars

    def sync_members(self, fetch_avatars: bool = True, bypass_cache: bool = False) -> list[MemberInfo]:
        html = self._get_html(LIST_URL, category="html_list", bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        avatars = self._fetch_profile_avatars(bypass_cache=bypass_cache) if fetch_avatars else {}
        for m in members:
            compact = m.name_ja.replace(" ", "")
            m.avatar_url = avatars.get(compact, "")
        return members

    def _parse_list_cards(self, doc: DOMNode, forced_member_id: str = "") -> list[BlogSummary]:
        name_to_id: dict[str, str] = {
            m.name_ja.replace(" ", ""): m.member_id
            for m in self._parse_member_options(doc)
        }
        ul = doc.find("ul", class_="list--contents") or doc
        summaries: list[BlogSummary] = []
        seen_ids: set[str] = set()

        for li in ul.find_all("li"):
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

            writer_p = li.find("p", class_="writer")
            member_name_ja = normalize_whitespace(writer_p.get_text()) if writer_p else ""
            compact_name = member_name_ja.replace(" ", "")
            member_id = forced_member_id or name_to_id.get(compact_name, "")

            title_p = li.find("p", class_="tit")
            title = normalize_whitespace(title_p.get_text()) if title_p else ""

            date_node = li.find("time", class_="date") or li.find("p", class_="date")
            raw_date = (date_node.attr("datetime") or date_node.get_text()) if date_node else ""
            published_at = normalize_datetime(raw_date)

            cover_url = ""
            thumb = li.find("figure", class_="thumb")
            if thumb:
                img = thumb.find("img")
                if img:
                    bg = extract_bg_url(img.attr("style"))
                    if bg:
                        cover_url = urljoin(BASE_URL, bg)
                    elif img.attr("src") and "blank_thumb" not in img.attr("src") and "dummy.gif" not in img.attr("src"):
                        cover_url = urljoin(BASE_URL, img.attr("src"))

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
                )
            )
        return summaries

    def fetch_latest_posts(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        url = LIST_URL if page <= 0 else f"{LIST_URL}?writer=0&page={page + 1}"
        html = self._get_html(url, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
        doc = parse_html(html)
        members = self._parse_member_options(doc)
        summaries = self._parse_list_cards(doc)
        return summaries, members

    def fetch_member_posts(
        self,
        member_id: str,
        page: int = 0,
        bypass_cache: bool = False,
    ) -> list[BlogSummary]:
        url = f"{LIST_URL}?writer={member_id}"
        if page > 0:
            url += f"&page={page + 1}"
        html = self._get_html(url, referer=LIST_URL, category="html_member", bypass_cache=bypass_cache)
        doc = parse_html(html)
        return self._parse_list_cards(doc, forced_member_id=str(member_id))

    def fetch_post_detail(self, post_id: str, url: str = "", bypass_cache: bool = False) -> BlogPost:
        detail_url = url or f"{BASE_URL}/blog/detail/{post_id}"
        html = self._get_html(detail_url, referer=LIST_URL, category="html_detail", bypass_cache=bypass_cache)
        doc = parse_html(html)

        info_sub = doc.find("div", class_="info--sub")
        writer_node = info_sub.find("p", class_="writer") if info_sub else doc.find("p", class_="writer")
        member_name_ja = normalize_whitespace(writer_node.get_text()) if writer_node else ""

        member_id = ""
        for a in doc.find_all("a"):
            m_w = _WRITER_RE.search(a.attr("href"))
            if m_w and m_w.group(1) != "0":
                member_id = m_w.group(1)
                break

        section = doc.find("section", class_="section--detail") or doc
        title_node = section.find("p", class_="tit")
        title = normalize_whitespace(title_node.get_text()) if title_node else ""

        date_node = section.find("p", class_="date") or section.find("time", class_="date")
        published_at = normalize_datetime(date_node.get_text()) if date_node else ""

        box = section.find("div", class_="txt")
        image_urls, body_text, content_blocks = extract_article_content(
            box,
            BASE_URL,
            lambda src: (
                "/static/" not in src
                and "dummy.gif" not in src
                and "blank_thumb" not in src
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
