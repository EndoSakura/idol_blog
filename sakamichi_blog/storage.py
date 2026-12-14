"""SQLite persistence layer for members, posts, images, and notification events."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DEFAULT_DATA_DIR
from .models import BlogPost, BlogSummary, IgImageItem, IgPost, ImageItem, MemberInfo, XImageItem, XPost

_FULL_DT_RE = re.compile(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?:[T\s]+(\d{1,2}):(\d{2}))?")
_SHORT_HINT_RE = re.compile(r"(\d{1,2})[./-](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?")

_SQL_POST_SORT_EXPR = """
CASE
    WHEN length(published_at) = 10 THEN published_at || ' ' || CASE
        WHEN substr(COALESCE(first_seen_at, ''), 1, 10) = published_at AND length(first_seen_at) >= 16
        THEN substr(first_seen_at, 12, 5)
        ELSE '12:00'
    END
    WHEN COALESCE(published_at, '') = '' THEN substr(COALESCE(first_seen_at, ''), 1, 16)
    ELSE replace(replace(published_at, '/', '-'), '.', '-')
END
"""

_SQL_JOINED_POST_SORT_EXPR = """
CASE
    WHEN length(p.published_at) = 10 THEN p.published_at || ' ' || CASE
        WHEN substr(COALESCE(p.first_seen_at, ''), 1, 10) = p.published_at AND length(p.first_seen_at) >= 16
        THEN substr(p.first_seen_at, 12, 5)
        ELSE '12:00'
    END
    WHEN COALESCE(p.published_at, '') = '' THEN substr(COALESCE(p.first_seen_at, ''), 1, 16)
    ELSE replace(replace(p.published_at, '/', '-'), '.', '-')
