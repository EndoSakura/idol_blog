"""Nogizaka46 (乃木坂46) official blog provider using official JSONP API."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

from ..html_dom import parse_html
from ..models import BlogPost, BlogSummary, MemberInfo, SiteInfo
from .base import (
    BaseBlogProvider,
    extract_article_content,
    normalize_datetime,
    normalize_whitespace,
)

BASE_URL = "https://www.nogizaka46.com"
LIST_URL = f"{BASE_URL}/s/n46/diary/MEMBER/list?ima=0000"
MEMBER_API_URL = f"{BASE_URL}/s/n46/api/list/member?callback=res"
BLOG_API_URL = f"{BASE_URL}/s/n46/api/list/blog"

_CT_RE = re.compile(r"[?&]ct=(\d+)")


def _parse_jsonp(raw: str) -> dict[str, Any]:
    s = (raw or "").strip()
    m = re.match(r"^[A-Za-z_]\w*\((.*)\)\s*;?\s*$", s, re.S)
    payload = m.group(1) if m else s
    obj = json.loads(payload)
    return obj if isinstance(obj, dict) else {}


def _valid_nogi_img(src: str) -> bool:
    low = src.lower()
    if low.endswith(".svg") or "/common/" in low or "jasrac" in low or "dummy" in low:
        return False
    return True


class NogizakaProvider(BaseBlogProvider):
    site_info = SiteInfo(
        site_id="nogizaka46",
        name_zh="乃木坂46",
        name_ja="乃木坂46",
        base_url=BASE_URL,
        blog_list_url=LIST_URL,
        theme_color="#742581",
    )

    def sync_members(self, fetch_avatars: bool = True, bypass_cache: bool = False) -> list[MemberInfo]:
        raw = self._get_html(MEMBER_API_URL, referer=LIST_URL, category="html_artist", bypass_cache=bypass_cache)
        data = _parse_jsonp(raw)
        members: list[MemberInfo] = []
        seen: set[str] = set()
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("graduation") or "").upper() == "YES":
                continue
            code = str(item.get("code") or "").strip()
            name_ja = normalize_whitespace(str(item.get("name") or ""))
            if not code or code in ("00", "10001") or not name_ja or code in seen:
                continue
            seen.add(code)
            img_raw = str(item.get("img") or "").strip()
            avatar_url = urljoin(BASE_URL, img_raw) if (fetch_avatars and img_raw) else ""
            raw_bday = str(item.get("birthday") or "").strip().replace("/", "-")
            m_h = re.search(r"(\d+(?:\.\d+)?)", str(item.get("height") or ""))
            h_cm = float(m_h.group(1)) if m_h else 0.0
            blood = str(item.get("blood") or "").strip().replace("型", "")
            bplace = str(item.get("birthplace") or "").strip()
            constell = str(item.get("constellation") or "").strip()
            members.append(
                MemberInfo(
                    site_id=self.site_id,
                    member_id=code,
                    name_ja=name_ja,
                    avatar_url=avatar_url,
                    blog_url=f"{LIST_URL}&ct={code}",
                    is_active=True,
                    birthday=raw_bday,
                    height_cm=h_cm,
                    blood_type=blood,
                    birthplace=bplace,
                    constellation=constell,
                )
            )
        return members

    def _entry_to_summary(self, item: dict[str, Any], forced_member_id: str = "") -> BlogSummary | None:
        post_id = str(item.get("code") or "").strip()
        if not post_id:
            return None
        member_id = forced_member_id or str(item.get("arti_code") or "").strip()
        member_name_ja = normalize_whitespace(str(item.get("name") or ""))
        title = normalize_whitespace(str(item.get("title") or ""))
        published_at = normalize_datetime(str(item.get("date") or ""))
        link_raw = str(item.get("link") or "").strip()
        url = urljoin(BASE_URL, link_raw) if link_raw else f"{BASE_URL}/s/n46/diary/detail/{post_id}?ima=0000&cd=MEMBER"

        text_html = str(item.get("text") or "")
        doc = parse_html(text_html) if text_html else None
        image_urls, body_text, content_blocks = extract_article_content(doc, BASE_URL, _valid_nogi_img)

        cover_raw = str(item.get("img") or "").strip()
        cover_url = urljoin(BASE_URL, cover_raw) if cover_raw else (image_urls[0] if image_urls else "")
        excerpt = normalize_whitespace(body_text)[:120]

        return BlogSummary(
            site_id=self.site_id,
            post_id=post_id,
            url=url,
            title=title,
            published_at=published_at,
            member_name_ja=member_name_ja,
            member_id=member_id,
            cover_url=cover_url,
            excerpt=excerpt,
            image_urls=image_urls,
            body_text=body_text,
            content_blocks=content_blocks,
        )

    def fetch_latest_posts(
        self,
        page: int = 0,
        bypass_cache: bool = False,
        cache_ttl: float | None = None,
    ) -> tuple[list[BlogSummary], list[MemberInfo]]:
        rw = 24
        st = max(0, int(page)) * rw
        url = f"{BLOG_API_URL}?rw={rw}&st={st}&callback=res"
        raw = self._get_html(url, referer=LIST_URL, category="html_list", ttl=cache_ttl, bypass_cache=bypass_cache)
        data = _parse_jsonp(raw)

        summaries: list[BlogSummary] = []
        hints_by_id: dict[str, MemberInfo] = {}
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            s = self._entry_to_summary(item)
            if not s:
                continue
            summaries.append(s)
            if page <= 0 and s.member_id and s.member_id not in hints_by_id and s.member_name_ja:
                hint_time = s.published_at[5:].replace("-", ".") if len(s.published_at) >= 10 else s.published_at
                hints_by_id[s.member_id] = MemberInfo(
                    site_id=self.site_id,
                    member_id=s.member_id,
                    name_ja=s.member_name_ja,
                    latest_update_hint=hint_time,
                    latest_title_hint=s.title,
                    blog_url=f"{LIST_URL}&ct={s.member_id}",
                    is_active=True,
                )
        return summaries, list(hints_by_id.values())

    def fetch_member_posts(
        self,
        member_id: str,
        page: int = 0,
        bypass_cache: bool = False,
    ) -> list[BlogSummary]:
        rw = 12
        st = max(0, int(page)) * rw
        url = f"{BLOG_API_URL}?rw={rw}&st={st}&ct={member_id}&callback=res"
        raw = self._get_html(url, referer=LIST_URL, category="html_member", bypass_cache=bypass_cache)
        data = _parse_jsonp(raw)
        out: list[BlogSummary] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            s = self._entry_to_summary(item, forced_member_id=str(member_id))
            if s:
                out.append(s)
        return out

    def fetch_post_detail(self, post_id: str, url: str = "", bypass_cache: bool = False) -> BlogPost:
        detail_url = url or f"{BASE_URL}/s/n46/diary/detail/{post_id}?ima=0000&cd=MEMBER"
        html = self._get_html(detail_url, referer=LIST_URL, category="html_detail", bypass_cache=bypass_cache)
        doc = parse_html(html)

        title_node = doc.find("h1", class_="bd--hd__ttl") or doc.find("h1")
        title = normalize_whitespace(title_node.get_text()) if title_node else ""

        date_node = doc.find("p", class_="bd--hd__date") or doc.find("time")
        published_at = normalize_datetime(date_node.get_text()) if date_node else ""

        name_node = doc.find("p", class_="bd--prof__name") or doc.find("a", class_="bd--prof__link")
        member_name_ja = normalize_whitespace(name_node.get_text()) if name_node else ""

        member_id = ""
        for a in doc.find_all("a"):
            m_ct = _CT_RE.search(a.attr("href"))
            if m_ct:
                member_id = m_ct.group(1)
                break

        box = doc.find("div", class_="bd--edit") or doc.find("article")
        image_urls, body_text, content_blocks = extract_article_content(box, BASE_URL, _valid_nogi_img)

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
