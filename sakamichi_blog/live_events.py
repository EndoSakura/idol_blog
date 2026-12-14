"""Official Live & Event schedule scraper for Sakurazaka46, Hinatazaka46, Nogizaka46, and Bokuao."""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

from .config import ConfigManager
from .html_dom import parse_html
from .http_client import HttpClient

logger = logging.getLogger(__name__)

_NOGI_LIVE_API = "https://www.nogizaka46.com/s/n46/api/list/live?callback=res"
_NOGI_SCHED_API = "https://www.nogizaka46.com/s/n46/api/list/schedule?callback=res&dy={ym}"
_SAKU_LIVE_URL = "https://sakurazaka46.com/s/s46/diary/live_page/list?ima=0000"
_SAKU_EVENT_URL = "https://sakurazaka46.com/s/s46/diary/event_page/list?ima=0000"
_SAKU_MEDIA_URL = "https://sakurazaka46.com/s/s46/media/list?ima=0000&dy={ym}"
_HINATA_MEDIA_ALL_URL = "https://www.hinatazaka46.com/s/official/media/list?ima=0000&dy={ym}"
_HINATA_EVENT_URL = "https://www.hinatazaka46.com/s/official/diary/event/list?ima=0000"
_BOKUAO_LIVE_URL = "https://bokuao.com/feature/live_archive"
_BOKUAO_SCHED_URL = "https://bokuao.com/schedule/list/"

_DATE_DOT_RE = re.compile(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})(?:\s*[（(]([日月火水木金土])[）)])?")
_DATE_JP_RE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日(?:\s*[（(]([日月火水木金土])[）)])?")
_OPEN_TIME_RE = re.compile(r"開場\s*(\d{1,2}:\d{2})")
_START_TIME_RE = re.compile(r"開演\s*(\d{1,2}:\d{2})")
_TIME_RANGE_RE = re.compile(r"(\d{1,2}:\d{2})\s*[～~\-]")
_AREA_VENUE_RE = re.compile(r"《([^》]+)》\s*(.+)")

_WEEKDAY_JA = ("月", "火", "水", "木", "金", "土", "日")


def _weekday_ja(iso_date: str) -> str:
    try:
        dt = datetime.strptime(iso_date, "%Y-%m-%d")
        return _WEEKDAY_JA[dt.weekday()]
    except Exception:
        return ""


def _add_months(d: date, offset: int) -> str:
    y = d.year + (d.month - 1 + offset) // 12
    m = (d.month - 1 + offset) % 12 + 1
    return f"{y:04d}{m:02d}"


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _normalize_category(raw: str, title: str = "") -> str:
    r = (raw or "").strip().lower()
    t = (title or "").lower()
    if any(k in r for k in ("ライブ", "live")) or any(k in t for k in ("ひなくり", "ツアー", "卒業コンサート", "backs live", "winter concert", "バースデーライブ")):
        return "LIVE"
    if any(k in r for k in ("イベント", "event", "handshake", "ミート", "舞台", "musical")):
        return "EVENT"
    if any(k in r for k in ("テレビ", "tv")):
        return "TV"
    if any(k in r for k in ("ラジオ", "radio")):
        return "RADIO"
    if any(k in r for k in ("雑誌", "書籍", "book", "magazine")):
        return "MAGAZINE"
    if any(k in r for k in ("リリース", "release")):
        return "RELEASE"
    if any(k in r for k in ("誕生", "birthday")):
        return "BIRTHDAY"
    if any(k in r for k in ("web", "配信", "ネット", "mobile", "ファンクラブ")):
        return "WEB"
    return "OTHER"