END
"""


def normalize_sort_time(raw: str, *, fallback: str = "", shift_hours: int = 0) -> str:
    """
    Normalize heterogeneous publish timestamps ('YYYY-MM-DD HH:MM', 'YYYY-MM-DD', 'YYYY/M/D H:M')
    into canonical 'YYYY-MM-DD HH:MM' for consistent cross-group & cross-platform sorting.
    """
    s = (raw or "").strip()
    if not s:
        s = (fallback or "").strip()
    if not s:
        return ""
    m = _FULL_DT_RE.search(s)
    if not m:
        return s[:16]
    y, mo, d, hh, mm = m.groups()
    if hh is None or mm is None:
        # Date-only string (e.g. Bokuao '2026-11-25'): use fallback time if seen on same date, else 12:00
        fb = (fallback or "").strip()
        base = f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
        if len(fb) >= 16 and fb[:10] == base:
            hh, mm = fb[11:13], fb[14:16]
            shift_hours = 0  # first_seen_at is already local UTC+8
        else:
            hh, mm = "12", "00"
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh), int(mm))
        if shift_hours:
            dt = dt + timedelta(hours=shift_hours)
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"


def parse_member_update_hint(hint: str, *, shift_hours: int = -1) -> str:
    """Parse member dropdown hints like '11.26 18:32' or '2026-11-26 18:32' into 'YYYY-MM-DD HH:MM'."""
    s = (hint or "").strip()
    if not s:
        return ""
    if _FULL_DT_RE.search(s):
        return normalize_sort_time(s, shift_hours=shift_hours)
    m = _SHORT_HINT_RE.search(s)
    if not m:
        return ""
    mo, d, hh, mm = m.groups()
    now = datetime.now()
    year = now.year
    try:
        dt = datetime(year, int(mo), int(d), int(hh or 12), int(mm or 0))
        if dt > now + timedelta(days=3):
            dt = datetime(year - 1, int(mo), int(d), int(hh or 12), int(mm or 0))
        if shift_hours and hh is not None:
            dt = dt + timedelta(hours=shift_hours)
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


class Storage:
    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else (DEFAULT_DATA_DIR / "sakamichi_blog.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._stats_cache: dict[str, int] | None = None
        self._stats_cache_ts: float = 0.0
        self._init_schema()

    def _invalidate_stats(self) -> None:
        self._stats_cache = None

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                PRAGMA temp_store=MEMORY;
                PRAGMA cache_size=-16000;
                PRAGMA mmap_size=67108864;

                CREATE TABLE IF NOT EXISTS members (
                    site_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    name_ja TEXT NOT NULL,
                    name_zh TEXT DEFAULT '',
                    avatar_url TEXT DEFAULT '',
                    latest_update_hint TEXT DEFAULT '',
                    latest_title_hint TEXT DEFAULT '',
                    blog_url TEXT DEFAULT '',
                    is_active INTEGER DEFAULT 1,
                    updated_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, member_id)
                );

                CREATE TABLE IF NOT EXISTS posts (
                    site_id TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    member_id TEXT DEFAULT '',
                    member_name_ja TEXT DEFAULT '',
                    member_name_zh TEXT DEFAULT '',
                    cover_url TEXT DEFAULT '',
                    excerpt TEXT DEFAULT '',
                    body_text TEXT DEFAULT '',
                    image_urls_json TEXT DEFAULT '[]',
                    image_count INTEGER DEFAULT 0,
                    downloaded_count INTEGER DEFAULT 0,
                    saved_dir TEXT DEFAULT '',
                    first_seen_at TEXT DEFAULT '',
                    detail_fetched INTEGER DEFAULT 0,
                    PRIMARY KEY (site_id, post_id)
                );

                CREATE INDEX IF NOT EXISTS idx_posts_pub
                    ON posts (published_at DESC, post_id DESC);
                CREATE INDEX IF NOT EXISTS idx_posts_member
                    ON posts (site_id, member_id, published_at DESC);

                CREATE TABLE IF NOT EXISTS images (
                    site_id TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    local_path TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    downloaded INTEGER DEFAULT 0,
                    error TEXT DEFAULT '',
                    downloaded_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, post_id, idx)
                );

                CREATE INDEX IF NOT EXISTS idx_images_url
                    ON images (url);

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    member_id TEXT DEFAULT '',
                    member_name_zh TEXT DEFAULT '',
                    member_name_ja TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    image_count INTEGER DEFAULT 0,
                    saved_dir TEXT DEFAULT '',
                    url TEXT DEFAULT '',
                    channels_json TEXT DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS meta_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tiktok_videos (
                    site_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    handle TEXT DEFAULT '',
                    video_url TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    hashtags_json TEXT DEFAULT '[]',
                    views_text TEXT DEFAULT '',
                    channel_name TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    cover_url TEXT DEFAULT '',
                    cover_local_path TEXT DEFAULT '',
                    fallback_dl_url TEXT DEFAULT '',
                    matched_member_keys_json TEXT DEFAULT '[]',
                    matched_member_names_json TEXT DEFAULT '[]',
                    hd_local_path TEXT DEFAULT '',
                    hd_filename TEXT DEFAULT '',
                    hd_size_bytes INTEGER DEFAULT 0,
                    quality_label TEXT DEFAULT '',
                    downloaded INTEGER DEFAULT 0,
                    saved_dir TEXT DEFAULT '',
                    updated_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, video_id)
                );

                CREATE INDEX IF NOT EXISTS idx_tiktok_pub
                    ON tiktok_videos (published_at DESC, video_id DESC);

                CREATE TABLE IF NOT EXISTS youtube_videos (
                    site_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    channel_key TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    channel_name TEXT DEFAULT '',
                    video_url TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    title_zh TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    thumbnail_url TEXT DEFAULT '',
                    matched_member_keys_json TEXT DEFAULT '[]',
                    matched_member_names_json TEXT DEFAULT '[]',
                    updated_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, video_id)
                );

                CREATE INDEX IF NOT EXISTS idx_youtube_pub
                    ON youtube_videos (published_at DESC, video_id DESC);

                CREATE TABLE IF NOT EXISTS ig_posts (
                    site_id TEXT NOT NULL,
                    shortcode TEXT NOT NULL,
                    handle TEXT NOT NULL,
                    url TEXT NOT NULL,
                    post_type TEXT DEFAULT 'image',
                    caption TEXT DEFAULT '',
                    caption_zh TEXT DEFAULT '',
                    translated_blocks_json TEXT DEFAULT '[]',
                    translated_engine TEXT DEFAULT '',
                    translated_at TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    member_id TEXT DEFAULT '',
                    member_name_ja TEXT DEFAULT '',
                    member_name_zh TEXT DEFAULT '',
                    cover_url TEXT DEFAULT '',
                    cover_b64 TEXT DEFAULT '',
                    image_urls_json TEXT DEFAULT '[]',
                    image_b64s_json TEXT DEFAULT '[]',
                    video_url TEXT DEFAULT '',
                    video_b64 TEXT DEFAULT '',
                    likes_count INTEGER DEFAULT 0,
                    comments_count INTEGER DEFAULT 0,
                    image_count INTEGER DEFAULT 0,
                    downloaded_count INTEGER DEFAULT 0,
                    saved_dir TEXT DEFAULT '',
                    first_seen_at TEXT DEFAULT '',
                    detail_fetched INTEGER DEFAULT 1,
                    PRIMARY KEY (site_id, shortcode)
                );

                CREATE INDEX IF NOT EXISTS idx_ig_posts_pub
                    ON ig_posts (published_at DESC, shortcode DESC);
                CREATE INDEX IF NOT EXISTS idx_ig_posts_member
                    ON ig_posts (site_id, member_id, published_at DESC);
                CREATE INDEX IF NOT EXISTS idx_ig_posts_handle
                    ON ig_posts (handle, published_at DESC);

                CREATE TABLE IF NOT EXISTS ig_images (
                    site_id TEXT NOT NULL,
                    shortcode TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    b64_url TEXT DEFAULT '',
                    is_video INTEGER DEFAULT 0,
                    local_path TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    downloaded INTEGER DEFAULT 0,
                    error TEXT DEFAULT '',
                    downloaded_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, shortcode, idx)
                );

                CREATE INDEX IF NOT EXISTS idx_ig_images_url
                    ON ig_images (url);

                CREATE TABLE IF NOT EXISTS x_posts (
                    site_id TEXT NOT NULL,
                    tweet_id TEXT NOT NULL,
                    handle TEXT NOT NULL,
                    url TEXT NOT NULL,
                    author_name TEXT DEFAULT '',
                    author_avatar TEXT DEFAULT '',
                    source_type TEXT DEFAULT 'tag',
                    source_key TEXT DEFAULT '',
                    source_label TEXT DEFAULT '',
                    source_thread_title TEXT DEFAULT '',
                    source_thread_url TEXT DEFAULT '',
                    text TEXT DEFAULT '',
                    text_zh TEXT DEFAULT '',
                    translated_blocks_json TEXT DEFAULT '[]',
                    translated_engine TEXT DEFAULT '',
                    translated_at TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    hashtags_json TEXT DEFAULT '[]',
                    matched_member_keys_json TEXT DEFAULT '[]',
                    matched_member_names_json TEXT DEFAULT '[]',
                    image_urls_json TEXT DEFAULT '[]',
                    image_count INTEGER DEFAULT 0,
                    has_video INTEGER DEFAULT 0,
                    video_url TEXT DEFAULT '',
                    likes_count INTEGER DEFAULT 0,
                    retweets_count INTEGER DEFAULT 0,
                    downloaded_count INTEGER DEFAULT 0,
                    saved_dir TEXT DEFAULT '',
                    first_seen_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, tweet_id)
                );

                CREATE INDEX IF NOT EXISTS idx_x_posts_pub
                    ON x_posts (published_at DESC, tweet_id DESC);

                CREATE TABLE IF NOT EXISTS x_images (
                    site_id TEXT NOT NULL,
                    tweet_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    local_path TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    downloaded INTEGER DEFAULT 0,
                    error TEXT DEFAULT '',
                    downloaded_at TEXT DEFAULT '',
                    PRIMARY KEY (site_id, tweet_id, idx)
                );

                CREATE TABLE IF NOT EXISTS hinata_messages (
                    msg_id INTEGER PRIMARY KEY,
                    group_id INTEGER NOT NULL,
                    member_id INTEGER NOT NULL,
                    msg_type TEXT NOT NULL DEFAULT 'text',
                    text TEXT DEFAULT '',
                    file_url TEXT DEFAULT '',
                    thumbnail_url TEXT DEFAULT '',
                    local_file_path TEXT DEFAULT '',
                    local_thumb_path TEXT DEFAULT '',
                    file_downloaded INTEGER DEFAULT 0,
                    published_at TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS live_events (
                    event_id TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    weekday TEXT DEFAULT '',
                    open_time TEXT DEFAULT '',
                    start_time TEXT DEFAULT '',
                    venue TEXT DEFAULT '',
                    area TEXT DEFAULT '',
                    category TEXT DEFAULT 'LIVE',
                    url TEXT DEFAULT '',
                    image_url TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_live_events_date
                    ON live_events (event_date ASC, site_id);

                CREATE INDEX IF NOT EXISTS idx_images_dl
                    ON images (downloaded, site_id, post_id, idx);
                CREATE INDEX IF NOT EXISTS idx_ig_images_dl
                    ON ig_images (downloaded, site_id, shortcode, idx);
                CREATE INDEX IF NOT EXISTS idx_x_images_post
                    ON x_images (site_id, tweet_id, idx);
                CREATE INDEX IF NOT EXISTS idx_posts_site_dl
                    ON posts (site_id, downloaded_count);
                CREATE INDEX IF NOT EXISTS idx_ig_posts_site_dl
                    ON ig_posts (site_id, downloaded_count);
                """
            )
            # Safe idempotent migrations for existing SQLite databases
            existing_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(posts)").fetchall()
            }
            for col_name, col_def in (
                ("content_blocks_json", "TEXT DEFAULT '[]'"),
                ("title_zh", "TEXT DEFAULT ''"),
                ("body_zh", "TEXT DEFAULT ''"),
                ("translated_blocks_json", "TEXT DEFAULT '[]'"),
                ("translated_engine", "TEXT DEFAULT ''"),
                ("translated_at", "TEXT DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE posts ADD COLUMN {col_name} {col_def}")
            member_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(members)").fetchall()
            }
            if "instagram_handle" not in member_cols:
                self._conn.execute("ALTER TABLE members ADD COLUMN instagram_handle TEXT DEFAULT ''")
            for col_name, col_def in (
                ("birthday", "TEXT DEFAULT ''"),
                ("height_cm", "REAL DEFAULT 0"),
                ("blood_type", "TEXT DEFAULT ''"),
                ("birthplace", "TEXT DEFAULT ''"),
                ("constellation", "TEXT DEFAULT ''"),
            ):
                if col_name not in member_cols:
                    self._conn.execute(f"ALTER TABLE members ADD COLUMN {col_name} {col_def}")

            hm_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(hinata_messages)").fetchall()
            }
            if "text_zh" not in hm_cols:
                self._conn.execute("ALTER TABLE hinata_messages ADD COLUMN text_zh TEXT DEFAULT ''")

            ig_post_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(ig_posts)").fetchall()
            }
            for col_name, col_def in (
                ("video_local_path", "TEXT DEFAULT ''"),
                ("video_filename", "TEXT DEFAULT ''"),
                ("video_size_bytes", "INTEGER DEFAULT 0"),
                ("video_downloaded", "INTEGER DEFAULT 0"),
                ("video_count", "INTEGER DEFAULT 0"),
            ):
                if col_name not in ig_post_cols:
                    self._conn.execute(f"ALTER TABLE ig_posts ADD COLUMN {col_name} {col_def}")

            ig_img_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(ig_images)").fetchall()
            }
            for col_name, col_def in (
                ("video_url", "TEXT DEFAULT ''"),
                ("video_b64", "TEXT DEFAULT ''"),
                ("video_local_path", "TEXT DEFAULT ''"),
                ("video_filename", "TEXT DEFAULT ''"),
                ("video_size_bytes", "INTEGER DEFAULT 0"),
                ("video_downloaded", "INTEGER DEFAULT 0"),
            ):
                if col_name not in ig_img_cols:
                    self._conn.execute(f"ALTER TABLE ig_images ADD COLUMN {col_name} {col_def}")

            # Backfill video_count for existing video IG posts once
            self._conn.execute(
                "UPDATE ig_posts SET video_count = 1 WHERE video_count = 0 AND (post_type = 'video' OR video_url != '' OR video_b64 != '')"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ---- Meta state ----
    def get_state(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta_state WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta_state(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def _load_risk_stats_unlocked(self) -> dict[str, Any]:
        row = self._conn.execute("SELECT value FROM meta_state WHERE key='risk_stats_json'").fetchone()
        base: dict[str, Any] = {
            "total": 0,
            "by_date": {},
            "by_platform": {},
            "by_kind": {},
            "last_at": "",
            "last_platform": "",
            "last_kind": "",
            "last_reason": "",
            "recent": [],
        }
        if not row or not row["value"]:
            return base
        try:
            loaded = json.loads(row["value"])
            if isinstance(loaded, dict):
                base.update(loaded)
        except Exception:
            pass
        return base

    def record_risk_event(self, platform: str, kind: str, detail: str = "") -> None:
        now = self._now()
        today = now[:10]
        plat = (platform or "unknown").strip().lower()
        knd = (kind or "blocked").strip().lower()
        msg = (detail or "").strip()[:200]
        with self._lock:
            stats = self._load_risk_stats_unlocked()
            stats["total"] = int(stats.get("total") or 0) + 1
            by_date = dict(stats.get("by_date") or {})
            by_date[today] = int(by_date.get(today) or 0) + 1
            if len(by_date) > 30:
                for old_k in sorted(by_date.keys())[:-30]:
                    by_date.pop(old_k, None)
            stats["by_date"] = by_date

            by_plat = dict(stats.get("by_platform") or {})
            by_plat[plat] = int(by_plat.get(plat) or 0) + 1
            stats["by_platform"] = by_plat

            by_kind = dict(stats.get("by_kind") or {})
            by_kind[knd] = int(by_kind.get(knd) or 0) + 1
            stats["by_kind"] = by_kind

            stats["last_at"] = now
            stats["last_platform"] = plat
            stats["last_kind"] = knd
            stats["last_reason"] = msg

            recent = list(stats.get("recent") or [])
            recent.insert(0, {"at": now, "platform": plat, "kind": knd, "detail": msg})
            stats["recent"] = recent[:20]

            self._conn.execute(
                "INSERT INTO meta_state(key, value) VALUES('risk_stats_json', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(stats, ensure_ascii=False),),
            )
            self._conn.commit()

    def get_risk_stats(self) -> dict[str, Any]:
        today = self._now()[:10]
        with self._lock:
            stats = self._load_risk_stats_unlocked()
        by_date = stats.get("by_date") or {}
        return {
            "total": int(stats.get("total") or 0),
            "today": int(by_date.get(today) or 0),
            "today_date": today,
            "by_platform": dict(stats.get("by_platform") or {}),
            "by_kind": dict(stats.get("by_kind") or {}),
            "last_at": str(stats.get("last_at") or ""),
            "last_platform": str(stats.get("last_platform") or ""),
            "last_kind": str(stats.get("last_kind") or ""),
            "last_reason": str(stats.get("last_reason") or ""),
            "recent": list(stats.get("recent") or []),
        }

    def reset_risk_stats(self) -> dict[str, Any]:
        with self._lock:
            self._conn.execute("DELETE FROM meta_state WHERE key='risk_stats_json'")
            self._conn.commit()
        return self.get_risk_stats()

    # ---- Live & Event Schedule ----
    def replace_live_events(self, events: list[Any], site_id: str | None = None) -> int:
        now = self._now()
        with self._lock:
            if site_id:
                self._conn.execute("DELETE FROM live_events WHERE site_id=?", (site_id,))
            else:
                # Only clear sites that actually produced events in this sync
                synced_sites = {str(getattr(e, "site_id", "") or e.get("site_id", "")) for e in events}
                for sid in synced_sites:
                    if sid:
                        self._conn.execute("DELETE FROM live_events WHERE site_id=?", (sid,))
            for ev in events:
                d = ev.to_dict() if hasattr(ev, "to_dict") else dict(ev)
                self._conn.execute(
                    """
                    INSERT INTO live_events(
                        event_id, site_id, title, event_date, weekday,
                        open_time, start_time, venue, area, category, url, image_url, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_id) DO UPDATE SET
                        title=excluded.title,
                        event_date=excluded.event_date,
                        weekday=excluded.weekday,
                        open_time=excluded.open_time,
                        start_time=excluded.start_time,
                        venue=excluded.venue,
                        area=excluded.area,
                        category=excluded.category,
                        url=excluded.url,
                        image_url=excluded.image_url,
                        updated_at=excluded.updated_at
                    """,
                    (
                        d["event_id"],
                        d["site_id"],
                        d["title"],
                        d["event_date"],
                        d.get("weekday", ""),
                        d.get("open_time", ""),
                        d.get("start_time", ""),
                        d.get("venue", ""),
                        d.get("area", ""),
                        d.get("category", "LIVE"),
                        d.get("url", ""),
                        d.get("image_url", ""),
                        now,
                    ),
                )
            self._conn.commit()
        return len(events)

    def list_live_events(
        self,
        *,
        site_id: str | None = None,
        category: str | None = None,
        from_date: str = "",
        month: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if site_id:
            clauses.append("site_id=?")
            params.append(site_id)
        if category:
            clauses.append("category=?")
            params.append(category.upper())
        if from_date:
            clauses.append("event_date>=?")
            params.append(from_date)
        if month:
            clauses.append("event_date LIKE ?")
            params.append(f"{month}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM live_events {where} "
            "ORDER BY event_date ASC, CASE WHEN start_time='' THEN '99:99' ELSE start_time END ASC, site_id ASC "
            "LIMIT ?"
        )
        params.append(max(1, min(int(limit), 2000)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    # ---- Members ----
    def upsert_members(self, members: list[MemberInfo], mark_missing_inactive: bool = False) -> None:
        now = self._now()
        with self._lock:
            if mark_missing_inactive and members:
                sites = {m.site_id for m in members}
                for sid in sites:
                    active_ids = [m.member_id for m in members if m.site_id == sid]
                    placeholders = ",".join("?" for _ in active_ids)
                    self._conn.execute(
                        f"UPDATE members SET is_active=0 WHERE site_id=? AND member_id NOT IN ({placeholders})",
                        [sid, *active_ids],
                    )
            for m in members:
                self._conn.execute(
                    """
                    INSERT INTO members(
                        site_id, member_id, name_ja, name_zh, avatar_url,
                        latest_update_hint, latest_title_hint, blog_url, instagram_handle, is_active, updated_at,
                        birthday, height_cm, blood_type, birthplace, constellation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(site_id, member_id) DO UPDATE SET
                        name_ja=excluded.name_ja,
                        name_zh=CASE WHEN excluded.name_zh != '' THEN excluded.name_zh ELSE members.name_zh END,
                        avatar_url=CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE members.avatar_url END,
                        latest_update_hint=CASE WHEN excluded.latest_update_hint != '' THEN excluded.latest_update_hint ELSE members.latest_update_hint END,
                        latest_title_hint=CASE WHEN excluded.latest_title_hint != '' THEN excluded.latest_title_hint ELSE members.latest_title_hint END,
                        blog_url=CASE WHEN excluded.blog_url != '' THEN excluded.blog_url ELSE members.blog_url END,
                        instagram_handle=CASE WHEN excluded.instagram_handle != '' THEN excluded.instagram_handle ELSE members.instagram_handle END,
                        is_active=excluded.is_active,
                        updated_at=excluded.updated_at,
                        birthday=CASE WHEN excluded.birthday != '' THEN excluded.birthday ELSE members.birthday END,
                        height_cm=CASE WHEN excluded.height_cm > 0 THEN excluded.height_cm ELSE members.height_cm END,
                        blood_type=CASE WHEN excluded.blood_type != '' THEN excluded.blood_type ELSE members.blood_type END,
                        birthplace=CASE WHEN excluded.birthplace != '' THEN excluded.birthplace ELSE members.birthplace END,
                        constellation=CASE WHEN excluded.constellation != '' THEN excluded.constellation ELSE members.constellation END
                    """,
                    (
                        m.site_id,
                        m.member_id,
                        m.name_ja,
                        m.name_zh,
                        m.avatar_url,
                        m.latest_update_hint,
                        m.latest_title_hint,
                        m.blog_url,
                        m.instagram_handle,
                        1 if m.is_active else 0,
                        now,
                        m.birthday,
                        float(m.height_cm or 0.0),
                        m.blood_type,
                        m.birthplace,
                        m.constellation,
                    ),
                )
            self._conn.commit()
            self._invalidate_stats()

    def update_member_profiles(self, profile_map: dict[tuple[str, str], dict[str, Any]]) -> int:
        """Persist official profile metadata (birthday, height_cm, blood_type, birthplace, constellation)."""
        if not profile_map:
            return 0
        now = self._now()
        updated = 0
        with self._lock:
            for (site_id, member_id), prof in profile_map.items():
                cur = self._conn.execute(
                    """
                    UPDATE members SET
                        birthday=CASE WHEN ? != '' THEN ? ELSE birthday END,
                        height_cm=CASE WHEN ? > 0 THEN ? ELSE height_cm END,
                        blood_type=CASE WHEN ? != '' THEN ? ELSE blood_type END,
                        birthplace=CASE WHEN ? != '' THEN ? ELSE birthplace END,
                        constellation=CASE WHEN ? != '' THEN ? ELSE constellation END,
                        updated_at=?
                    WHERE site_id=? AND member_id=?
                    """,
                    (
                        prof.get("birthday", ""), prof.get("birthday", ""),
                        float(prof.get("height_cm") or 0.0), float(prof.get("height_cm") or 0.0),
                        prof.get("blood_type", ""), prof.get("blood_type", ""),
                        prof.get("birthplace", ""), prof.get("birthplace", ""),
                        prof.get("constellation", ""), prof.get("constellation", ""),
                        now, site_id, member_id,
                    ),
                )
                updated += cur.rowcount
            self._conn.commit()
        return updated

    def update_member_instagram_handles(self, handle_map: dict[tuple[str, str], str]) -> int:
        """Persist discovered official Instagram handles for members. Returns count updated."""
        if not handle_map:
            return 0
        now = self._now()
        updated = 0
        with self._lock:
            for (site_id, member_id), handle in handle_map.items():
                clean = (handle or "").strip().lstrip("@").strip("/")
                cur = self._conn.execute(
                    "UPDATE members SET instagram_handle=?, updated_at=? WHERE site_id=? AND member_id=?",
                    (clean, now, site_id, member_id),
                )
                if cur.rowcount > 0:
                    updated += 1
            self._conn.commit()
            self._invalidate_stats()
        return updated

    def list_members(self, site_id: str | None = None, active_only: bool = True) -> list[MemberInfo]:
        with self._lock:
            sql = "SELECT * FROM members WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if active_only:
                sql += " AND is_active=1"
            sql += " ORDER BY site_id ASC, name_ja ASC"
            rows = self._conn.execute(sql, params).fetchall()

            # Aggregate real latest blog & IG timestamps per member so "全部成员" sorts accurately by time!
            blog_latest: dict[tuple[str, str], tuple[str, str]] = {}
            for br in self._conn.execute(
                "SELECT site_id, member_id, MAX(published_at) AS max_pub, MAX(first_seen_at) AS max_seen "
                "FROM posts WHERE member_id != '' GROUP BY site_id, member_id"
            ).fetchall():
                blog_latest[(br["site_id"], br["member_id"])] = (br["max_pub"] or "", br["max_seen"] or "")

            ig_latest_by_member: dict[tuple[str, str], str] = {}
            ig_latest_by_handle: dict[str, str] = {}
            for ir in self._conn.execute(
                "SELECT site_id, member_id, lower(handle) AS h, MAX(published_at) AS max_pub "
                "FROM ig_posts GROUP BY site_id, member_id, lower(handle)"
            ).fetchall():
                pub = ir["max_pub"] or ""
                if ir["member_id"]:
                    k = (ir["site_id"], ir["member_id"])
                    if pub > ig_latest_by_member.get(k, ""):
                        ig_latest_by_member[k] = pub
                if ir["h"]:
                    if pub > ig_latest_by_handle.get(ir["h"], ""):
                        ig_latest_by_handle[ir["h"]] = pub

            members: list[MemberInfo] = []
            for r in rows:
                sid = r["site_id"]
                mid = r["member_id"]
                hint = r["latest_update_hint"] or ""
                ig_h = r["instagram_handle"] if "instagram_handle" in r.keys() else ""

                cands: list[str] = []
                if hint:
                    h_norm = parse_member_update_hint(hint, shift_hours=-1)
                    if h_norm:
                        cands.append(h_norm)
                b_pub, b_seen = blog_latest.get((sid, mid), ("", ""))
                if b_pub:
                    # Sakamichi blogs are JST (UTC+9) -> shift -1h to match UTC+8; date-only Bokuao uses fallback/12:00
                    shift = -1 if len(b_pub) >= 16 else 0
                    cands.append(normalize_sort_time(b_pub, fallback=b_seen, shift_hours=shift))
                ig_pub = ig_latest_by_member.get((sid, mid), "") or (ig_latest_by_handle.get(ig_h.lower(), "") if ig_h else "")
                if ig_pub:
                    cands.append(normalize_sort_time(ig_pub))

                latest_act = max(cands) if cands else ""
                display_hint = hint
                if not display_hint and latest_act:
                    display_hint = latest_act[5:]  # e.g. "11-26 17:00"

                r_keys = set(r.keys())
                members.append(
                    MemberInfo(
                        site_id=sid,
                        member_id=mid,
                        name_ja=r["name_ja"],
                        name_zh=r["name_zh"],
                        avatar_url=r["avatar_url"],
                        latest_update_hint=display_hint,
                        latest_title_hint=r["latest_title_hint"],
                        blog_url=r["blog_url"],
                        instagram_handle=ig_h,
                        latest_activity_at=latest_act,
                        is_active=bool(r["is_active"]),
                        birthday=r["birthday"] or "" if "birthday" in r_keys else "",
                        height_cm=float(r["height_cm"] or 0.0) if "height_cm" in r_keys else 0.0,
                        blood_type=r["blood_type"] or "" if "blood_type" in r_keys else "",
                        birthplace=r["birthplace"] or "" if "birthplace" in r_keys else "",
                        constellation=r["constellation"] or "" if "constellation" in r_keys else "",
                    )
                )

            # Sort newest active member first across all groups!
            members.sort(key=lambda m: (m.latest_activity_at == "", m.site_id, m.name_ja))
            members.sort(key=lambda m: m.latest_activity_at or "", reverse=True)
            return members

    def get_member(self, site_id: str, member_id: str) -> MemberInfo | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM members WHERE site_id=? AND member_id=?",
                (site_id, member_id),
            ).fetchone()
            if not r:
                return None
            return MemberInfo(
                site_id=r["site_id"],
                member_id=r["member_id"],
                name_ja=r["name_ja"],
                name_zh=r["name_zh"],
                avatar_url=r["avatar_url"],
                latest_update_hint=r["latest_update_hint"],
                latest_title_hint=r["latest_title_hint"],
                blog_url=r["blog_url"],
                instagram_handle=r["instagram_handle"] if "instagram_handle" in r.keys() else "",
                is_active=bool(r["is_active"]),
            )

    # ---- Posts ----
    def has_post(self, site_id: str, post_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM posts WHERE site_id=? AND post_id=?",
                (site_id, post_id),
            ).fetchone()
            return row is not None

    def upsert_summary(self, summary: BlogSummary, member_name_zh: str = "") -> bool:
        """Upsert a post summary; returns True if this post_id was never seen before."""
        now = self._now()
        with self._lock:
            exists = self.has_post(summary.site_id, summary.post_id)
            image_urls_json = json.dumps(summary.image_urls, ensure_ascii=False)
            content_blocks_json = json.dumps(summary.content_blocks, ensure_ascii=False)
            has_detail = bool(summary.image_urls or summary.body_text)
            detail_fetched = 1 if has_detail else 0
            if not exists:
                self._conn.execute(
                    """
                    INSERT INTO posts(
                        site_id, post_id, url, title, published_at, member_id,
                        member_name_ja, member_name_zh, cover_url, excerpt, body_text,
                        image_urls_json, content_blocks_json, image_count, first_seen_at, detail_fetched
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        summary.site_id,
                        summary.post_id,
                        summary.url,
                        summary.title,
                        summary.published_at,
                        summary.member_id,
                        summary.member_name_ja,
                        member_name_zh,
                        summary.cover_url,
                        summary.excerpt,
                        summary.body_text,
                        image_urls_json,
                        content_blocks_json,
                        len(summary.image_urls),
                        now,
                        detail_fetched,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE posts SET
                        title=CASE WHEN ? != '' THEN ? ELSE title END,
                        published_at=CASE WHEN ? != '' AND length(?) >= length(published_at) THEN ? ELSE published_at END,
                        member_id=CASE WHEN ? != '' THEN ? ELSE member_id END,
                        member_name_ja=CASE WHEN ? != '' THEN ? ELSE member_name_ja END,
                        member_name_zh=CASE WHEN ? != '' THEN ? ELSE member_name_zh END,
                        cover_url=CASE WHEN ? != '' THEN ? ELSE cover_url END,
                        excerpt=CASE WHEN ? != '' THEN ? ELSE excerpt END,
                        body_text=CASE WHEN ? != '' AND body_text = '' THEN ? ELSE body_text END,
                        image_urls_json=CASE WHEN ? > 0 AND image_count = 0 THEN ? ELSE image_urls_json END,
                        content_blocks_json=CASE WHEN ? != '[]' AND (content_blocks_json = '' OR content_blocks_json = '[]') THEN ? ELSE content_blocks_json END,
                        image_count=CASE WHEN ? > 0 AND image_count = 0 THEN ? ELSE image_count END,
                        detail_fetched=CASE WHEN ? = 1 THEN 1 ELSE detail_fetched END
                    WHERE site_id=? AND post_id=?
                    """,
                    (
                        summary.title, summary.title,
                        summary.published_at, summary.published_at, summary.published_at,
                        summary.member_id, summary.member_id,
                        summary.member_name_ja, summary.member_name_ja,
                        member_name_zh, member_name_zh,
                        summary.cover_url, summary.cover_url,
                        summary.excerpt, summary.excerpt,
                        summary.body_text, summary.body_text,
                        len(summary.image_urls), image_urls_json,
                        content_blocks_json, content_blocks_json,
                        len(summary.image_urls), len(summary.image_urls),
                        detail_fetched,
                        summary.site_id, summary.post_id,
                    ),
                )
            # Keep images table consistent whenever summary carries full image_urls
            for idx, url in enumerate(summary.image_urls, start=1):
                self._conn.execute(
                    """
                    INSERT INTO images(site_id, post_id, idx, url)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(site_id, post_id, idx) DO UPDATE SET url=excluded.url
                    """,
                    (summary.site_id, summary.post_id, idx, url),
                )
            self._conn.commit()
            self._invalidate_stats()
            return not exists

    def save_post_detail(self, post: BlogPost) -> None:
        now = self._now()
        with self._lock:
            cover = post.image_urls[0] if post.image_urls else ""
            image_urls_json = json.dumps(post.image_urls, ensure_ascii=False)
            content_blocks_json = json.dumps(post.content_blocks, ensure_ascii=False)
            self._conn.execute(
                """
                INSERT INTO posts(
                    site_id, post_id, url, title, published_at, member_id,
                    member_name_ja, member_name_zh, cover_url, body_text,
                    image_urls_json, content_blocks_json, image_count, downloaded_count, saved_dir,
                    first_seen_at, detail_fetched
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(site_id, post_id) DO UPDATE SET
                    url=excluded.url,
                    title=CASE WHEN excluded.title != '' THEN excluded.title ELSE posts.title END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE posts.published_at END,
                    member_id=CASE WHEN excluded.member_id != '' THEN excluded.member_id ELSE posts.member_id END,
                    member_name_ja=CASE WHEN excluded.member_name_ja != '' THEN excluded.member_name_ja ELSE posts.member_name_ja END,
                    member_name_zh=CASE WHEN excluded.member_name_zh != '' THEN excluded.member_name_zh ELSE posts.member_name_zh END,
                    cover_url=CASE WHEN excluded.cover_url != '' THEN excluded.cover_url ELSE posts.cover_url END,
                    body_text=excluded.body_text,
                    image_urls_json=excluded.image_urls_json,
                    content_blocks_json=CASE WHEN excluded.content_blocks_json != '[]' THEN excluded.content_blocks_json ELSE posts.content_blocks_json END,
                    image_count=excluded.image_count,
                    downloaded_count=CASE WHEN excluded.downloaded_count > posts.downloaded_count THEN excluded.downloaded_count ELSE posts.downloaded_count END,
                    saved_dir=CASE WHEN excluded.saved_dir != '' THEN excluded.saved_dir ELSE posts.saved_dir END,
                    detail_fetched=1
                """,
                (
                    post.site_id,
                    post.post_id,
                    post.url,
                    post.title,
                    post.published_at,
                    post.member_id,
                    post.member_name_ja,
                    post.member_name_zh,
                    cover,
                    post.body_text,
                    image_urls_json,
                    content_blocks_json,
                    len(post.image_urls),
                    post.downloaded_count,
                    post.saved_dir,
                    now,
                ),
            )
            for idx, url in enumerate(post.image_urls, start=1):
                self._conn.execute(
                    """
                    INSERT INTO images(site_id, post_id, idx, url)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(site_id, post_id, idx) DO UPDATE SET url=excluded.url
                    """,
                    (post.site_id, post.post_id, idx, url),
                )
            self._conn.commit()
            self._invalidate_stats()

    def save_downloaded_images(self, post: BlogPost, items: list[ImageItem], saved_dir: str) -> None:
        now = self._now()
        with self._lock:
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO images(
                        site_id, post_id, idx, url, local_path, filename,
                        size_bytes, downloaded, error, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(site_id, post_id, idx) DO UPDATE SET
                        url=excluded.url,
                        local_path=CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE images.local_path END,
                        filename=CASE WHEN excluded.filename != '' THEN excluded.filename ELSE images.filename END,
                        size_bytes=CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE images.size_bytes END,
                        downloaded=CASE WHEN excluded.downloaded = 1 THEN 1 ELSE images.downloaded END,
                        error=excluded.error,
                        downloaded_at=CASE WHEN excluded.downloaded = 1 THEN excluded.downloaded_at ELSE images.downloaded_at END
                    """,
                    (
                        item.site_id,
                        item.post_id,
                        item.idx,
                        item.url,
                        item.local_path,
                        item.filename,
                        item.size_bytes,
                        1 if item.downloaded else 0,
                        item.error,
                        now if item.downloaded else "",
                    ),
                )
            dl_count = self._conn.execute(
                "SELECT COUNT(*) FROM images WHERE site_id=? AND post_id=? AND downloaded=1",
                (post.site_id, post.post_id),
            ).fetchone()[0]
            self._conn.execute(
                "UPDATE posts SET downloaded_count=?, saved_dir=? WHERE site_id=? AND post_id=?",
                (dl_count, saved_dir, post.site_id, post.post_id),
            )
            self._conn.commit()
            self._invalidate_stats()

    def save_post_translation(
        self,
        site_id: str,
        post_id: str,
        *,
        title_zh: str,
        body_zh: str,
        translated_blocks: list[dict[str, Any]],
        engine: str,
    ) -> str:
        """Persist Chinese translation for a post permanently in SQLite."""
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE posts
                SET title_zh=?, body_zh=?, translated_blocks_json=?, translated_engine=?, translated_at=?
                WHERE site_id=? AND post_id=?
                """,
                (
                    title_zh,
                    body_zh,
                    json.dumps(translated_blocks, ensure_ascii=False),
                    engine,
                    now,
                    site_id,
                    str(post_id),
                ),
            )
            self._conn.commit()
        return now

    def get_post(self, site_id: str, post_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM posts WHERE site_id=? AND post_id=?",
                (site_id, post_id),
            ).fetchone()
            if not r:
                return None
            return self._row_to_post_dict(r, include_images=True)

    def _batch_fetch_child_images(
        self,
        table: str,
        id_col: str,
        keys: list[tuple[str, str]],
    ) -> dict[tuple[str, str], list[sqlite3.Row]]:
        grouped: dict[tuple[str, str], list[sqlite3.Row]] = {k: [] for k in keys}
        if not keys:
            return grouped
        for start in range(0, len(keys), 100):
            chunk = keys[start : start + 100]
            cond = " OR ".join(f"(site_id=? AND {id_col}=?)" for _ in chunk)
            params: list[Any] = []
            for sid, pid in chunk:
                params.extend([sid, pid])
            rows = self._conn.execute(
                f"SELECT * FROM {table} WHERE {cond} ORDER BY idx ASC",
                params,
            ).fetchall()
            for r in rows:
                k = (r["site_id"], r[id_col])
                if k in grouped:
                    grouped[k].append(r)
        return grouped

    def list_posts(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        starred_keys: list[str] | None = None,
        downloaded_only: bool = False,
        min_sort_time: str | None = None,
        limit: int = 40,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM posts WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if member_id:
                sql += " AND member_id=?"
                params.append(member_id)
            if downloaded_only:
                sql += " AND downloaded_count > 0"
            if min_sort_time:
                sql += f" AND ({_SQL_POST_SORT_EXPR}) >= ?"
                params.append(min_sort_time)
            if starred_keys is not None:
                if not starred_keys:
                    return []
                conds = []
                for key in starred_keys:
                    if ":" in key:
                        s_id, m_id = key.split(":", 1)
                        conds.append("(site_id=? AND member_id=?)")
                        params.extend([s_id, m_id])
                if not conds:
                    return []
                sql += " AND (" + " OR ".join(conds) + ")"
            sql += f" ORDER BY {_SQL_POST_SORT_EXPR} DESC, CAST(post_id AS INTEGER) DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            img_map = self._batch_fetch_child_images("images", "post_id", [(r["site_id"], r["post_id"]) for r in rows])
            return [
                self._row_to_post_dict(r, include_images=True, preloaded_images=img_map.get((r["site_id"], r["post_id"]), []))
                for r in rows
            ]

    def count_posts(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        starred_keys: list[str] | None = None,
        downloaded_only: bool = False,
        min_sort_time: str | None = None,
    ) -> int:
        with self._lock:
            sql = "SELECT COUNT(*) FROM posts WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if member_id:
                sql += " AND member_id=?"
                params.append(member_id)
            if downloaded_only:
                sql += " AND downloaded_count > 0"
            if min_sort_time:
                sql += f" AND ({_SQL_POST_SORT_EXPR}) >= ?"
                params.append(min_sort_time)
            if starred_keys is not None:
                if not starred_keys:
                    return 0
                conds = []
                for key in starred_keys:
                    if ":" in key:
                        s_id, m_id = key.split(":", 1)
                        conds.append("(site_id=? AND member_id=?)")
                        params.extend([s_id, m_id])
                if not conds:
                    return 0
                sql += " AND (" + " OR ".join(conds) + ")"
            return int(self._conn.execute(sql, params).fetchone()[0])

    def find_local_image_by_url(self, url: str) -> Path | None:
        """Return existing local downloaded file path for an official image URL if already saved."""
        if not url:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT local_path FROM images WHERE url=? AND downloaded=1 AND local_path != '' LIMIT 1",
                (url,),
            ).fetchone()
            if not row:
                return None
            p = Path(row["local_path"])
            return p if p.exists() and p.is_file() else None

    def list_downloaded_images(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        limit: int = 120,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = """
                SELECT i.*, p.title, p.published_at, p.first_seen_at, p.member_id, p.member_name_ja,
                       p.member_name_zh, p.url AS post_url, p.saved_dir
                FROM images i
                JOIN posts p ON i.site_id = p.site_id AND i.post_id = p.post_id
                WHERE i.downloaded = 1 AND i.local_path != ''
            """
            params: list[Any] = []
            if site_id:
                sql += " AND i.site_id=?"
                params.append(site_id)
            if member_id:
                sql += " AND p.member_id=?"
                params.append(member_id)
            sql += f" ORDER BY {_SQL_JOINED_POST_SORT_EXPR} DESC, CAST(i.post_id AS INTEGER) DESC, i.idx ASC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            result = []
            for r in rows:
                local_path = r["local_path"]
                if not local_path or not os.path.exists(local_path):
                    continue
                item = dict(r)
                item["source"] = "blog"
                result.append(item)
            return result

    def list_combined_downloaded_images(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        limit: int = 150,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Merge downloaded Blog + IG images in unified UTC+8 chronological order (idx ASC within post)."""
        fetch_cap = max(limit + offset, 150)
        blog_imgs = self.list_downloaded_images(site_id=site_id, member_id=member_id, limit=fetch_cap, offset=0)
        ig_imgs = self.list_downloaded_ig_images(site_id=site_id, member_id=member_id, limit=fetch_cap, offset=0)

        # Group by post so each post's images stay 1, 2, 3... while posts themselves sort strictly newest-first!
        groups: dict[tuple[str, str, str], tuple[str, list[dict[str, Any]]]] = {}
        for im in blog_imgs:
            pub = im.get("published_at") or ""
            shift = -1 if len(pub) >= 16 else 0
            sort_t = normalize_sort_time(pub, fallback=im.get("first_seen_at") or "", shift_hours=shift)
            gk = ("blog", im["site_id"], str(im["post_id"]))
            if gk not in groups:
                groups[gk] = (sort_t, [])
            groups[gk][1].append({**im, "source": "blog", "sort_time": sort_t})
        for im in ig_imgs:
            pub = im.get("published_at") or ""
            sort_t = normalize_sort_time(pub, fallback=im.get("downloaded_at") or "")
            gk = ("ig", im["site_id"], str(im["shortcode"]))
            if gk not in groups:
                groups[gk] = (sort_t, [])
            groups[gk][1].append({**im, "source": "ig", "sort_time": sort_t})

        ordered_groups = sorted(
            groups.items(),
            key=lambda kv: (kv[1][0], kv[0][2]),
            reverse=True,
        )
        merged: list[dict[str, Any]] = []
        for _, (_, items) in ordered_groups:
            items.sort(key=lambda x: int(x.get("idx") or 0))
            merged.extend(items)
        return merged[offset : offset + limit]

    def _row_to_post_dict(
        self,
        r: sqlite3.Row,
        include_images: bool = False,
        preloaded_images: list[sqlite3.Row] | None = None,
    ) -> dict[str, Any]:
        d = dict(r)
        d["post_key"] = f"{r['site_id']}:{r['post_id']}"
        d["member_key"] = f"{r['site_id']}:{r['member_id']}" if r["member_id"] else ""
        try:
            d["image_urls"] = json.loads(r["image_urls_json"] or "[]")
        except Exception:
            d["image_urls"] = []
        for jcol, out_key in (
            ("content_blocks_json", "content_blocks"),
            ("translated_blocks_json", "translated_blocks"),
        ):
            try:
                d[out_key] = json.loads(d.pop(jcol, "[]") or "[]")
            except Exception:
                d[out_key] = []
        d["translated"] = bool(d.get("body_zh") or d.get("translated_blocks"))
        if include_images:
            img_rows = (
                preloaded_images
                if preloaded_images is not None
                else self._conn.execute(
                    "SELECT * FROM images WHERE site_id=? AND post_id=? ORDER BY idx ASC",
                    (r["site_id"], r["post_id"]),
                ).fetchall()
            )
            imgs = []
            for ir in img_rows:
                item = dict(ir)
                lp = item["local_path"]
                item["exists"] = bool(lp and os.path.exists(lp))
                imgs.append(item)
            d["images"] = imgs
        return d

    # ---- Notifications ----
    def record_notification(
        self,
        post: BlogPost,
        channels: list[str],
    ) -> dict[str, Any]:
        now = self._now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO notifications(
                    created_at, site_id, post_id, member_id, member_name_zh,
                    member_name_ja, title, published_at, image_count, saved_dir, url, channels_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    post.site_id,
                    post.post_id,
                    post.member_id,
                    post.member_name_zh,
                    post.member_name_ja,
                    post.title,
                    post.published_at,
                    len(post.image_urls),
                    post.saved_dir,
                    post.url,
                    json.dumps(channels, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            self._invalidate_stats()
            return {
                "id": cur.lastrowid,
                "created_at": now,
                "site_id": post.site_id,
                "post_id": post.post_id,
                "member_id": post.member_id,
                "member_name_zh": post.member_name_zh,
                "member_name_ja": post.member_name_ja,
                "title": post.title,
                "published_at": post.published_at,
                "image_count": len(post.image_urls),
                "saved_dir": post.saved_dir,
                "url": post.url,
                "channels": channels,
            }

    def list_notifications(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notifications ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["channels"] = json.loads(d.pop("channels_json", "[]") or "[]")
                except Exception:
                    d["channels"] = []
                out.append(d)
            return out

    # ---- TikTok Videos ----
    def upsert_tiktok_video(self, video: Any) -> bool:
        """Upsert a TikTokVideo object; returns True if video_id is newly inserted."""
        now = self._now()
        with self._lock:
            exists = (
                self._conn.execute(
                    "SELECT 1 FROM tiktok_videos WHERE site_id=? AND video_id=?",
                    (video.site_id, video.video_id),
                ).fetchone()
                is not None
            )
            self._conn.execute(
                """
                INSERT INTO tiktok_videos(
                    site_id, video_id, handle, video_url, title, hashtags_json,
                    views_text, channel_name, published_at, cover_url, cover_local_path,
                    fallback_dl_url, matched_member_keys_json, matched_member_names_json,
                    hd_local_path, hd_filename, hd_size_bytes, quality_label,
                    downloaded, saved_dir, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(site_id, video_id) DO UPDATE SET
                    handle=CASE WHEN excluded.handle != '' THEN excluded.handle ELSE tiktok_videos.handle END,
                    video_url=excluded.video_url,
                    title=CASE WHEN excluded.title != '' THEN excluded.title ELSE tiktok_videos.title END,
                    hashtags_json=CASE WHEN excluded.hashtags_json != '[]' THEN excluded.hashtags_json ELSE tiktok_videos.hashtags_json END,
                    views_text=CASE WHEN excluded.views_text != '' THEN excluded.views_text ELSE tiktok_videos.views_text END,
                    channel_name=CASE WHEN excluded.channel_name != '' THEN excluded.channel_name ELSE tiktok_videos.channel_name END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE tiktok_videos.published_at END,
                    cover_url=CASE WHEN excluded.cover_url != '' THEN excluded.cover_url ELSE tiktok_videos.cover_url END,
                    cover_local_path=CASE WHEN excluded.cover_local_path != '' THEN excluded.cover_local_path ELSE tiktok_videos.cover_local_path END,
                    fallback_dl_url=CASE WHEN excluded.fallback_dl_url != '' THEN excluded.fallback_dl_url ELSE tiktok_videos.fallback_dl_url END,
                    matched_member_keys_json=excluded.matched_member_keys_json,
                    matched_member_names_json=excluded.matched_member_names_json,
                    hd_local_path=CASE WHEN excluded.hd_local_path != '' THEN excluded.hd_local_path ELSE tiktok_videos.hd_local_path END,
                    hd_filename=CASE WHEN excluded.hd_filename != '' THEN excluded.hd_filename ELSE tiktok_videos.hd_filename END,
                    hd_size_bytes=CASE WHEN excluded.hd_size_bytes > 0 THEN excluded.hd_size_bytes ELSE tiktok_videos.hd_size_bytes END,
                    quality_label=CASE WHEN excluded.quality_label != '' THEN excluded.quality_label ELSE tiktok_videos.quality_label END,
                    downloaded=CASE WHEN excluded.downloaded = 1 THEN 1 ELSE tiktok_videos.downloaded END,
                    saved_dir=CASE WHEN excluded.saved_dir != '' THEN excluded.saved_dir ELSE tiktok_videos.saved_dir END,
                    updated_at=excluded.updated_at
                """,
                (
                    video.site_id,
                    video.video_id,
                    video.handle,
                    video.video_url,
                    video.title,
                    json.dumps(video.hashtags, ensure_ascii=False),
                    video.views_text,
                    video.channel_name,
                    video.published_at,
                    video.cover_url,
                    video.cover_local_path,
                    video.fallback_dl_url,
                    json.dumps(video.matched_member_keys, ensure_ascii=False),
                    json.dumps(video.matched_member_names, ensure_ascii=False),
                    video.hd_local_path,
                    video.hd_filename,
                    video.hd_size_bytes,
                    video.quality_label,
                    1 if video.downloaded else 0,
                    video.saved_dir,
                    now,
                ),
            )
            self._conn.commit()
            self._invalidate_stats()
            return not exists

    def _row_to_tiktok_dict(self, r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        for jcol, out_key in (
            ("hashtags_json", "hashtags"),
            ("matched_member_keys_json", "matched_member_keys"),
            ("matched_member_names_json", "matched_member_names"),
        ):
            try:
                d[out_key] = json.loads(d.pop(jcol, "[]") or "[]")
            except Exception:
                d[out_key] = []
        cp = d.get("cover_local_path") or ""
        hp = d.get("hd_local_path") or ""
        d["cover_exists"] = bool(cp and os.path.exists(cp))
        d["video_exists"] = bool(hp and os.path.exists(hp))
        d["downloaded"] = bool(d["downloaded"]) and d["video_exists"]
        return d

    def get_tiktok_video(self, site_id: str, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM tiktok_videos WHERE site_id=? AND video_id=?",
                (site_id, video_id),
            ).fetchone()
            return self._row_to_tiktok_dict(r) if r else None

    def list_tiktok_videos(
        self,
        site_id: str | None = None,
        member_key: str | None = None,
        query: str = "",
        downloaded_only: bool = False,
        limit: int = 60,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM tiktok_videos WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if downloaded_only:
                sql += " AND downloaded=1 AND hd_local_path != ''"
            if member_key:
                sql += " AND matched_member_keys_json LIKE ?"
                params.append(f'%"{member_key}"%')
            if query:
                like = f"%{query}%"
                sql += " AND (title LIKE ? OR hashtags_json LIKE ? OR matched_member_names_json LIKE ?)"
                params.extend([like, like, like])
            sql += (
                " ORDER BY replace(replace(COALESCE(NULLIF(published_at, ''), substr(updated_at, 1, 16)), '/', '-'), '.', '-') DESC, "
                "CAST(video_id AS INTEGER) DESC LIMIT ? OFFSET ?"
            )
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            out = [self._row_to_tiktok_dict(r) for r in rows]
            if downloaded_only:
                out = [v for v in out if v["video_exists"]]
            return out

    # ---- YouTube Videos ----
    def upsert_youtube_video(self, video: Any) -> bool:
        """Upsert a YouTubeVideo object; returns True if video_id is newly inserted."""
        now = self._now()
        with self._lock:
            exists = (
                self._conn.execute(
                    "SELECT 1 FROM youtube_videos WHERE site_id=? AND video_id=?",
                    (video.site_id, video.video_id),
                ).fetchone()
                is not None
            )
            self._conn.execute(
                """
                INSERT INTO youtube_videos(
                    site_id, video_id, channel_key, channel_id, channel_name,
                    video_url, title, title_zh, description, published_at,
                    thumbnail_url, matched_member_keys_json, matched_member_names_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(site_id, video_id) DO UPDATE SET
                    channel_key=CASE WHEN excluded.channel_key != '' THEN excluded.channel_key ELSE youtube_videos.channel_key END,
                    channel_id=CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE youtube_videos.channel_id END,
                    channel_name=CASE WHEN excluded.channel_name != '' THEN excluded.channel_name ELSE youtube_videos.channel_name END,
                    video_url=excluded.video_url,
                    title=CASE WHEN excluded.title != '' THEN excluded.title ELSE youtube_videos.title END,
                    title_zh=CASE WHEN excluded.title_zh != '' THEN excluded.title_zh ELSE youtube_videos.title_zh END,
                    description=CASE WHEN excluded.description != '' THEN excluded.description ELSE youtube_videos.description END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE youtube_videos.published_at END,
                    thumbnail_url=CASE WHEN excluded.thumbnail_url != '' THEN excluded.thumbnail_url ELSE youtube_videos.thumbnail_url END,
                    matched_member_keys_json=excluded.matched_member_keys_json,
                    matched_member_names_json=excluded.matched_member_names_json,
                    updated_at=excluded.updated_at
                """,
                (
                    video.site_id,
                    video.video_id,
                    video.channel_key,
                    video.channel_id,
                    video.channel_name,
                    video.video_url,
                    video.title,
                    video.title_zh,
                    video.description,
                    video.published_at,
                    video.thumbnail_url,
                    json.dumps(video.matched_member_keys, ensure_ascii=False),
                    json.dumps(video.matched_member_names, ensure_ascii=False),
                    now,
                ),
            )
            self._conn.commit()
            self._invalidate_stats()
            return not exists

    def _row_to_youtube_dict(self, r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        for jcol, out_key in (
            ("matched_member_keys_json", "matched_member_keys"),
            ("matched_member_names_json", "matched_member_names"),
        ):
            try:
                d[out_key] = json.loads(d.pop(jcol, "[]") or "[]")
            except Exception:
                d[out_key] = []
        return d

    def get_youtube_video(self, site_id: str, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM youtube_videos WHERE site_id=? AND video_id=?",
                (site_id, video_id),
            ).fetchone()
            return self._row_to_youtube_dict(r) if r else None

    def list_youtube_videos(
        self,
        site_id: str | None = None,
        channel_key: str | None = None,
        member_key: str | None = None,
        query: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM youtube_videos WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if channel_key:
                sql += " AND channel_key=?"
                params.append(channel_key)
            if member_key:
                sql += " AND matched_member_keys_json LIKE ?"
                params.append(f'%"{member_key}"%')
            if query:
                like = f"%{query}%"
                sql += " AND (title LIKE ? OR title_zh LIKE ? OR description LIKE ? OR matched_member_names_json LIKE ? OR channel_name LIKE ?)"
                params.extend([like, like, like, like, like])
            sql += (
                " ORDER BY replace(replace(COALESCE(NULLIF(published_at, ''), substr(updated_at, 1, 16)), '/', '-'), '.', '-') DESC, "
                "video_id DESC LIMIT ? OFFSET ?"
            )
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_youtube_dict(r) for r in rows]

    # ---- Instagram Posts & Images ----
    def has_ig_post(self, site_id: str, shortcode: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM ig_posts WHERE site_id=? AND shortcode=?",
                (site_id, shortcode),
            ).fetchone()
            return row is not None

    def upsert_ig_post(self, post: IgPost) -> bool:
        """Upsert an Instagram post & its media entries (including per-slide video URLs); returns True if newly discovered."""
        from .instagram import normalize_ig_shortcode

        if post.shortcode and str(post.shortcode).isdigit():
            norm_sc = normalize_ig_shortcode(str(post.shortcode))
            if norm_sc and norm_sc != post.shortcode:
                post.shortcode = norm_sc
                if post.post_type != "story":
                    post.url = f"https://www.instagram.com/p/{norm_sc}/"
                for mi in post.media_items or []:
                    mi.shortcode = norm_sc

        now = self._now()
        with self._lock:
            exists = self.has_ig_post(post.site_id, post.shortcode)
            sc = post.shortcode
            if not exists and post.post_type == "story" and post.published_at and post.handle:
                # The same 24h story can be returned by the mirror under different ids
                # (media id vs. handle+timestamp fallback). Merge only when there is exactly
                # one story in that minute, so two real stories in a burst are never collapsed.
                dups = self._conn.execute(
                    "SELECT shortcode FROM ig_posts WHERE site_id=? AND handle=? AND post_type='story' "
                    "AND published_at=? AND shortcode<>? LIMIT 2",
                    (post.site_id, post.handle, post.published_at, post.shortcode),
                ).fetchall()
                if len(dups) == 1 and dups[0]["shortcode"]:
                    sc = str(dups[0]["shortcode"])
                    post.shortcode = sc
                    exists = True
            image_urls_json = json.dumps(post.image_urls, ensure_ascii=False)
            image_b64s_json = json.dumps(post.image_b64s, ensure_ascii=False)
            eff_video_count = int(post.video_count or 0)
            if eff_video_count == 0:
                eff_video_count = sum(1 for it in (post.images or []) if it.is_video)
            if eff_video_count == 0 and (post.post_type == "video" or post.video_url or post.video_b64):
                eff_video_count = 1
            self._conn.execute(
                """
                INSERT INTO ig_posts(
                    site_id, shortcode, handle, url, post_type, caption, published_at,
                    member_id, member_name_ja, member_name_zh, cover_url, cover_b64,
                    image_urls_json, image_b64s_json, video_url, video_b64,
                    video_local_path, video_filename, video_size_bytes, video_downloaded, video_count,
                    likes_count, comments_count, image_count, downloaded_count, saved_dir,
                    first_seen_at, detail_fetched
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(site_id, shortcode) DO UPDATE SET
                    handle=CASE WHEN excluded.handle != '' THEN excluded.handle ELSE ig_posts.handle END,
                    url=excluded.url,
                    post_type=CASE WHEN excluded.post_type != '' THEN excluded.post_type ELSE ig_posts.post_type END,
                    caption=CASE WHEN excluded.caption != '' THEN excluded.caption ELSE ig_posts.caption END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE ig_posts.published_at END,
                    member_id=CASE WHEN excluded.member_id != '' THEN excluded.member_id ELSE ig_posts.member_id END,
                    member_name_ja=CASE WHEN excluded.member_name_ja != '' THEN excluded.member_name_ja ELSE ig_posts.member_name_ja END,
                    member_name_zh=CASE WHEN excluded.member_name_zh != '' THEN excluded.member_name_zh ELSE ig_posts.member_name_zh END,
                    cover_url=CASE WHEN excluded.cover_url != '' THEN excluded.cover_url ELSE ig_posts.cover_url END,
                    cover_b64=CASE WHEN excluded.cover_b64 != '' THEN excluded.cover_b64 ELSE ig_posts.cover_b64 END,
                    image_urls_json=CASE WHEN excluded.image_count >= ig_posts.image_count AND excluded.image_count > 0 THEN excluded.image_urls_json ELSE ig_posts.image_urls_json END,
                    image_b64s_json=CASE WHEN excluded.image_count >= ig_posts.image_count AND excluded.image_count > 0 THEN excluded.image_b64s_json ELSE ig_posts.image_b64s_json END,
                    video_url=CASE WHEN excluded.video_url != '' THEN excluded.video_url ELSE ig_posts.video_url END,
                    video_b64=CASE WHEN excluded.video_b64 != '' THEN excluded.video_b64 ELSE ig_posts.video_b64 END,
                    video_local_path=CASE WHEN excluded.video_local_path != '' THEN excluded.video_local_path ELSE ig_posts.video_local_path END,
                    video_filename=CASE WHEN excluded.video_filename != '' THEN excluded.video_filename ELSE ig_posts.video_filename END,
                    video_size_bytes=CASE WHEN excluded.video_size_bytes > 0 THEN excluded.video_size_bytes ELSE ig_posts.video_size_bytes END,
                    video_downloaded=CASE WHEN excluded.video_downloaded = 1 THEN 1 ELSE ig_posts.video_downloaded END,
                    video_count=CASE WHEN excluded.video_count > ig_posts.video_count THEN excluded.video_count ELSE ig_posts.video_count END,
                    likes_count=CASE WHEN excluded.likes_count > 0 THEN excluded.likes_count ELSE ig_posts.likes_count END,
                    comments_count=CASE WHEN excluded.comments_count > 0 THEN excluded.comments_count ELSE ig_posts.comments_count END,
                    image_count=CASE WHEN excluded.image_count > ig_posts.image_count THEN excluded.image_count ELSE ig_posts.image_count END,
                    downloaded_count=CASE WHEN excluded.downloaded_count > ig_posts.downloaded_count THEN excluded.downloaded_count ELSE ig_posts.downloaded_count END,
                    saved_dir=CASE WHEN excluded.saved_dir != '' THEN excluded.saved_dir ELSE ig_posts.saved_dir END,
                    detail_fetched=1
                """,
                (
                    post.site_id,
                    sc,
                    post.handle,
                    post.url,
                    post.post_type,
                    post.caption,
                    post.published_at,
                    post.member_id,
                    post.member_name_ja,
                    post.member_name_zh,
                    post.cover_url,
                    post.cover_b64,
                    image_urls_json,
                    image_b64s_json,
                    post.video_url,
                    post.video_b64,
                    post.video_local_path,
                    post.video_filename,
                    int(post.video_size_bytes or 0),
                    1 if post.video_downloaded else 0,
                    eff_video_count,
                    int(post.likes_count or 0),
                    int(post.comments_count or 0),
                    len(post.image_urls),
                    post.downloaded_count,
                    post.saved_dir,
                    now,
                ),
            )
            if post.images:
                for it in post.images:
                    self._conn.execute(
                        """
                        INSERT INTO ig_images(
                            site_id, shortcode, idx, url, b64_url, is_video, video_url, video_b64
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(site_id, shortcode, idx) DO UPDATE SET
                            url=CASE WHEN excluded.url != '' THEN excluded.url ELSE ig_images.url END,
                            b64_url=CASE WHEN excluded.b64_url != '' THEN excluded.b64_url ELSE ig_images.b64_url END,
                            is_video=CASE WHEN excluded.is_video = 1 THEN 1 ELSE ig_images.is_video END,
                            video_url=CASE WHEN excluded.video_url != '' THEN excluded.video_url ELSE ig_images.video_url END,
                            video_b64=CASE WHEN excluded.video_b64 != '' THEN excluded.video_b64 ELSE ig_images.video_b64 END
                        """,
                        (
                            post.site_id,
                            sc,
                            int(it.idx),
                            it.url,
                            it.b64_url,
                            1 if it.is_video else 0,
                            it.video_url,
                            it.video_b64,
                        ),
                    )
            else:
                for idx, img_url in enumerate(post.image_urls, start=1):
                    b64_val = post.image_b64s[idx - 1] if idx - 1 < len(post.image_b64s) else ""
                    is_v = 1 if (idx == 1 and (post.post_type == "video" or (len(post.image_urls) == 1 and (post.video_url or post.video_b64)))) else 0
                    v_u = post.video_url if is_v else ""
                    v_b = post.video_b64 if is_v else ""
                    self._conn.execute(
                        """
                        INSERT INTO ig_images(site_id, shortcode, idx, url, b64_url, is_video, video_url, video_b64)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(site_id, shortcode, idx) DO UPDATE SET
                            url=excluded.url,
                            b64_url=CASE WHEN excluded.b64_url != '' THEN excluded.b64_url ELSE ig_images.b64_url END,
                            is_video=CASE WHEN excluded.is_video = 1 THEN 1 ELSE ig_images.is_video END,
                            video_url=CASE WHEN excluded.video_url != '' THEN excluded.video_url ELSE ig_images.video_url END,
                            video_b64=CASE WHEN excluded.video_b64 != '' THEN excluded.video_b64 ELSE ig_images.video_b64 END
                        """,
                        (post.site_id, sc, idx, img_url, b64_val, is_v, v_u, v_b),
                    )
            self._conn.commit()
            self._invalidate_stats()
            return not exists

    def save_ig_downloaded_images(self, post: IgPost, items: list[IgImageItem], saved_dir: str) -> None:
        now = self._now()
        with self._lock:
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO ig_images(
                        site_id, shortcode, idx, url, b64_url, is_video, video_url, video_b64,
                        local_path, filename, size_bytes, downloaded,
                        video_local_path, video_filename, video_size_bytes, video_downloaded,
                        error, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(site_id, shortcode, idx) DO UPDATE SET
                        url=CASE WHEN excluded.url != '' THEN excluded.url ELSE ig_images.url END,
                        b64_url=CASE WHEN excluded.b64_url != '' THEN excluded.b64_url ELSE ig_images.b64_url END,
                        is_video=CASE WHEN excluded.is_video = 1 THEN 1 ELSE ig_images.is_video END,
                        video_url=CASE WHEN excluded.video_url != '' THEN excluded.video_url ELSE ig_images.video_url END,
                        video_b64=CASE WHEN excluded.video_b64 != '' THEN excluded.video_b64 ELSE ig_images.video_b64 END,
                        local_path=CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE ig_images.local_path END,
                        filename=CASE WHEN excluded.filename != '' THEN excluded.filename ELSE ig_images.filename END,
                        size_bytes=CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE ig_images.size_bytes END,
                        downloaded=CASE WHEN excluded.downloaded = 1 THEN 1 ELSE ig_images.downloaded END,
                        video_local_path=CASE WHEN excluded.video_local_path != '' THEN excluded.video_local_path ELSE ig_images.video_local_path END,
                        video_filename=CASE WHEN excluded.video_filename != '' THEN excluded.video_filename ELSE ig_images.video_filename END,
                        video_size_bytes=CASE WHEN excluded.video_size_bytes > 0 THEN excluded.video_size_bytes ELSE ig_images.video_size_bytes END,
                        video_downloaded=CASE WHEN excluded.video_downloaded = 1 THEN 1 ELSE ig_images.video_downloaded END,
                        error=excluded.error,
                        downloaded_at=CASE WHEN excluded.downloaded = 1 OR excluded.video_downloaded = 1 THEN excluded.downloaded_at ELSE ig_images.downloaded_at END
                    """,
                    (
                        item.site_id,
                        item.shortcode,
                        item.idx,
                        item.url,
                        item.b64_url,
                        1 if item.is_video else 0,
                        item.video_url,
                        item.video_b64,
                        item.local_path,
                        item.filename,
                        item.size_bytes,
                        1 if item.downloaded else 0,
                        item.video_local_path,
                        item.video_filename,
                        item.video_size_bytes,
                        1 if item.video_downloaded else 0,
                        item.error,
                        now if (item.downloaded or item.video_downloaded) else "",
                    ),
                )
            dl_count = self._conn.execute(
                "SELECT COUNT(*) FROM ig_images WHERE site_id=? AND shortcode=? AND downloaded=1",
                (post.site_id, post.shortcode),
            ).fetchone()[0]
            vid_cnt = self._conn.execute(
                "SELECT COUNT(*) FROM ig_images WHERE site_id=? AND shortcode=? AND is_video=1",
                (post.site_id, post.shortcode),
            ).fetchone()[0]
            first_v = self._conn.execute(
                "SELECT video_local_path, video_filename, video_size_bytes FROM ig_images "
                "WHERE site_id=? AND shortcode=? AND video_downloaded=1 AND video_local_path != '' "
                "ORDER BY idx ASC LIMIT 1",
                (post.site_id, post.shortcode),
            ).fetchone()
            v_lp = first_v["video_local_path"] if first_v else (post.video_local_path or "")
            v_fn = first_v["video_filename"] if first_v else (post.video_filename or "")
            v_sz = int(first_v["video_size_bytes"] or 0) if first_v else int(post.video_size_bytes or 0)
            v_dl = 1 if (v_lp and os.path.exists(v_lp)) else 0
            self._conn.execute(
                """
                UPDATE ig_posts
                SET downloaded_count=?, saved_dir=?,
                    video_local_path=CASE WHEN ? != '' THEN ? ELSE video_local_path END,
                    video_filename=CASE WHEN ? != '' THEN ? ELSE video_filename END,
                    video_size_bytes=CASE WHEN ? > 0 THEN ? ELSE video_size_bytes END,
                    video_downloaded=CASE WHEN ? = 1 THEN 1 ELSE video_downloaded END,
                    video_count=CASE WHEN ? > video_count THEN ? ELSE video_count END
                WHERE site_id=? AND shortcode=?
                """,
                (
                    dl_count,
                    saved_dir,
                    v_lp, v_lp,
                    v_fn, v_fn,
                    v_sz, v_sz,
                    v_dl,
                    vid_cnt, vid_cnt,
                    post.site_id,
                    post.shortcode,
                ),
            )
            self._conn.commit()
            self._invalidate_stats()

    def save_ig_translation(
        self,
        site_id: str,
        shortcode: str,
        *,
        caption_zh: str,
        translated_blocks: list[dict[str, Any]],
        engine: str,
    ) -> str:
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE ig_posts
                SET caption_zh=?, translated_blocks_json=?, translated_engine=?, translated_at=?
                WHERE site_id=? AND shortcode=?
                """,
                (
                    caption_zh,
                    json.dumps(translated_blocks, ensure_ascii=False),
                    engine,
                    now,
                    site_id,
                    shortcode,
                ),
            )
            self._conn.commit()
        return now

    def _row_to_ig_post_dict(
        self,
        r: sqlite3.Row,
        include_images: bool = True,
        preloaded_images: list[sqlite3.Row] | None = None,
    ) -> dict[str, Any]:
        d = dict(r)
        d["post_key"] = f"{r['site_id']}:{r['shortcode']}"
        d["member_key"] = f"{r['site_id']}:{r['member_id']}" if r["member_id"] else ""
        for jcol, out_key in (
            ("image_urls_json", "image_urls"),
            ("image_b64s_json", "image_b64s"),
            ("translated_blocks_json", "translated_blocks"),
        ):
            try:
                d[out_key] = json.loads(d.pop(jcol, "[]") or "[]")
            except Exception:
                d[out_key] = []
        d["translated"] = bool(d.get("caption_zh") or d.get("translated_blocks"))
        d["is_story"] = (d.get("post_type") == "story")
        vlp_top = d.get("video_local_path") or ""
        d["video_exists"] = bool(vlp_top and os.path.exists(vlp_top))
        d["video_downloaded"] = bool(d.get("video_downloaded")) and d["video_exists"]
        d["video_count"] = int(d.get("video_count") or 0)
        if include_images:
            img_rows = (
                preloaded_images
                if preloaded_images is not None
                else self._conn.execute(
                    "SELECT * FROM ig_images WHERE site_id=? AND shortcode=? ORDER BY idx ASC",
                    (r["site_id"], r["shortcode"]),
                ).fetchall()
            )
            imgs = []
            vid_cnt_from_rows = 0
            for ir in img_rows:
                item = dict(ir)
                item["is_video"] = bool(item.get("is_video"))
                item["downloaded"] = bool(item.get("downloaded"))
                lp = item["local_path"]
                vlp = item.get("video_local_path") or ""
                item["exists"] = bool(lp and os.path.exists(lp))
                item["video_exists"] = bool(vlp and os.path.exists(vlp))
                item["video_downloaded"] = bool(item.get("video_downloaded")) and item["video_exists"]
                if item["is_video"]:
                    vid_cnt_from_rows += 1
                    if item["video_exists"] and not d["video_exists"]:
                        d["video_exists"] = True
                        d["video_downloaded"] = True
                        d["video_local_path"] = item["video_local_path"]
                        d["video_filename"] = item.get("video_filename") or ""
                        d["video_size_bytes"] = int(item.get("video_size_bytes") or 0)
                imgs.append(item)
            d["images"] = imgs
            if vid_cnt_from_rows > d["video_count"]:
                d["video_count"] = vid_cnt_from_rows
        if d["video_count"] == 0 and (d.get("post_type") == "video" or d.get("video_url") or d.get("video_b64")):
            d["video_count"] = 1
        return d

    def get_ig_post(self, site_id: str, shortcode: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM ig_posts WHERE site_id=? AND shortcode=?",
                (site_id, shortcode),
            ).fetchone()
            if not r:
                return None
            return self._row_to_ig_post_dict(r, include_images=True)

    def list_ig_posts(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str | None = None,
        starred_keys: list[str] | None = None,
        downloaded_only: bool = False,
        content_kind: str = "all",
        query: str = "",
        limit: int = 40,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM ig_posts WHERE 1=1"
            params: list[Any] = []
            if site_id:
                sql += " AND site_id=?"
                params.append(site_id)
            else:
                sql += " AND site_id!='following'"
            if member_id:
                sql += " AND member_id=?"
                params.append(member_id)
            if handle:
                sql += " AND lower(handle)=lower(?)"
                params.append(handle.lstrip("@"))
            if downloaded_only:
                sql += " AND downloaded_count > 0"
            kind = (content_kind or "all").strip().lower()
            if kind == "stories":
                sql += " AND post_type = 'story'"
            elif kind == "posts":
                sql += " AND post_type != 'story'"
            if starred_keys is not None:
                if not starred_keys:
                    return []
                conds = []
                for key in starred_keys:
                    if ":" in key:
                        s_id, m_id = key.split(":", 1)
                        conds.append("(site_id=? AND member_id=?)")
                        params.extend([s_id, m_id])
                if not conds:
                    return []
                sql += " AND (" + " OR ".join(conds) + ")"
            if query:
                like = f"%{query}%"
                sql += " AND (caption LIKE ? OR caption_zh LIKE ? OR handle LIKE ? OR member_name_zh LIKE ? OR member_name_ja LIKE ?)"
                params.extend([like, like, like, like, like])
            sql += f" ORDER BY {_SQL_POST_SORT_EXPR} DESC, shortcode DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            img_map = self._batch_fetch_child_images("ig_images", "shortcode", [(r["site_id"], r["shortcode"]) for r in rows])
            return [
                self._row_to_ig_post_dict(r, include_images=True, preloaded_images=img_map.get((r["site_id"], r["shortcode"]), []))
                for r in rows
            ]

    def list_downloaded_ig_images(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        limit: int = 120,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = """
                SELECT i.*, p.caption, p.caption_zh, p.handle, p.published_at, p.first_seen_at,
                       p.member_id, p.member_name_ja, p.member_name_zh,
                       p.url AS post_url, p.saved_dir, p.post_type
                FROM ig_images i
                JOIN ig_posts p ON i.site_id = p.site_id AND i.shortcode = p.shortcode
                WHERE i.downloaded = 1 AND i.local_path != ''
            """
            params: list[Any] = []
            if site_id:
                sql += " AND i.site_id=?"
                params.append(site_id)
            if member_id:
                sql += " AND p.member_id=?"
                params.append(member_id)
            sql += f" ORDER BY {_SQL_JOINED_POST_SORT_EXPR} DESC, i.shortcode DESC, i.idx ASC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            result = []
            for r in rows:
                local_path = r["local_path"]
                if not local_path or not os.path.exists(local_path):
                    continue
                item = dict(r)
                item["source"] = "ig"
                result.append(item)
            return result

    # ---- X (Twitter / Third-Party) Posts & Images ----
    def has_x_post(self, site_id: str, tweet_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM x_posts WHERE site_id=? AND tweet_id=?",
                (site_id, tweet_id),
            ).fetchone()
            return row is not None

    def upsert_x_post(self, post: XPost) -> bool:
        """Insert or update an XPost. Returns True if newly discovered."""
        now = self._now()
        with self._lock:
            exists = self.has_x_post(post.site_id, post.tweet_id)
            hashtags_json = json.dumps(post.hashtags, ensure_ascii=False)
            mkeys_json = json.dumps(post.matched_member_keys, ensure_ascii=False)
            mnames_json = json.dumps(post.matched_member_names, ensure_ascii=False)
            img_urls_json = json.dumps(post.image_urls, ensure_ascii=False)
            self._conn.execute(
                """
                INSERT INTO x_posts(
                    site_id, tweet_id, handle, url, author_name, author_avatar,
                    source_type, source_key, source_label, source_thread_title, source_thread_url,
                    text, published_at, hashtags_json, matched_member_keys_json, matched_member_names_json,
                    image_urls_json, image_count, has_video, video_url,
                    likes_count, retweets_count, downloaded_count, saved_dir, first_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(site_id, tweet_id) DO UPDATE SET
                    handle=CASE WHEN excluded.handle != '' THEN excluded.handle ELSE x_posts.handle END,
                    url=CASE WHEN excluded.url != '' THEN excluded.url ELSE x_posts.url END,
                    author_name=CASE WHEN excluded.author_name != '' THEN excluded.author_name ELSE x_posts.author_name END,
                    author_avatar=CASE WHEN excluded.author_avatar != '' THEN excluded.author_avatar ELSE x_posts.author_avatar END,
                    source_type=CASE WHEN excluded.source_type != '' AND x_posts.source_type = 'tag' THEN excluded.source_type ELSE x_posts.source_type END,
                    source_key=CASE WHEN excluded.source_key != '' AND (x_posts.source_key = '' OR excluded.source_type = 'account') THEN excluded.source_key ELSE x_posts.source_key END,
                    source_label=CASE WHEN excluded.source_label != '' AND (x_posts.source_label = '' OR excluded.source_type = 'account') THEN excluded.source_label ELSE x_posts.source_label END,
                    source_thread_title=CASE WHEN excluded.source_thread_title != '' THEN excluded.source_thread_title ELSE x_posts.source_thread_title END,
                    source_thread_url=CASE WHEN excluded.source_thread_url != '' THEN excluded.source_thread_url ELSE x_posts.source_thread_url END,
                    text=CASE WHEN length(excluded.text) > length(x_posts.text) THEN excluded.text ELSE x_posts.text END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE x_posts.published_at END,
                    hashtags_json=CASE WHEN length(excluded.hashtags_json) > 2 THEN excluded.hashtags_json ELSE x_posts.hashtags_json END,
                    matched_member_keys_json=CASE WHEN length(excluded.matched_member_keys_json) > 2 THEN excluded.matched_member_keys_json ELSE x_posts.matched_member_keys_json END,
                    matched_member_names_json=CASE WHEN length(excluded.matched_member_names_json) > 2 THEN excluded.matched_member_names_json ELSE x_posts.matched_member_names_json END,
                    image_urls_json=CASE WHEN excluded.image_count >= x_posts.image_count AND excluded.image_count > 0 THEN excluded.image_urls_json ELSE x_posts.image_urls_json END,
                    image_count=CASE WHEN excluded.image_count > x_posts.image_count THEN excluded.image_count ELSE x_posts.image_count END,
                    has_video=CASE WHEN excluded.has_video = 1 THEN 1 ELSE x_posts.has_video END,
                    video_url=CASE WHEN excluded.video_url != '' THEN excluded.video_url ELSE x_posts.video_url END,
                    likes_count=CASE WHEN excluded.likes_count > 0 THEN excluded.likes_count ELSE x_posts.likes_count END,
                    retweets_count=CASE WHEN excluded.retweets_count > 0 THEN excluded.retweets_count ELSE x_posts.retweets_count END,
                    downloaded_count=CASE WHEN excluded.downloaded_count > x_posts.downloaded_count THEN excluded.downloaded_count ELSE x_posts.downloaded_count END,
                    saved_dir=CASE WHEN excluded.saved_dir != '' THEN excluded.saved_dir ELSE x_posts.saved_dir END
                """,
                (
                    post.site_id,
                    post.tweet_id,
                    post.handle,
                    post.url,
                    post.author_name,
                    post.author_avatar,
                    post.source_type,
                    post.source_key,
                    post.source_label,
                    post.source_thread_title,
                    post.source_thread_url,
                    post.text,
                    post.published_at,
                    hashtags_json,
                    mkeys_json,
                    mnames_json,
                    img_urls_json,
                    len(post.image_urls),
                    1 if post.has_video else 0,
                    post.video_url,
                    int(post.likes_count or 0),
                    int(post.retweets_count or 0),
                    int(post.downloaded_count or 0),
                    post.saved_dir,
                    now,
                ),
            )
            for idx, img_url in enumerate(post.image_urls, start=1):
                self._conn.execute(
                    """
                    INSERT INTO x_images(site_id, tweet_id, idx, url)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(site_id, tweet_id, idx) DO UPDATE SET
                        url=CASE WHEN excluded.url != '' THEN excluded.url ELSE x_images.url END
                    """,
                    (post.site_id, post.tweet_id, idx, img_url),
                )
            self._conn.commit()
            self._invalidate_stats()
            return not exists

    def save_x_downloaded_images(self, post: XPost, items: list[XImageItem], saved_dir: str) -> None:
        now = self._now()
        with self._lock:
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO x_images(
                        site_id, tweet_id, idx, url, local_path, filename, size_bytes, downloaded, error, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(site_id, tweet_id, idx) DO UPDATE SET
                        url=excluded.url,
                        local_path=CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE x_images.local_path END,
                        filename=CASE WHEN excluded.filename != '' THEN excluded.filename ELSE x_images.filename END,
                        size_bytes=CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE x_images.size_bytes END,
                        downloaded=CASE WHEN excluded.downloaded = 1 THEN 1 ELSE x_images.downloaded END,
                        error=excluded.error,
                        downloaded_at=CASE WHEN excluded.downloaded = 1 THEN excluded.downloaded_at ELSE x_images.downloaded_at END
                    """,
                    (
                        post.site_id,
                        post.tweet_id,
                        int(item.idx),
                        item.url,
                        item.local_path,
                        item.filename,
                        int(item.size_bytes or 0),
                        1 if item.downloaded else 0,
                        item.error,
                        now if item.downloaded else "",
                    ),
                )
            dl_cnt = self._conn.execute(
                "SELECT COUNT(*) FROM x_images WHERE site_id=? AND tweet_id=? AND downloaded=1",
                (post.site_id, post.tweet_id),
            ).fetchone()[0]
            self._conn.execute(
                "UPDATE x_posts SET downloaded_count=?, saved_dir=? WHERE site_id=? AND tweet_id=?",
                (dl_cnt, saved_dir, post.site_id, post.tweet_id),
            )
            self._conn.commit()
            self._invalidate_stats()

    def save_x_translation(
        self,
        site_id: str,
        tweet_id: str,
        *,
        text_zh: str,
        translated_blocks: list[dict[str, Any]],
        engine: str,
    ) -> str:
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE x_posts
                SET text_zh=?, translated_blocks_json=?, translated_engine=?, translated_at=?
                WHERE site_id=? AND tweet_id=?
                """,
                (
                    text_zh,
                    json.dumps(translated_blocks, ensure_ascii=False),
                    engine,
                    now,
                    site_id,
                    tweet_id,
                ),
            )
            self._conn.commit()
        return now

    def _row_to_x_post_dict(
        self,
        r: sqlite3.Row,
        include_images: bool = True,
        preloaded_images: list[sqlite3.Row] | None = None,
    ) -> dict[str, Any]:
        d = dict(r)
        d["post_key"] = f"{r['site_id']}:{r['tweet_id']}"
        for jcol, out_key in (
            ("hashtags_json", "hashtags"),
            ("matched_member_keys_json", "matched_member_keys"),
            ("matched_member_names_json", "matched_member_names"),
            ("image_urls_json", "image_urls"),
            ("translated_blocks_json", "translated_blocks"),
        ):
            try:
                d[out_key] = json.loads(d.pop(jcol, "[]") or "[]")
            except Exception:
                d[out_key] = []
        d["has_video"] = bool(d.get("has_video"))
        d["translated"] = bool(d.get("text_zh") or d.get("translated_blocks"))
        if include_images:
            img_rows = (
                preloaded_images
                if preloaded_images is not None
                else self._conn.execute(
                    "SELECT * FROM x_images WHERE site_id=? AND tweet_id=? ORDER BY idx ASC",
                    (r["site_id"], r["tweet_id"]),
                ).fetchall()
            )
            imgs = []
            for ir in img_rows:
                item = dict(ir)
                item["downloaded"] = bool(item.get("downloaded"))
                lp = item["local_path"]
                item["exists"] = bool(lp and os.path.exists(lp))
                imgs.append(item)
            d["images"] = imgs
        return d

    def get_x_post(self, site_id: str, tweet_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM x_posts WHERE site_id=? AND tweet_id=?",
                (site_id, tweet_id),
            ).fetchone()
            if not r:
                return None
            return self._row_to_x_post_dict(r, include_images=True)

    def _build_x_posts_where(
        self,
        site_id: str | None = None,
        source_type: str | None = None,
        source_key: str | None = None,
        member_key: str | None = None,
        has_media: bool = False,
        downloaded_only: bool = False,
        query: str = "",
    ) -> tuple[str, list[Any]]:
        where = "WHERE 1=1"
        params: list[Any] = []
        if site_id:
            where += " AND site_id=?"
            params.append(site_id)
        if source_type in ("account", "tag", "url"):
            where += " AND source_type=?"
            params.append(source_type)
        if source_key:
            sk = source_key.strip()
            if sk.startswith("@"):
                where += " AND (lower(handle)=lower(?) OR lower(source_key)=lower(?))"
                params.extend([sk.lstrip("@"), sk])
            else:
                tag_clean = sk.lstrip("#")
                where += " AND (lower(source_key)=lower(?) OR hashtags_json LIKE ? OR text LIKE ?)"
                params.extend([f"#{tag_clean}", f"%{tag_clean}%", f"%#{tag_clean}%"])
        if member_key:
            where += " AND matched_member_keys_json LIKE ?"
            params.append(f'%"{member_key}"%')
        if has_media:
            where += " AND (image_count > 0 OR has_video = 1)"
        if downloaded_only:
            where += " AND downloaded_count > 0"
        if query:
            like = f"%{query}%"
            where += (
                " AND (text LIKE ? OR text_zh LIKE ? OR handle LIKE ? OR author_name LIKE ?"
                " OR hashtags_json LIKE ? OR matched_member_names_json LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])
        return where, params

    def list_x_posts(
        self,
        site_id: str | None = None,
        source_type: str | None = None,
        source_key: str | None = None,
        member_key: str | None = None,
        has_media: bool = False,
        downloaded_only: bool = False,
        query: str = "",
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            where, params = self._build_x_posts_where(
                site_id=site_id,
                source_type=source_type,
                source_key=source_key,
                member_key=member_key,
                has_media=has_media,
                downloaded_only=downloaded_only,
                query=query,
            )
            sql = f"SELECT * FROM x_posts {where} ORDER BY {_SQL_POST_SORT_EXPR} DESC, tweet_id DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = self._conn.execute(sql, params).fetchall()
            img_map = self._batch_fetch_child_images("x_images", "tweet_id", [(r["site_id"], r["tweet_id"]) for r in rows])
            return [
                self._row_to_x_post_dict(r, include_images=True, preloaded_images=img_map.get((r["site_id"], r["tweet_id"]), []))
                for r in rows
            ]

    def count_x_posts(
        self,
        site_id: str | None = None,
        source_type: str | None = None,
        source_key: str | None = None,
        member_key: str | None = None,
        has_media: bool = False,
        downloaded_only: bool = False,
        query: str = "",
    ) -> int:
        with self._lock:
            where, params = self._build_x_posts_where(
                site_id=site_id,
                source_type=source_type,
                source_key=source_key,
                member_key=member_key,
                has_media=has_media,
                downloaded_only=downloaded_only,
                query=query,
            )
            row = self._conn.execute(f"SELECT COUNT(*) FROM x_posts {where}", params).fetchone()
            return int(row[0]) if row else 0

    def stats(self) -> dict[str, int]:
        now_ts = time.monotonic()
        with self._lock:
            if self._stats_cache is not None and (now_ts - self._stats_cache_ts) < 2.0:
                return dict(self._stats_cache)
            row = self._conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM members WHERE is_active=1),
                    (SELECT COUNT(*) FROM members WHERE is_active=1 AND instagram_handle != ''),
                    (SELECT COUNT(*) FROM posts),
                    (SELECT COUNT(*) FROM posts WHERE downloaded_count > 0),
                    (SELECT COUNT(*) FROM images WHERE downloaded = 1),
                    (SELECT COUNT(*) FROM notifications),
                    (SELECT COUNT(*) FROM tiktok_videos),
                    (SELECT COUNT(*) FROM tiktok_videos WHERE downloaded = 1),
                    (SELECT COUNT(*) FROM youtube_videos),
                    (SELECT COUNT(*) FROM ig_posts),
                    (SELECT COUNT(*) FROM ig_posts WHERE downloaded_count > 0),
                    (SELECT COUNT(*) FROM ig_images WHERE downloaded = 1),
                    (SELECT COUNT(*) FROM x_posts),
                    (SELECT COUNT(*) FROM x_posts WHERE downloaded_count > 0),
                    (SELECT COUNT(*) FROM x_images WHERE downloaded = 1),
                    (SELECT COUNT(*) FROM ig_posts WHERE post_type = 'story')
                """
            ).fetchone()
            res = {
                "members": int(row[0]),
                "ig_members": int(row[1]),
                "posts": int(row[2]),
                "downloaded_posts": int(row[3]),
                "downloaded_images": int(row[4]),
                "notifications": int(row[5]),
                "tiktok_videos": int(row[6]),
                "tiktok_downloaded": int(row[7]),
                "youtube_videos": int(row[8]),
                "ig_posts": int(row[9]),
                "ig_downloaded_posts": int(row[10]),
                "ig_downloaded_images": int(row[11]),
                "x_posts": int(row[12]),
                "x_downloaded_posts": int(row[13]),
                "x_downloaded_images": int(row[14]),
                "ig_stories": int(row[15]),
            }
            self._stats_cache = res
            self._stats_cache_ts = now_ts
            return dict(res)

    def upsert_hinata_message(self, item: Any) -> bool:
        with self._lock:
            existing = self._conn.execute(
                "SELECT msg_id, local_file_path, local_thumb_path, file_downloaded FROM hinata_messages WHERE msg_id = ?",
                (item.msg_id,),
            ).fetchone()
            local_file = item.local_file_path or (existing["local_file_path"] if existing else "")
            local_thumb = item.local_thumb_path or (existing["local_thumb_path"] if existing else "")
            downloaded = int(bool(item.file_downloaded or (existing and existing["file_downloaded"])))
            self._conn.execute(
                """
                INSERT INTO hinata_messages (
                    msg_id, group_id, member_id, msg_type, text, file_url, thumbnail_url,
                    local_file_path, local_thumb_path, file_downloaded, published_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(msg_id) DO UPDATE SET
                    msg_type = excluded.msg_type,
                    text = excluded.text,
                    file_url = CASE WHEN excluded.file_url != '' THEN excluded.file_url ELSE hinata_messages.file_url END,
                    thumbnail_url = CASE WHEN excluded.thumbnail_url != '' THEN excluded.thumbnail_url ELSE hinata_messages.thumbnail_url END,
                    local_file_path = CASE WHEN excluded.local_file_path != '' THEN excluded.local_file_path ELSE hinata_messages.local_file_path END,
                    local_thumb_path = CASE WHEN excluded.local_thumb_path != '' THEN excluded.local_thumb_path ELSE hinata_messages.local_thumb_path END,
                    file_downloaded = MAX(hinata_messages.file_downloaded, excluded.file_downloaded),
                    published_at = excluded.published_at,
                    updated_at = excluded.updated_at
                """,
                (
                    item.msg_id,
                    item.group_id,
                    item.member_id,
                    item.msg_type,
                    item.text,
                    item.file_url,
                    item.thumbnail_url,
                    local_file,
                    local_thumb,
                    downloaded,
                    item.published_at,
                    item.updated_at,
                ),
            )
            self._conn.commit()
            return existing is None

    def list_hinata_messages(
        self,
        group_id: int = 84,
        msg_type: str = "",
        query: str = "",
        limit: int = 60,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM hinata_messages WHERE group_id = ?"
        params: list[Any] = [group_id]
        if msg_type:
            sql += " AND msg_type = ?"
            params.append(msg_type)
        if query:
            sql += " AND text LIKE ?"
            params.append(f"%{query}%")
        sql += " ORDER BY published_at DESC, msg_id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def get_hinata_message(self, msg_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM hinata_messages WHERE msg_id = ?", (msg_id,)).fetchone()
            return dict(row) if row else None

    def save_hinata_message_translation(self, msg_id: int, text_zh: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE hinata_messages SET text_zh = ? WHERE msg_id = ?",
                (text_zh, msg_id),
            )
            self._conn.commit()

    def count_hinata_messages(self, group_id: int = 84) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM hinata_messages WHERE group_id = ?",
                (group_id,),
            ).fetchone()
            return int(row[0]) if row else 0

    def get_oldest_hinata_message_time(self, group_id: int = 84) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT updated_at, published_at FROM hinata_messages WHERE group_id = ? ORDER BY published_at ASC, msg_id ASC LIMIT 1",
                (group_id,),
            ).fetchone()
            if not row:
                return ""
            return str(row["updated_at"] or row["published_at"] or "")

    def get_detailed_stats(self) -> dict[str, Any]:
        with self._lock:
            overview = {
                "members_total": int(self._conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]),
                "members_with_ig": int(self._conn.execute("SELECT COUNT(*) FROM members WHERE instagram_handle != ''").fetchone()[0]),
                "blog_posts": int(self._conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]),
                "blog_images": int(self._conn.execute("SELECT COUNT(*) FROM images WHERE downloaded = 1").fetchone()[0]),
                "ig_posts": int(self._conn.execute("SELECT COUNT(*) FROM ig_posts WHERE post_type != 'story'").fetchone()[0]),
                "ig_stories": int(self._conn.execute("SELECT COUNT(*) FROM ig_posts WHERE post_type = 'story'").fetchone()[0]),
                "ig_images": int(self._conn.execute("SELECT COUNT(*) FROM ig_images WHERE downloaded = 1").fetchone()[0]),
                "tiktok_videos": int(self._conn.execute("SELECT COUNT(*) FROM tiktok_videos").fetchone()[0]),
                "tiktok_downloaded": int(self._conn.execute("SELECT COUNT(*) FROM tiktok_videos WHERE downloaded = 1").fetchone()[0]),
                "youtube_videos": int(self._conn.execute("SELECT COUNT(*) FROM youtube_videos").fetchone()[0]),
                "x_posts": int(self._conn.execute("SELECT COUNT(*) FROM x_posts").fetchone()[0]),
                "x_images": int(self._conn.execute("SELECT COUNT(*) FROM x_images WHERE downloaded = 1").fetchone()[0]),
                "hinata_msg_total": int(self._conn.execute("SELECT COUNT(*) FROM hinata_messages").fetchone()[0]),
                "hinata_msg_text": int(self._conn.execute("SELECT COUNT(*) FROM hinata_messages WHERE msg_type = 'text'").fetchone()[0]),
                "hinata_msg_picture": int(self._conn.execute("SELECT COUNT(*) FROM hinata_messages WHERE msg_type = 'picture'").fetchone()[0]),
                "hinata_msg_video": int(self._conn.execute("SELECT COUNT(*) FROM hinata_messages WHERE msg_type = 'video'").fetchone()[0]),
                "hinata_msg_translated": int(self._conn.execute("SELECT COUNT(*) FROM hinata_messages WHERE text_zh != ''").fetchone()[0]),
            }

            by_site: dict[str, dict[str, int]] = {}
            for sid in ("sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao", "other"):
                by_site[sid] = {
                    "members": 0,
                    "ig_members": 0,
                    "blog_posts": 0,
                    "blog_images": 0,
                    "ig_posts": 0,
                    "ig_stories": 0,
                    "tiktok_videos": 0,
                    "youtube_videos": 0,
                }
            for r in self._conn.execute(
                "SELECT site_id, COUNT(*) AS cnt, SUM(CASE WHEN instagram_handle != '' THEN 1 ELSE 0 END) AS ig_cnt FROM members GROUP BY site_id"
            ).fetchall():
                sid = r["site_id"]
                if sid in by_site:
                    by_site[sid]["members"] = int(r["cnt"] or 0)
                    by_site[sid]["ig_members"] = int(r["ig_cnt"] or 0)
            for r in self._conn.execute("SELECT site_id, COUNT(*) AS cnt FROM posts GROUP BY site_id").fetchall():
                if r["site_id"] in by_site:
                    by_site[r["site_id"]]["blog_posts"] = int(r["cnt"] or 0)
            for r in self._conn.execute("SELECT site_id, COUNT(*) AS cnt FROM images WHERE downloaded = 1 GROUP BY site_id").fetchall():
                if r["site_id"] in by_site:
                    by_site[r["site_id"]]["blog_images"] = int(r["cnt"] or 0)
            for r in self._conn.execute(
                "SELECT site_id, SUM(CASE WHEN post_type != 'story' THEN 1 ELSE 0 END) AS p_cnt, SUM(CASE WHEN post_type = 'story' THEN 1 ELSE 0 END) AS s_cnt FROM ig_posts GROUP BY site_id"
            ).fetchall():
                if r["site_id"] in by_site:
                    by_site[r["site_id"]]["ig_posts"] = int(r["p_cnt"] or 0)
                    by_site[r["site_id"]]["ig_stories"] = int(r["s_cnt"] or 0)
            for r in self._conn.execute("SELECT site_id, COUNT(*) AS cnt FROM tiktok_videos GROUP BY site_id").fetchall():
                if r["site_id"] in by_site:
                    by_site[r["site_id"]]["tiktok_videos"] = int(r["cnt"] or 0)
            for r in self._conn.execute("SELECT site_id, COUNT(*) AS cnt FROM youtube_videos GROUP BY site_id").fetchall():
                if r["site_id"] in by_site:
                    by_site[r["site_id"]]["youtube_videos"] = int(r["cnt"] or 0)

            daily_map: dict[str, dict[str, int]] = {}
            def _bump(day: str, key: str, val: int) -> None:
                if not day or len(day) < 10:
                    return
                d = day[:10]
                if d not in daily_map:
                    daily_map[d] = {"date": d, "blog": 0, "ig_post": 0, "ig_story": 0, "tiktok": 0, "msg": 0}
                daily_map[d][key] += val

            for r in self._conn.execute("SELECT substr(published_at, 1, 10) AS d, COUNT(*) AS cnt FROM posts WHERE published_at != '' GROUP BY d ORDER BY d DESC LIMIT 30").fetchall():
                _bump(r["d"], "blog", int(r["cnt"] or 0))
            for r in self._conn.execute(
                "SELECT substr(published_at, 1, 10) AS d, SUM(CASE WHEN post_type != 'story' THEN 1 ELSE 0 END) AS p_cnt, SUM(CASE WHEN post_type = 'story' THEN 1 ELSE 0 END) AS s_cnt FROM ig_posts WHERE published_at != '' GROUP BY d ORDER BY d DESC LIMIT 30"
            ).fetchall():
                _bump(r["d"], "ig_post", int(r["p_cnt"] or 0))
                _bump(r["d"], "ig_story", int(r["s_cnt"] or 0))
            for r in self._conn.execute("SELECT substr(published_at, 1, 10) AS d, COUNT(*) AS cnt FROM tiktok_videos WHERE published_at != '' GROUP BY d ORDER BY d DESC LIMIT 30").fetchall():
                _bump(r["d"], "tiktok", int(r["cnt"] or 0))
            for r in self._conn.execute("SELECT substr(published_at, 1, 10) AS d, COUNT(*) AS cnt FROM hinata_messages WHERE published_at != '' GROUP BY d ORDER BY d DESC LIMIT 30").fetchall():
                _bump(r["d"], "msg", int(r["cnt"] or 0))

            daily_trend = sorted(daily_map.values(), key=lambda x: x["date"], reverse=True)[:14]
            daily_trend.reverse()

            top_members = [
                dict(r)
                for r in self._conn.execute(
                    """
                    SELECT
                        m.site_id,
                        m.member_id,
                        m.name_ja,
                        m.name_zh,
                        m.instagram_handle,
                        (SELECT COUNT(*) FROM posts p WHERE p.site_id = m.site_id AND p.member_id = m.member_id) AS blog_count,
                        (SELECT COUNT(*) FROM ig_posts ip WHERE ip.site_id = m.site_id AND ip.member_id = m.member_id AND ip.post_type != 'story') AS ig_post_count,
                        (SELECT COUNT(*) FROM ig_posts ip WHERE ip.site_id = m.site_id AND ip.member_id = m.member_id AND ip.post_type = 'story') AS ig_story_count
                    FROM members m
                    ORDER BY (blog_count + ig_post_count + ig_story_count) DESC
                    LIMIT 15
                    """
                ).fetchall()
            ]

            hourly_dist = [{"hour": h, "blog": 0, "ig_post": 0, "ig_story": 0, "tiktok": 0, "msg": 0, "total": 0} for h in range(24)]
            weekday_dist = [{"weekday": w, "label": lbl, "total": 0} for w, lbl in enumerate(("周一", "周二", "周三", "周四", "周五", "周六", "周日"))]
            heat_grid = [[0 for _ in range(24)] for _ in range(7)]

            from datetime import datetime, timedelta

            def _record_dt(raw: str, key: str, utc_offset_hours: int = 0) -> None:
                s = (raw or "").strip()
                if len(s) < 13:
                    return
                try:
                    if "T" in s:
                        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                    else:
                        dt = datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
                    if utc_offset_hours:
                        dt = dt + timedelta(hours=utc_offset_hours)
                    hr = dt.hour
                    wd = dt.weekday()
                    hourly_dist[hr][key] += 1
                    hourly_dist[hr]["total"] += 1
                    weekday_dist[wd]["total"] += 1
                    heat_grid[wd][hr] += 1
                except Exception:
                    pass

            for r in self._conn.execute("SELECT published_at FROM posts WHERE published_at != ''").fetchall():
                _record_dt(r["published_at"], "blog", utc_offset_hours=1)
            for r in self._conn.execute("SELECT published_at, post_type FROM ig_posts WHERE published_at != ''").fetchall():
                _record_dt(r["published_at"], "ig_story" if r["post_type"] == "story" else "ig_post", utc_offset_hours=1)
            for r in self._conn.execute("SELECT published_at FROM tiktok_videos WHERE published_at != ''").fetchall():
                _record_dt(r["published_at"], "tiktok", utc_offset_hours=1)
            for r in self._conn.execute("SELECT published_at FROM hinata_messages WHERE published_at != ''").fetchall():
                _record_dt(r["published_at"], "msg", utc_offset_hours=9)

            from .aliases import get_member_generation

            gen_map: dict[tuple[str, str], dict[str, Any]] = {}
            all_member_rows = self._conn.execute(
                """
                SELECT
                    m.site_id,
                    m.member_id,
                    m.name_ja,
                    m.name_zh,
                    m.instagram_handle,
                    (SELECT COUNT(*) FROM posts p WHERE p.site_id = m.site_id AND p.member_id = m.member_id) AS blog_count,
                    (SELECT COUNT(*) FROM ig_posts ip WHERE ip.site_id = m.site_id AND ip.member_id = m.member_id AND ip.post_type != 'story') AS ig_post_count,
                    (SELECT COUNT(*) FROM ig_posts ip WHERE ip.site_id = m.site_id AND ip.member_id = m.member_id AND ip.post_type = 'story') AS ig_story_count
                FROM members m
                """
            ).fetchall()
            for r in all_member_rows:
                sid = r["site_id"]
                gen = get_member_generation(sid, r["name_ja"] or "", r["name_zh"] or "")
                gkey = (sid, gen)
                if gkey not in gen_map:
                    gen_map[gkey] = {
                        "site_id": sid,
                        "generation": gen,
                        "members": 0,
                        "ig_members": 0,
                        "blog_posts": 0,
                        "ig_posts": 0,
                        "ig_stories": 0,
                    }
                g = gen_map[gkey]
                g["members"] += 1
                if (r["instagram_handle"] or "").strip():
                    g["ig_members"] += 1
                g["blog_posts"] += int(r["blog_count"] or 0)
                g["ig_posts"] += int(r["ig_post_count"] or 0)
                g["ig_stories"] += int(r["ig_story_count"] or 0)

            site_order = {"sakurazaka46": 0, "hinatazaka46": 1, "nogizaka46": 2, "bokuao": 3}
            by_generation = sorted(
                gen_map.values(),
                key=lambda x: (site_order.get(x["site_id"], 9), x["generation"]),
            )

            # 1) Top photo-rich members (downloaded blog + IG images)
            photo_kings = [
                dict(r)
                for r in self._conn.execute(
                    """
                    SELECT
                        m.site_id,
                        m.member_id,
                        m.name_ja,
                        m.name_zh,
                        (SELECT COUNT(*) FROM images im JOIN posts p ON im.site_id=p.site_id AND im.post_id=p.post_id WHERE p.site_id=m.site_id AND p.member_id=m.member_id AND im.downloaded=1) AS blog_imgs,
                        (SELECT COUNT(*) FROM ig_images igi JOIN ig_posts igp ON igi.site_id=igp.site_id AND igi.shortcode=igp.shortcode WHERE igp.site_id=m.site_id AND igp.member_id=m.member_id AND igi.downloaded=1) AS ig_imgs
                    FROM members m
                    ORDER BY (blog_imgs + ig_imgs) DESC
                    LIMIT 8
                    """
                ).fetchall()
                if (int(r["blog_imgs"] or 0) + int(r["ig_imgs"] or 0)) > 0
            ]

            # 2) Night owls (JST 23:00-04:59) & Early birds (JST 06:00-10:59)
            night_map: dict[tuple[str, str], dict[str, Any]] = {}
            early_map: dict[tuple[str, str], dict[str, Any]] = {}
            member_lookup = {(r["site_id"], r["member_id"]): (r["name_zh"] or r["name_ja"]) for r in all_member_rows}
            for tbl, col in (("posts", "published_at"), ("ig_posts", "published_at")):
                for r in self._conn.execute(f"SELECT site_id, member_id, {col} AS dt FROM {tbl} WHERE {col} != '' AND member_id != '' AND member_id != 'official_ig'").fetchall():
                    s = (r["dt"] or "").strip()
                    if len(s) < 16:
                        continue
                    try:
                        jst = datetime.strptime(s[:16], "%Y-%m-%d %H:%M") + timedelta(hours=1)
                    except Exception:
                        continue
                    mk = (r["site_id"], r["member_id"])
                    if mk not in member_lookup:
                        continue
                    if jst.hour >= 23 or jst.hour < 5:
                        rec = night_map.setdefault(mk, {"site_id": mk[0], "member_id": mk[1], "name": member_lookup[mk], "count": 0})
                        rec["count"] += 1
                    elif 6 <= jst.hour < 11:
                        rec = early_map.setdefault(mk, {"site_id": mk[0], "member_id": mk[1], "name": member_lookup[mk], "count": 0})
                        rec["count"] += 1
            night_owls = sorted(night_map.values(), key=lambda x: x["count"], reverse=True)[:6]
            early_birds = sorted(early_map.values(), key=lambda x: x["count"], reverse=True)[:6]

            # 3) Trending hashtags across IG posts & TikTok titles
            import re as _re
            tag_counts: dict[str, int] = {}
            stop_tags = {
                "乃木坂46", "櫻坂46", "桜坂46", "日向坂46", "僕青", "僕が見たかった青空",
                "nogizaka46", "sakurazaka46", "hinatazaka46", "bokuao",
            }
            for txt_row in (
                self._conn.execute("SELECT caption AS t FROM ig_posts WHERE caption != '' AND site_id != 'following'").fetchall()
                + self._conn.execute("SELECT title AS t FROM tiktok_videos WHERE title != ''").fetchall()
            ):
                for tag in _re.findall(r"#([^\s#\[\]【】()（）,，。!！?？]+)", txt_row["t"] or ""):
                    clean_t = tag.strip()
                    if len(clean_t) < 2 or clean_t.lower() in stop_tags or clean_t in stop_tags:
                        continue
                    tag_counts[clean_t] = tag_counts.get(clean_t, 0) + 1
            trending_hashtags = [
                {"tag": k, "count": v}
                for k, v in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True)[:18]
            ]

            # 4) Hinatazaka MSG (Ohno Manami) personal insights
            msg_rows = self._conn.execute("SELECT published_at, msg_type, text FROM hinata_messages").fetchall()
            msg_days: set[str] = set()
            msg_text_lens: list[int] = []
            msg_hours = [0] * 24
            for mr in msg_rows:
                raw_dt = (mr["published_at"] or "").strip()
                if len(raw_dt) >= 16 and "T" in raw_dt:
                    try:
                        jst = datetime.fromisoformat(raw_dt.replace("Z", "+00:00")) + timedelta(hours=9)
                        msg_days.add(jst.strftime("%Y-%m-%d"))
                        msg_hours[jst.hour] += 1
                    except Exception:
                        pass
                t_val = (mr["text"] or "").strip()
                if t_val:
                    msg_text_lens.append(len(t_val))
            msg_peak_hour = max(range(24), key=lambda h: msg_hours[h]) if any(msg_hours) else 0
            msg_insights = {
                "active_days": len(msg_days),
                "avg_per_day": round(len(msg_rows) / max(1, len(msg_days)), 1) if msg_rows else 0.0,
                "avg_text_len": round(sum(msg_text_lens) / max(1, len(msg_text_lens))) if msg_text_lens else 0,
                "peak_hour_jst": msg_peak_hour,
                "peak_hour_count": msg_hours[msg_peak_hour],
            }

            heatmap_7x24 = [[h, w, heat_grid[w][h]] for w in range(7) for h in range(24)]
            today_str = datetime.now().strftime("%Y-%m-%d")
            today_row = daily_map.get(today_str, {"blog": 0, "ig_post": 0, "ig_story": 0, "tiktok": 0, "msg": 0})
            recent_7 = sorted(daily_map.values(), key=lambda x: x["date"], reverse=True)[:7]
            avg_7d_total = round(
                sum((d["blog"] + d["ig_post"] + d["ig_story"] + d["tiktok"] + d["msg"]) for d in recent_7)
                / max(1, len(recent_7)),
                1,
            )
            today_total = int(
                today_row.get("blog", 0)
                + today_row.get("ig_post", 0)
                + today_row.get("ig_story", 0)
                + today_row.get("tiktok", 0)
                + today_row.get("msg", 0)
            )

            return {
                "overview": overview,
                "by_site": by_site,
                "by_generation": by_generation,
                "daily_trend": daily_trend,
                "top_members": top_members,
                "hourly_distribution": hourly_dist,
                "weekday_distribution": weekday_dist,
                "heatmap_7x24": heatmap_7x24,
                "today_pulse": {
                    "date": today_str,
                    "total": today_total,
                    "avg_7d": avg_7d_total,
                    "blog": int(today_row.get("blog", 0)),
                    "ig_post": int(today_row.get("ig_post", 0)),
                    "ig_story": int(today_row.get("ig_story", 0)),
                    "tiktok": int(today_row.get("tiktok", 0)),
                    "msg": int(today_row.get("msg", 0)),
                },
                "photo_kings": photo_kings,
                "night_owls": night_owls,
                "early_birds": early_birds,
                "trending_hashtags": trending_hashtags,
                "msg_insights": msg_insights,
            }