@dataclass
class LiveEvent:
    event_id: str
    site_id: str
    title: str
    event_date: str  # YYYY-MM-DD
    weekday: str = ""
    open_time: str = ""
    start_time: str = ""
    venue: str = ""
    area: str = ""
    category: str = "LIVE"  # LIVE | EVENT
    url: str = ""
    image_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LiveScheduleFetcher:
    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config

    def fetch_nogizaka(self, months_ahead: int = 1) -> list[LiveEvent]:
        raw = self.http.get_text(_NOGI_LIVE_API, timeout=25.0, bypass_cache=True)
        txt = raw.strip()
        if txt.startswith("res("):
            txt = txt[4:]
        if txt.endswith(");"):
            txt = txt[:-2]
        elif txt.endswith(")"):
            txt = txt[:-1]
        payload = json.loads(txt)
        out: list[LiveEvent] = []
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            title = _clean_text(str(item.get("title") or ""))
            link = str(item.get("link") or "").strip()
            img = str(item.get("img") or "").strip()
            if not title:
                continue
            kouen = item.get("kouen") or []
            if isinstance(kouen, list) and kouen:
                for idx, k in enumerate(kouen):
                    if not isinstance(k, dict):
                        continue
                    edate = str(k.get("date") or "").strip()[:10]
                    if not re.match(r"^20\d{2}-\d{2}-\d{2}$", edate):
                        continue
                    wd = str(k.get("youbi") or "").strip() or _weekday_ja(edate)
                    out.append(
                        LiveEvent(
                            event_id=f"nogizaka46:{code or title[:24]}:{edate}:{idx}",
                            site_id="nogizaka46",
                            title=title,
                            event_date=edate,
                            weekday=wd,
                            open_time=str(k.get("open_time") or "").strip(),
                            start_time=str(k.get("start_time") or "").strip(),
                            venue=_clean_text(str(k.get("place") or "")),
                            area=_clean_text(str(k.get("area") or "")),
                            category="LIVE",
                            url=link,
                            image_url=img,
                        )
                    )

        # Secondary schedules (TV, Radio, Magazine, Release, Birthday, Web)
        today = date.today()
        for off in range(0, max(1, months_ahead + 1)):
            ym = _add_months(today, off)
            try:
                s_raw = self.http.get_text(_NOGI_SCHED_API.format(ym=ym), timeout=20.0, bypass_cache=True).strip()
                if s_raw.startswith("res("):
                    s_raw = s_raw[4:]
                if s_raw.endswith(");"):
                    s_raw = s_raw[:-2]
                elif s_raw.endswith(")"):
                    s_raw = s_raw[:-1]
                s_payload = json.loads(s_raw)
                for item in s_payload.get("data") or []:
                    if not isinstance(item, dict):
                        continue
                    cate_raw = str(item.get("cate") or "").strip()
                    if cate_raw.lower() == "live":
                        continue  # Already covered with full venue/kouen from /api/list/live
                    edate = str(item.get("date") or "").strip().replace("/", "-")[:10]
                    if not re.match(r"^20\d{2}-\d{2}-\d{2}$", edate):
                        continue
                    title = _clean_text(str(item.get("title") or ""))
                    if not title:
                        continue
                    cat = _normalize_category(cate_raw, title)
                    if cat == "BIRTHDAY":
                        title = f"{title} 生日"
                    code = str(item.get("code") or title[:20]).strip()
                    out.append(
                        LiveEvent(
                            event_id=f"nogizaka46:sched:{code}:{edate}",
                            site_id="nogizaka46",
                            title=title,
                            event_date=edate,
                            weekday=_weekday_ja(edate),
                            start_time=str(item.get("start_time") or "").strip(),
                            category=cat,
                            url=str(item.get("link") or "").strip(),
                        )
                    )
            except Exception as exc:
                logger.debug("Nogizaka schedule %s skipped: %s", ym, exc)
        return out

    def fetch_sakurazaka(self) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        # 1. LIVE page
        html = self.http.get_text(_SAKU_LIVE_URL, timeout=20.0, bypass_cache=True)
        doc = parse_html(html)
        for li in doc.find_all("li", class_="box"):
            a = li.find("a")
            href = urljoin("https://sakurazaka46.com", a.attr("href")) if a else ""
            h3 = li.find("h3", class_="title")
            title = _clean_text(h3.get_text(" ", strip=True)) if h3 else ""
            if not title:
                continue
            img_el = li.find("img")
            img_src = urljoin("https://sakurazaka46.com", img_el.attr("src")) if img_el and img_el.attr("src") else ""
            if img_src.endswith(".svg"):
                img_src = ""
            h4s = li.find_all("h4", class_="txt")
            lines: list[str] = []
            for h4 in h4s:
                raw_h4 = h4.get_text("\n", strip=True, preserve_br=True)
                lines.extend(raw_h4.splitlines())
            cur_area = ""
            cur_venue = ""
            pending_indices: list[int] = []
            for idx, raw_ln in enumerate(lines):
                ln = _clean_text(raw_ln)
                if not ln:
                    continue
                m_av = _AREA_VENUE_RE.search(ln)
                if m_av:
                    cur_area = _clean_text(m_av.group(1))
                    cur_venue = _clean_text(m_av.group(2))
                    continue
                if ln.startswith(("＠", "@")):
                    v_txt = _clean_text(ln.lstrip("＠@").strip())
                    if v_txt:
                        cur_venue = v_txt
                        for pi in pending_indices:
                            if not out[pi].venue:
                                out[pi].venue = cur_venue
                        pending_indices.clear()
                    continue
                m_dt = _DATE_DOT_RE.search(ln) or _DATE_JP_RE.search(ln)
                if m_dt:
                    y, mo, da = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
                    edate = f"{y:04d}-{mo:02d}-{da:02d}"
                    wd = (m_dt.group(4) or "") or _weekday_ja(edate)
                    m_op = _OPEN_TIME_RE.search(ln)
                    m_st = _START_TIME_RE.search(ln)
                    pending_indices.append(len(out))
                    out.append(
                        LiveEvent(
                            event_id=f"sakurazaka46:live:{edate}:{title[:20]}:{idx}",
                            site_id="sakurazaka46",
                            title=title,
                            event_date=edate,
                            weekday=wd,
                            open_time=m_op.group(1) if m_op else "",
                            start_time=m_st.group(1) if m_st else "",
                            venue=cur_venue,
                            area=cur_area,
                            category="LIVE",
                            url=href,
                            image_url=img_src,
                        )
                    )

        # 2. Meet & Greet / Event page
        try:
            ev_html = self.http.get_text(_SAKU_EVENT_URL, timeout=20.0, bypass_cache=True)
            ev_doc = parse_html(ev_html)
            for li in ev_doc.find_all("li", class_="box"):
                a = li.find("a")
                href = urljoin("https://sakurazaka46.com", a.attr("href")) if a else ""
                h3 = li.find("h3", class_="title")
                title = _clean_text(h3.get_text(" ", strip=True)) if h3 else ""
                h4 = li.find("h4", class_="txt")
                txt = _clean_text(h4.get_text(" ", strip=True)) if h4 else ""
                if not title:
                    continue
                for idx, m_dt in enumerate(_DATE_DOT_RE.finditer(txt)):
                    y, mo, da = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
                    edate = f"{y:04d}-{mo:02d}-{da:02d}"
                    wd = (m_dt.group(4) or "") or _weekday_ja(edate)
                    out.append(
                        LiveEvent(
                            event_id=f"sakurazaka46:ev:{edate}:{title[:20]}:{idx}",
                            site_id="sakurazaka46",
                            title=title,
                            event_date=edate,
                            weekday=wd,
                            venue="オンライン / リアル会場" if "オンライン" in txt else "",
                            category="EVENT",
                            url=href,
                        )
                    )
        except Exception as exc:
            logger.debug("Sakurazaka event_page parse skipped: %s", exc)

        # 3. Secondary schedules (TV, Radio, Magazine, Release, Birthday, Web)
        today = date.today()
        for off in range(0, 2):
            ym = _add_months(today, off)
            y_int, m_int = int(ym[:4]), int(ym[4:6])
            m_url = _SAKU_MEDIA_URL.format(ym=ym)
            try:
                m_html = self.http.get_text(m_url, timeout=20.0, bypass_cache=True)
                m_doc = parse_html(m_html)
                for idx, li in enumerate(m_doc.find_all("li", class_="box")):
                    t_el = li.find("p", class_="type")
                    txt_el = li.find("p", class_="txt")
                    if not t_el or not txt_el:
                        continue
                    a_modal = li.find("a", class_="js-schedule-detail-modal")
                    href_m = a_modal.attr("href") if a_modal else ""
                    m_day = re.search(r"_(\d{2})$", href_m)
                    if not m_day:
                        continue
                    d_int = int(m_day.group(1))
                    edate = f"{y_int:04d}-{m_int:02d}-{d_int:02d}"
                    raw_type = _clean_text(t_el.get_text())
                    times_el = txt_el.find("span", class_="times")
                    time_str = _clean_text(times_el.get_text()) if times_el else ""
                    full_txt = _clean_text(txt_el.get_text(" ", strip=True))
                    title = full_txt.removeprefix(time_str).strip() if time_str else full_txt
                    if not title:
                        continue
                    m_t = _TIME_RANGE_RE.search(time_str)
                    cat = _normalize_category(raw_type, title)
                    if cat == "LIVE":
                        continue  # Already captured from live_page with full venue/times
                    out.append(
                        LiveEvent(
                            event_id=f"sakurazaka46:media:{edate}:{href_m or idx}",
                            site_id="sakurazaka46",
                            title=title,
                            event_date=edate,
                            weekday=_weekday_ja(edate),
                            start_time=m_t.group(1) if m_t else "",
                            category=cat,
                            url=m_url,
                        )
                    )
            except Exception as exc:
                logger.debug("Sakurazaka media/list %s skipped: %s", ym, exc)
        return out

    def fetch_hinatazaka(self, months_ahead: int = 3) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        today = date.today()
        # 1. Official schedule (all categories: LIVE, EVENT, TV, RADIO, MAGAZINE, WEB, RELEASE, BIRTHDAY)
        for off in range(0, max(1, months_ahead + 1)):
            ym = _add_months(today, off)
            y_int, m_int = int(ym[:4]), int(ym[4:6])
            url = _HINATA_MEDIA_ALL_URL.format(ym=ym)
            try:
                html = self.http.get_text(url, timeout=20.0, bypass_cache=True)
            except Exception as exc:
                logger.debug("Hinatazaka schedule %s failed: %s", ym, exc)
                continue
            doc = parse_html(html)
            for grp in doc.find_all("div", class_="p-schedule__list-group"):
                date_box = grp.find("div", class_="c-schedule__date--list")
                day_span = date_box.find("span") if date_box else None
                day_txt = _clean_text(day_span.get_text()) if day_span else ""
                if not day_txt.isdigit():
                    continue
                d_int = int(day_txt)
                edate = f"{y_int:04d}-{m_int:02d}-{d_int:02d}"
                wd_b = date_box.find("b") if date_box else None
                wd = _clean_text(wd_b.get_text()) if wd_b else _weekday_ja(edate)
                for idx, item in enumerate(grp.find_all("li", class_="p-schedule__item")):
                    a = item.find("a")
                    href = urljoin("https://www.hinatazaka46.com", a.attr("href")) if a else url
                    cat_el = item.find("div", class_="c-schedule__category")
                    cat_txt = _clean_text(cat_el.get_text()) if cat_el else ""
                    time_el = item.find("div", class_="c-schedule__time--list")
                    time_txt = _clean_text(time_el.get_text()) if time_el else ""
                    m_t = _TIME_RANGE_RE.search(time_txt)
                    start_t = m_t.group(1) if m_t else ""
                    p_txt = item.find("p", class_="c-schedule__text")
                    title = _clean_text(p_txt.get_text(" ", strip=True)) if p_txt else ""
                    if not title:
                        continue
                    cat = _normalize_category(cat_txt, title)
                    venue_guess = ""
                    for kv in ("京都パルスプラザ", "幕張メッセ", "ポートメッセなごや", "東京ビッグサイト", "パシフィコ横浜", "神戸ワールド記念ホール", "東京ドーム", "横浜アリーナ", "有明アリーナ", "日本武道館", "オンライン"):
                        if kv in title:
                            venue_guess = kv
                            break
                    out.append(
                        LiveEvent(
                            event_id=f"hinatazaka46:sched:{edate}:{title[:20]}:{idx}",
                            site_id="hinatazaka46",
                            title=title,
                            event_date=edate,
                            weekday=wd,
                            start_time=start_t,
                            venue=venue_guess,
                            category=cat,
                            url=href,
                        )
                    )

        # Enrich Hinatazaka46 primary LIVE/EVENT venues from cached detail pages
        detail_cache: dict[str, dict[str, tuple[str, str]]] = {}
        for ev in out:
            if ev.category not in ("LIVE", "EVENT") or ev.venue or "/media/detail/" not in ev.url:
                continue
            if ev.url not in detail_cache:
                date_venue: dict[str, tuple[str, str]] = {}
                try:
                    d_html = self.http.get_text(ev.url, timeout=15.0, cache_category="html_detail")
                    d_doc = parse_html(d_html)
                    main_el = d_doc.find(class_="l-main") or d_doc
                    d_lines = main_el.get_text("\n", strip=True, preserve_br=True).splitlines()
                    cur_area_h = ""
                    cur_venue_h = ""
                    for raw_l in d_lines:
                        l_txt = _clean_text(raw_l)
                        if not l_txt:
                            continue
                        m_perf = re.match(r"^[＜<]([^＞>]+公演)[＞>]\s*(.+)$", l_txt)
                        if m_perf:
                            cur_area_h = m_perf.group(1).replace("公演", "").strip()
                            cur_venue_h = _clean_text(m_perf.group(2))
                            continue
                        if l_txt.startswith(("【会場】", "会場：", "会場:")):
                            cur_venue_h = _clean_text(re.sub(r"^(?:【会場】|会場[：:])\s*", "", l_txt))
                            continue
                        m_md_jp = re.search(r"(\d{1,2})月(\d{1,2})日", l_txt)
                        if m_md_jp and cur_venue_h:
                            mm_h, dd_h = int(m_md_jp.group(1)), int(m_md_jp.group(2))
                            date_venue[f"{mm_h:02d}-{dd_h:02d}"] = (cur_area_h, cur_venue_h)
                        if cur_venue_h and "__default__" not in date_venue:
                            date_venue["__default__"] = (cur_area_h, cur_venue_h)
                except Exception:
                    pass
                detail_cache[ev.url] = date_venue
            dv_map = detail_cache.get(ev.url) or {}
            mm_dd = ev.event_date[5:10]
            hit = dv_map.get(mm_dd) or dv_map.get("__default__")
            if hit:
                ev.area = ev.area or hit[0]
                ev.venue = hit[1]

        # 2. Meet & Greet / Event list
        try:
            ev_html = self.http.get_text(_HINATA_EVENT_URL, timeout=20.0, bypass_cache=True)
            ev_doc = parse_html(ev_html)
            for idx, box in enumerate(ev_doc.find_all("li", class_="p-event__item") or ev_doc.find_all("div", class_="p-event__box")):
                txt = _clean_text(box.get_text(" ", strip=True))
                m_dt = _DATE_JP_RE.search(txt) or _DATE_DOT_RE.search(txt)
                if not m_dt:
                    continue
                y, mo, da = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
                edate = f"{y:04d}-{mo:02d}-{da:02d}"
                wd = (m_dt.group(4) or "") or _weekday_ja(edate)
                a = box.find("a")
                href = urljoin("https://www.hinatazaka46.com", a.attr("href")) if a else _HINATA_EVENT_URL
                title = txt
                out.append(
                    LiveEvent(
                        event_id=f"hinatazaka46:ev:{edate}:{idx}",
                        site_id="hinatazaka46",
                        title=title[:80],
                        event_date=edate,
                        weekday=wd,
                        venue="オンライン" if "オンライン" in txt else "",
                        category="EVENT",
                        url=href,
                    )
                )
        except Exception as exc:
            logger.debug("Hinatazaka event list skipped: %s", exc)
        return out

    def fetch_bokuao(self) -> list[LiveEvent]:
        out: list[LiveEvent] = []
        html = self.http.get_text(_BOKUAO_LIVE_URL, timeout=20.0, bypass_cache=True)
        doc = parse_html(html)
        for idx, li in enumerate(doc.find_all("li")):
            date_p = li.find("p", class_="liveDate")
            tit_p = li.find("p", class_="liveTit")
            if not date_p or not tit_p:
                continue
            raw_date = _clean_text(date_p.get_text())
            title = _clean_text(tit_p.get_text(" ", strip=True))
            m_dt = _DATE_DOT_RE.search(raw_date)
            if not m_dt or not title:
                continue
            y, mo, da = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
            edate = f"{y:04d}-{mo:02d}-{da:02d}"
            a = li.find("a")
            href = urljoin("https://bokuao.com", a.attr("href")) if a and a.attr("href") else _BOKUAO_LIVE_URL
            img_el = li.find("img")
            img_src = urljoin("https://bokuao.com", img_el.attr("src")) if img_el and img_el.attr("src") else ""
            area_b = ""
            venue_b = ""
            if href and "/feature/" in href:
                try:
                    f_html = self.http.get_text(href, timeout=15.0, cache_category="html_detail")
                    m_loc = re.search(r'<span class="tag">\s*([^<]+?)\s*</span>\s*<a[^>]*>\s*([^<]+?)<', f_html)
                    if m_loc:
                        area_b = _clean_text(m_loc.group(1))
                        venue_b = _clean_text(m_loc.group(2))
                except Exception:
                    pass
            out.append(
                LiveEvent(
                    event_id=f"bokuao:live:{edate}:{title[:20]}:{idx}",
                    site_id="bokuao",
                    title=title,
                    event_date=edate,
                    weekday=_weekday_ja(edate),
                    venue=venue_b,
                    area=area_b,
                    category="LIVE",
                    url=href,
                    image_url=img_src,
                )
            )

        # 2. Monthly schedule list (LIVE/EVENT, TV, RADIO, MAGAZINE, WEB)
        try:
            s_html = self.http.get_text(_BOKUAO_SCHED_URL, timeout=20.0, bypass_cache=True)
            s_doc = parse_html(s_html)
            cur_ym = date.today().strftime("%Y-%m")
            m_ym = re.search(r"(\d{2})\s*<[^>]*>\s*(20\d{2})", s_html)
            if m_ym:
                cur_ym = f"{m_ym.group(2)}-{int(m_ym.group(1)):02d}"
            cur_y = int(cur_ym[:4])
            for idx, li in enumerate(s_doc.find_all("li")):
                date_el = li.find("p", class_="date")
                if not date_el:
                    continue
                md_strong = date_el.find("strong")
                md_txt = _clean_text(md_strong.get_text()) if md_strong else ""
                m_md = re.match(r"^(\d{1,2})\.(\d{1,2})$", md_txt)
                if not m_md:
                    continue
                edate = f"{cur_y:04d}-{int(m_md.group(1)):02d}-{int(m_md.group(2)):02d}"
                for sub_idx, box in enumerate(li.find_all("div", class_="list__txt")):
                    a = box.find("a")
                    href = urljoin("https://bokuao.com", a.attr("href")) if a and a.attr("href") else _BOKUAO_SCHED_URL
                    cat_p = box.find("p", class_="category")
                    tit_p2 = box.find("p", class_="tit")
                    raw_cat = _clean_text(cat_p.get_text()) if cat_p else ""
                    title2 = _clean_text(tit_p2.get_text(" ", strip=True)) if tit_p2 else ""
                    if not title2:
                        continue
                    cat = _normalize_category(raw_cat, title2)
                    out.append(
                        LiveEvent(
                            event_id=f"bokuao:sched:{edate}:{idx}:{sub_idx}",
                            site_id="bokuao",
                            title=title2,
                            event_date=edate,
                            weekday=_weekday_ja(edate),
                            category=cat,
                            url=href,
                        )
                    )
        except Exception as exc:
            logger.debug("Bokuao schedule/list skipped: %s", exc)
        return out

    def fetch_all(self, site_id: str | None = None) -> tuple[list[LiveEvent], list[str]]:
        fetchers = {
            "sakurazaka46": self.fetch_sakurazaka,
            "hinatazaka46": self.fetch_hinatazaka,
            "nogizaka46": self.fetch_nogizaka,
            "bokuao": self.fetch_bokuao,
        }
        targets = {site_id: fetchers[site_id]} if (site_id and site_id in fetchers) else fetchers
        all_events: list[LiveEvent] = []
        errors: list[str] = []

        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            futs = {sid: pool.submit(fn) for sid, fn in targets.items()}
            for sid, fut in futs.items():
                try:
                    all_events.extend(fut.result())
                except Exception as exc:
                    errors.append(f"{sid}: {exc}")
                    logger.warning("LiveScheduleFetcher(%s) failed: %s", sid, exc)

        # Deduplicate by (site_id, event_date, title)
        dedup: dict[tuple[str, str, str], LiveEvent] = {}
        for ev in all_events:
            key = (ev.site_id, ev.event_date, ev.title)
            if key not in dedup:
                dedup[key] = ev
        res = sorted(dedup.values(), key=lambda x: (x.event_date, x.start_time or "99:99", x.site_id, x.title))
        return res, errors
