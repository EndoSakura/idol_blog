"""Unified BlogService facade tying providers, Chinese alias resolver, storage, downloader, monitor, and notifier."""
from __future__ import annotations

import logging
import os
import random
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .aliases import MemberMatch, enrich_member, lookup_builtin_meta, search_members
from .cache import DiskCache, GB
from .clipboard import copy_files_to_clipboard
from .config import ConfigManager, DEFAULT_CACHE_DIR, resolve_project_path
from .downloader import ImageDownloader
from .http_client import HttpClient
from .instagram import (
    OFFICIAL_GROUP_IG_ACCOUNTS,
    InstagramClient,
    clean_ig_handle,
    parse_ig_post_url,
    parse_ig_story_url,
)
from .models import (
    BlogPost,
    BlogSummary,
    DownloadResult,
    IgDownloadResult,
    IgImageItem,
    IgPost,
    MemberInfo,
    XDownloadResult,
    XImageItem,
    XPost,
)
from .monitor import BlogMonitor
from .notifier import EventBus, Notifier
from .providers import BaseBlogProvider, PROVIDER_CLASSES, build_providers
from .storage import Storage, normalize_sort_time
from .tiktok import (
    TIKTOK_ACCOUNTS,
    TikTokClient,
    TikTokVideo,
    extract_hashtags,
    extract_tiktok_timestamp,
    match_members_in_caption,
)
from .translator import BlogTranslator
from .x_client import (
    DEFAULT_X_SOURCES,
    XClient,
    clean_x_handle,
    clean_x_tag,
    infer_site_id_for_tweet,
    parse_x_status_url,
)
from .youtube import YOUTUBE_CHANNELS, YouTubeClient, YouTubeVideo

logger = logging.getLogger(__name__)


class BlogService:
    @staticmethod
    def _effective_proxy(url: str, enabled: Any) -> str:
        """Return the proxy actually used: the address only when the master switch is on.

        `enabled is None` means the setting predates the switch, so a configured address
        keeps working (backward compatible with existing config files).
        """
        url = (url or "").strip()
        if enabled is None:
            return url
        return url if bool(enabled) else ""

    def __init__(
        self,
        config_path: Path | str | None = None,
        db_path: Path | str | None = None,
        cache_dir: Path | str | None = None,
    ) -> None:
        self.config = ConfigManager(config_path)
        cache_cfg = self.config.get("cache", default={}) or {}
        if cache_dir is not None:
            resolved_cache_dir = Path(cache_dir)
        else:
            env_cache = os.environ.get("SAKAMICHI_CACHE_DIR", "").strip()
            cfg_dir_str = str(cache_cfg.get("dir") or "").strip()
            if env_cache:
                resolved_cache_dir = resolve_project_path(env_cache, DEFAULT_CACHE_DIR)
            elif (config_path is not None or db_path is not None) and (
                not cfg_dir_str
                or cfg_dir_str.replace("\\", "/") == "data/cache"
                or Path(cfg_dir_str) == DEFAULT_CACHE_DIR
            ):
                # Keep isolated test instances inside their own temp folder rather than touching global cache
                base_dir = Path(db_path).parent if db_path is not None else Path(config_path).parent
                resolved_cache_dir = base_dir / "cache"
            else:
                resolved_cache_dir = resolve_project_path(cfg_dir_str, DEFAULT_CACHE_DIR)

        max_gb = max(0.1, min(float(cache_cfg.get("max_size_gb", 10.0)), 200.0))
        self.cache = DiskCache(
            cache_dir=resolved_cache_dir,
            max_bytes=int(max_gb * GB),
            enabled=bool(cache_cfg.get("enabled", True)),
        )
        self.http = HttpClient(
            proxy=self._effective_proxy(
                str(self.config.get("http_proxy", default="") or ""),
                self.config.get("proxy_enabled", default=None),
            ),
            timeout=float(self.config.get("request_timeout", default=20)),
            cache=self.cache,
            cache_config=cache_cfg,
            proxy_hosts=self.config.get("proxy_hosts", default=None),
        )
        self.storage = Storage(db_path)
        self.event_bus = EventBus()
        self.providers: dict[str, BaseBlogProvider] = build_providers(
            self.http,
            enabled_sites=self.config.get("enabled_sites", default=None),
        )
        self.downloader = ImageDownloader(self.http, self.config)
        self.tiktok = TikTokClient(self.http, self.config)
        self.youtube = YouTubeClient(self.http, self.config)
        self.instagram = InstagramClient(self.http, self.config)
        from .hinata_msg import HinataMsgClient

        self.hinata_msg = HinataMsgClient(self.config, self.http)
        self.instagram._risk_cb = self.record_risk
        self.tiktok._risk_cb = self.record_risk
        self.hinata_msg._risk_cb = self.record_risk
        self.x_client = XClient(self.http, self.config)
        from .live_events import LiveScheduleFetcher

        self.live_fetcher = LiveScheduleFetcher(self.http, self.config)
        self.translator = BlogTranslator(self.http, self.config)
        self.notifier = Notifier(self.config, self.http, self.event_bus)
        self.monitor = BlogMonitor(self)
        self._post_locks_guard = threading.Lock()
        self._post_locks: dict[str, threading.Lock] = {}
        self._tab_refresh_lock = threading.Lock()
        self._tab_refresh_inflight: set[str] = set()
        self._tab_refresh_last_ts: dict[str, float] = {}
        self._tab_refresh_global_ts: float = 0.0

    def record_risk(self, platform: str, kind: str, detail: str = "") -> None:
        try:
            self.storage.record_risk_event(platform, kind, detail)
        except Exception:
            pass

    def _get_post_lock(self, site_id: str, post_id: str) -> threading.Lock:
        key = f"{site_id}:{post_id}"
        with self._post_locks_guard:
            lock = self._post_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._post_locks[key] = lock
            return lock

    def close(self) -> None:
        self.monitor.stop()
        self.event_bus.close_all()
        self.storage.close()
        self.cache.close()

    def get_cache_stats(self) -> dict[str, Any]:
        return self.cache.stats()

    def clear_cache(self, category: str | None = None, expired_only: bool = False) -> dict[str, Any]:
        return self.cache.clear(category=category, expired_only=expired_only)

    def sites_info(self) -> list[dict[str, Any]]:
        return [p.site_info.to_dict() for p in self.providers.values()]

    def guess_zh_name(self, name_ja: str) -> str:
        zh, _ = lookup_builtin_meta(name_ja)
        return zh

    def enrich_member_in_place(self, member: MemberInfo) -> MemberInfo:
        custom_aliases = self.config.get("custom_aliases", default={}) or {}
        starred = set(self.config.get("starred_members", default=[]) or [])
        custom_ig = self.config.get("custom_ig_handles", default={}) or {}
        override_ig = str(custom_ig.get(member.member_key) or "").strip()
        if override_ig:
            member.instagram_handle = override_ig
        return enrich_member(member, custom_aliases=custom_aliases, starred_keys=starred)

    # ---- Members ----
    def ensure_members_loaded(self) -> list[MemberInfo]:
        members = self.list_members()
        if not members:
            self.sync_members(fetch_avatars=True)
            members = self.list_members()
        return members

    def sync_members(
        self,
        site_id: str | None = None,
        fetch_avatars: bool = True,
        force_refresh: bool = False,
    ) -> list[MemberInfo]:
        synced: list[MemberInfo] = []
        targets = [self.providers[site_id]] if site_id and site_id in self.providers else list(self.providers.values())
        for provider in targets:
            try:
                mems = provider.sync_members(fetch_avatars=fetch_avatars, bypass_cache=force_refresh)
                for m in mems:
                    self.enrich_member_in_place(m)
                if mems:
                    self.storage.upsert_members(mems, mark_missing_inactive=True)
                synced.extend(mems)
            except Exception as exc:
                logger.warning("Failed syncing members for %s: %s", provider.site_id, exc)
        # Enrich birthday, height, blood_type, birthplace, constellation for Sakurazaka/Hinatazaka/Bokuao
        if fetch_avatars and synced:
            need_prof = [m for m in synced if m.site_id != "nogizaka46" and (force_refresh or not m.birthday or not m.height_cm)]
            if need_prof:
                try:
                    prof_map = self.instagram.discover_profiles_batch(need_prof, bypass_cache=force_refresh)
                    if prof_map:
                        self.storage.update_member_profiles(prof_map)
                        for m in synced:
                            p = prof_map.get((m.site_id, m.member_id))
                            if p:
                                m.birthday = p.get("birthday") or m.birthday
                                m.height_cm = float(p.get("height_cm") or m.height_cm or 0.0)
                                m.blood_type = p.get("blood_type") or m.blood_type
                                m.birthplace = p.get("birthplace") or m.birthplace
                                m.constellation = p.get("constellation") or m.constellation
                except Exception as exc:
                    logger.debug("Member profile enrichment skipped: %s", exc)
        return synced

    def list_members(self, site_id: str | None = None, starred_only: bool = False) -> list[MemberInfo]:
        members = self.storage.list_members(site_id=site_id, active_only=True)
        for m in members:
            self.enrich_member_in_place(m)
        if starred_only:
            members = [m for m in members if m.starred]
        return members

    def search_member(self, query: str, site_id: str | None = None, limit: int = 15) -> list[MemberMatch]:
        members = self.ensure_members_loaded()
        return search_members(query, members, site_id=site_id, limit=limit)

    def resolve_member_strict(self, query: str, site_id: str | None = None) -> tuple[MemberInfo | None, list[MemberMatch]]:
        """
        Resolve a user query (Chinese name, nickname, short name, Japanese name, or site:id)
        into a single unambiguous member, or return top candidate matches for disambiguation.
        """
        q = (query or "").strip()
        if not q:
            return None, []
        # Direct member_key syntax e.g. "sakurazaka46:69"
        if ":" in q:
            s_id, m_id = q.split(":", 1)
            mem = self.storage.get_member(s_id, m_id)
            if mem:
                self.enrich_member_in_place(mem)
                return mem, [MemberMatch(member=mem, score=200, matched_term=q)]

        matches = self.search_member(q, site_id=site_id, limit=10)
        if not matches:
            return None, []
        if len(matches) == 1:
            return matches[0].member, matches
        # If top match is decisively better than #2 (exact vs partial, or >= 15 pts higher), pick it automatically
        top, second = matches[0], matches[1]
        if top.score >= 100 and second.score < 100:
            return top.member, matches
        if top.score - second.score >= 15:
            return top.member, matches
        return None, matches

    def toggle_star(self, member_key: str, starred: bool) -> list[str]:
        return self.config.set_starred(member_key, starred)

    def set_member_aliases(self, member_key: str, aliases: list[str]) -> list[str]:
        return self.config.set_custom_aliases(member_key, aliases)

    def set_member_ig_handle(self, member_key: str, handle: str) -> str:
        saved = self.config.set_custom_ig_handle(member_key, handle)
        if ":" in member_key:
            s_id, m_id = member_key.split(":", 1)
            self.storage.update_member_instagram_handles({(s_id, m_id): saved})
        return saved

    def get_member_hub(self, site_id: str, member_id: str) -> dict[str, Any]:
        """Aggregate all content (blog, Instagram, local photos, TikTok, YouTube) for a member's dedicated page."""
        member = self.storage.get_member(site_id, member_id)
        if not member:
            self.ensure_members_loaded()
            member = self.storage.get_member(site_id, member_id)
        if not member:
            raise ValueError(f"未找到成员: {site_id}:{member_id}")
        self.enrich_member_in_place(member)

        posts = self.storage.list_posts(site_id=site_id, member_id=member_id, limit=40)
        ig_posts = self.storage.list_ig_posts(site_id=site_id, member_id=member_id, content_kind="posts", limit=40)
        ig_stories = self.storage.list_ig_posts(site_id=site_id, member_id=member_id, content_kind="stories", limit=30)
        if not ig_posts and not ig_stories and member.instagram_handle:
            ig_posts = self.storage.list_ig_posts(handle=member.instagram_handle, content_kind="posts", limit=40)
            ig_stories = self.storage.list_ig_posts(handle=member.instagram_handle, content_kind="stories", limit=30)

        blog_imgs = self.storage.list_downloaded_images(site_id=site_id, member_id=member_id, limit=80)
        ig_imgs = self.storage.list_downloaded_ig_images(site_id=site_id, member_id=member_id, limit=80)
        combined_images = self.storage.list_combined_downloaded_images(
            site_id=site_id,
            member_id=member_id,
            limit=120,
        )

        tiktok_videos = self.storage.list_tiktok_videos(site_id=site_id, member_key=member.member_key, limit=40)
        youtube_videos = self.storage.list_youtube_videos(site_id=site_id, member_key=member.member_key, limit=40)

        official_profile = self.instagram.official_profile_url(member)
        blog_dir = next((p.get("saved_dir") for p in posts if p.get("saved_dir") and Path(p["saved_dir"]).exists()), "")
        ig_dir = next(
            (p.get("saved_dir") for p in (*ig_posts, *ig_stories) if p.get("saved_dir") and Path(p["saved_dir"]).exists()),
            "",
        )
        # Resolve parent member folder (e.g. downloads/樱坂46/山下瞳月) when available
        blog_member_dir = str(Path(blog_dir).parent) if blog_dir else ""
        if ig_dir:
            p_ig = Path(ig_dir)
            ig_member_dir = str(p_ig.parent.parent if p_ig.parent.name == "Stories" else p_ig.parent)
        else:
            ig_member_dir = ""

        return {
            "member": {
                **member.to_dict(),
                "official_profile_url": official_profile,
                "ig_profile_url": f"https://www.instagram.com/{member.instagram_handle}/" if member.instagram_handle else "",
                "blog_member_dir": blog_member_dir,
                "ig_member_dir": ig_member_dir,
            },
            "counts": {
                "posts": len(posts),
                "ig_posts": len(ig_posts) + len(ig_stories),
                "ig_stories": len(ig_stories),
                "blog_images": len(blog_imgs),
                "ig_images": len(ig_imgs),
                "total_images": len(combined_images),
                "tiktok_videos": len(tiktok_videos),
                "youtube_videos": len(youtube_videos),
            },
            "posts": posts,
            "ig_posts": ig_posts,
            "ig_stories": ig_stories,
            "images": combined_images[:120],
            "tiktok_videos": tiktok_videos,
            "youtube_videos": youtube_videos,
        }

    def sync_member_blog_list(
        self,
        site_id: str,
        member_id: str,
        pages: int = 2,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Pull recent blog summaries for a single member from her official blog page."""
        provider = self.providers.get(site_id)
        if not provider:
            raise ValueError(f"未知或未启用的站点: {site_id}")
        member = self.storage.get_member(site_id, member_id)
        if not member:
            raise ValueError(f"未找到成员: {site_id}:{member_id}")
        self.enrich_member_in_place(member)

        pages = max(1, min(int(pages), 5))
        fetched = 0
        new_count = 0
        seen: set[str] = set()
        for page in range(pages):
            batch = provider.fetch_member_posts(member_id, page=page, bypass_cache=force_refresh)
            if not batch:
                break
            added = 0
            for item in batch:
                if item.post_id in seen:
                    continue
                seen.add(item.post_id)
                if not item.member_id:
                    item.member_id = member.member_id
                if not item.member_name_ja:
                    item.member_name_ja = member.name_ja
                if self.storage.upsert_summary(item, member_name_zh=member.name_zh):
                    new_count += 1
                fetched += 1
                added += 1
            if added == 0:
                break
        return {"ok": True, "fetched": fetched, "new_count": new_count}

    def auto_sync_member_hub(
        self,
        site_id: str,
        member_id: str,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """
        Automatically refresh a member's latest official blog list AND Instagram posts in parallel
        when the user enters her dedicated profile page, returning the updated hub payload directly.
        """
        member = self.storage.get_member(site_id, member_id)
        if not member:
            self.ensure_members_loaded()
            member = self.storage.get_member(site_id, member_id)
        if not member:
            raise ValueError(f"未找到成员: {site_id}:{member_id}")
        self.enrich_member_in_place(member)

        blog_res: dict[str, Any] = {"fetched": 0, "new_count": 0}
        ig_res: dict[str, Any] = {
            "handle": member.instagram_handle,
            "fetched": 0,
            "new_count": 0,
            "stories_fetched": 0,
            "stories_new": 0,
        }
        errors: list[str] = []

        def _sync_blogs() -> None:
            if site_id not in self.providers:
                return
            try:
                r = self.sync_member_blog_list(site_id, member_id, pages=1, force_refresh=force_refresh)
                blog_res["fetched"] = r.get("fetched", 0)
                blog_res["new_count"] = r.get("new_count", 0)
            except Exception as exc:
                errors.append(f"博客同步: {exc}")
                logger.debug("auto_sync_member_hub blog(%s:%s) failed: %s", site_id, member_id, exc)

        def _sync_ig() -> None:
            try:
                handle = self._resolve_member_ig_handle(member)
                ig_res["handle"] = handle
                if not handle:
                    return
                posts = self.instagram.fetch_user_posts(
                    handle,
                    site_id=member.site_id,
                    member_id=member.member_id,
                    member_name_ja=member.name_ja,
                    member_name_zh=member.name_zh,
                    bypass_cache=force_refresh,
                )
                new_cnt = 0
                for p in posts:
                    if self.storage.upsert_ig_post(p):
                        new_cnt += 1
                ig_res["fetched"] = len(posts)
                ig_res["new_count"] = new_cnt
            except Exception as exc:
                errors.append(f"IG 同步: {exc}")
                logger.debug("auto_sync_member_hub ig(%s:%s) failed: %s", site_id, member_id, exc)

            if bool(self.config.get("instagram", "stories_enabled", default=False)) and ig_res.get("handle"):
                try:
                    stories = self.instagram.fetch_user_stories(
                        ig_res["handle"],
                        site_id=member.site_id,
                        member_id=member.member_id,
                        member_name_ja=member.name_ja,
                        member_name_zh=member.name_zh,
                        bypass_cache=force_refresh,
                    )
                    auto_dl_s = bool(self.config.get("instagram", "auto_download_stories", default=False))
                    s_new = 0
                    for s_item in stories:
                        is_s_new = self.storage.upsert_ig_post(s_item)
                        if is_s_new:
                            s_new += 1
                        if auto_dl_s and (is_s_new or not self._is_ig_story_archived(s_item.site_id, s_item.shortcode)):
                            try:
                                self.grab_ig_post(s_item.site_id, s_item.shortcode)
                            except Exception as exc_dl:
                                logger.debug("auto_sync_member_hub story dl(%s:%s) failed: %s", s_item.site_id, s_item.shortcode, exc_dl)
                    ig_res["stories_fetched"] = len(stories)
                    ig_res["stories_new"] = s_new
                except Exception as exc_s:
                    logger.debug("auto_sync_member_hub ig stories(%s:%s) failed: %s", site_id, member_id, exc_s)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_sync_blogs)
            f2 = pool.submit(_sync_ig)
            f1.result()
            f2.result()

        hub = self.get_member_hub(site_id, member_id)
        return {
            "ok": True,
            "blog": blog_res,
            "ig": ig_res,
            "errors": errors,
            "hub": hub,
        }

    # ---- Posts & Image Grabbing ----
    def record_global_blog_frontier(
        self,
        site_id: str,
        summaries: list[BlogSummary],
        *,
        archive_page: int | None = None,
    ) -> str:
        """
        Track each group's oldest continuously-fetched global timeline timestamp (`blog_global_frontier:{site_id}`)
        and highest contiguous archive page (`blog_global_page:{site_id}`), so global feeds stay complete across
        all members without leaking isolated single-member historical posts ahead of other members.
        """
        norm_dates = [
            normalize_sort_time(s.published_at)
            for s in summaries
            if (s.published_at or "").strip()
        ]
        norm_dates = [d for d in norm_dates if d]
        cur_frontier = self.storage.get_state(f"blog_global_frontier:{site_id}", "")
        new_frontier = cur_frontier
        if norm_dates:
            oldest_in_batch = min(norm_dates)
            if not cur_frontier or oldest_in_batch < cur_frontier:
                new_frontier = oldest_in_batch
                self.storage.set_state(f"blog_global_frontier:{site_id}", new_frontier)
        if archive_page is not None:
            page_key = f"blog_global_page:{site_id}"
            raw_prev = self.storage.get_state(page_key, "")
            prev_page = int(raw_prev) if raw_prev.lstrip("-").isdigit() else -1
            if archive_page > prev_page:
                self.storage.set_state(page_key, str(archive_page))
        return new_frontier

    def get_effective_blog_frontier(self, site_id: str | None = None) -> str | None:
        """
        Return the contiguous global timeline lower-bound for `site_id` (or across all enabled sites when None).
        Returns None if frontier hasn't been initialized yet (e.g. brand-new DB / unit tests).
        """
        if site_id:
            val = self.storage.get_state(f"blog_global_frontier:{site_id}", "")
            return val or None
        frontiers = [
            self.storage.get_state(f"blog_global_frontier:{sid}", "")
            for sid in self.providers.keys()
        ]
        recorded = [f for f in frontiers if f]
        if not recorded:
            return None
        # For "全部团体", use the newest (shallowest) frontier among recorded sites so all groups stay balanced!
        return max(recorded)

    def _next_archive_page_for_site(self, site_id: str) -> int:
        raw = self.storage.get_state(f"blog_global_page:{site_id}", "")
        if raw.lstrip("-").isdigit():
            return int(raw) + 1
        # Hinatazaka's lightweight page=0 TOP_URL only has 12 cards; archive page 0 (LIST_URL&page=0) has full 1..20!
        if site_id == "hinatazaka46":
            return 0
        # Other providers' page=0 already fetched the full first page; next archive page is 1
        return 1 if self.storage.get_state(f"blog_global_frontier:{site_id}", "") else 0

    def _fetch_one_blog_archive_page(self, site_id: str) -> tuple[int, int, bool]:
        """
        Fetch the next contiguous official archive page for `site_id`, persist to SQLite + 6h DiskCache.
        Returns (fetched_count, new_count, exhausted).
        """
        provider = self.providers.get(site_id)
        if not provider:
            return 0, 0, True
        next_page = self._next_archive_page_for_site(site_id)
        # Historical archive pages change slowly; cache for 6 hours to keep gateway requests super low!
        archive_ttl = 6 * 3600.0
        summaries, member_hints = provider.fetch_archive_page(
            page=next_page,
            bypass_cache=False,
            cache_ttl=archive_ttl,
        )
        if member_hints and next_page <= 0:
            for m in member_hints:
                self.enrich_member_in_place(m)
            self.storage.upsert_members(member_hints, mark_missing_inactive=False)

        if not summaries:
            self.storage.set_state(f"blog_global_exhausted:{site_id}", "1")
            return 0, 0, True

        new_count = 0
        for s in summaries:
            mem = self.storage.get_member(site_id, s.member_id) if s.member_id else None
            zh = mem.name_zh if mem else self.guess_zh_name(s.member_name_ja)
            if self.storage.upsert_summary(s, member_name_zh=zh):
                new_count += 1
        self.record_global_blog_frontier(site_id, summaries, archive_page=next_page)
        self.storage.set_state(f"blog_global_exhausted:{site_id}", "0")
        return len(summaries), new_count, False

    def get_blog_feed(
        self,
        *,
        site_id: str | None = None,
        member_id: str | None = None,
        starred_only: bool = False,
        downloaded_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return strictly chronological blog posts, clamping global feeds to contiguous coverage."""
        starred_keys = self.config.get("starred_members", default=[]) if starred_only else None
        is_global_timeline = not member_id and not starred_only and not downloaded_only
        min_sort_time = self.get_effective_blog_frontier(site_id) if is_global_timeline else None

        posts = self.storage.list_posts(
            site_id=site_id,
            member_id=member_id,
            starred_keys=starred_keys,
            downloaded_only=downloaded_only,
            min_sort_time=min_sort_time,
            limit=limit,
            offset=offset,
        )
        total_avail = self.storage.count_posts(
            site_id=site_id,
            member_id=member_id,
            starred_keys=starred_keys,
            downloaded_only=downloaded_only,
            min_sort_time=min_sort_time,
        )
        if is_global_timeline:
            target_sites = [site_id] if (site_id and site_id in self.providers) else list(self.providers.keys())
            any_remote_more = any(
                self.storage.get_state(f"blog_global_exhausted:{sid}", "0") != "1"
                for sid in target_sites
            )
            has_more = (offset + len(posts) < total_avail) or any_remote_more
        else:
            has_more = offset + len(posts) < total_avail

        return {
            "posts": posts,
            "has_more": has_more,
            "frontier": min_sort_time or "",
            "cached_available": total_avail,
        }

    def load_more_posts(
        self,
        *,
        site_id: str | None = None,
        offset: int = 0,
        count: int = 10,
        starred_only: bool = False,
        downloaded_only: bool = False,
    ) -> dict[str, Any]:
        """
        Load the next `count` (default 10) chronologically older blog posts.
        Serves immediately from local SQLite cache if contiguous coverage suffices; otherwise
        politely fetches the next official archive page(s), caches them, and returns the unified timeline.
        """
        count = max(1, min(int(count), 30))
        offset = max(0, int(offset))
        target_total = offset + count

        if starred_only or downloaded_only:
            feed = self.get_blog_feed(
                site_id=site_id,
                starred_only=starred_only,
                downloaded_only=downloaded_only,
                limit=count,
                offset=offset,
            )
            return {
                "ok": True,
                "posts": feed["posts"],
                "all_posts": None,
                "has_more": feed["has_more"],
                "fetched_from_web": 0,
                "new_count": 0,
                "frontier": feed["frontier"],
                "errors": [],
                "stats": self.storage.stats(),
            }

        target_sites = [site_id] if (site_id and site_id in self.providers) else list(self.providers.keys())
        max_pages_per_click = 2 if site_id else 3
        fetched_from_web = 0
        new_count = 0
        pages_done = 0
        errors: list[str] = []

        while pages_done < max_pages_per_click:
            frontier = self.get_effective_blog_frontier(site_id)
            cur_avail = self.storage.count_posts(site_id=site_id, min_sort_time=frontier)
            if cur_avail >= target_total and frontier:
                break

            # Choose which site needs backfilling next:
            # - Single site: that site itself
            # - All sites: the non-exhausted site with the NEWEST (shallowest) frontier so all 4 groups stay aligned!
            candidates = [
                sid
                for sid in target_sites
                if self.storage.get_state(f"blog_global_exhausted:{sid}", "0") != "1"
            ]
            if not candidates:
                break
            if len(candidates) == 1:
                pick = candidates[0]
            else:
                # Any site missing a frontier goes first; otherwise the one with MAX (newest) frontier!
                uninit = [sid for sid in candidates if not self.storage.get_state(f"blog_global_frontier:{sid}", "")]
                if uninit:
                    pick = uninit[0]
                else:
                    pick = max(candidates, key=lambda sid: self.storage.get_state(f"blog_global_frontier:{sid}", ""))

            try:
                f_cnt, n_cnt, exhausted = self._fetch_one_blog_archive_page(pick)
                fetched_from_web += f_cnt
                new_count += n_cnt
                pages_done += 1
                if exhausted and len(candidates) == 1:
                    break
            except Exception as exc:
                errors.append(f"{pick}: {exc}")
                logger.warning("load_more_posts(%s) failed: %s", pick, exc)
                break

        frontier = self.get_effective_blog_frontier(site_id)
        all_posts = self.storage.list_posts(
            site_id=site_id,
            min_sort_time=frontier,
            limit=target_total,
            offset=0,
        )
        slice_posts = all_posts[offset : offset + count]
        total_avail = self.storage.count_posts(site_id=site_id, min_sort_time=frontier)
        any_remote_more = any(
            self.storage.get_state(f"blog_global_exhausted:{sid}", "0") != "1"
            for sid in target_sites
        )
        has_more = (len(all_posts) < total_avail) or (any_remote_more and not errors)

        return {
            "ok": True,
            "posts": slice_posts,
            "all_posts": all_posts if fetched_from_web > 0 else None,
            "has_more": has_more,
            "fetched_from_web": fetched_from_web,
            "new_count": new_count,
            "frontier": frontier or "",
            "errors": errors,
            "stats": self.storage.stats(),
        }

    def refresh_latest(
        self,
        site_id: str | None = None,
        page: int = 0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        targets = [self.providers[site_id]] if site_id and site_id in self.providers else list(self.providers.values())
        fetched = 0
        new_count = 0
        errors: list[str] = []
        for provider in targets:
            try:
                summaries, member_hints = provider.fetch_latest_posts(page=page, bypass_cache=force_refresh)
                if member_hints:
                    for m in member_hints:
                        self.enrich_member_in_place(m)
                    self.storage.upsert_members(member_hints, mark_missing_inactive=False)
                for s in summaries:
                    mem = self.storage.get_member(provider.site_id, s.member_id) if s.member_id else None
                    zh = mem.name_zh if mem else self.guess_zh_name(s.member_name_ja)
                    if self.storage.upsert_summary(s, member_name_zh=zh):
                        new_count += 1
                    fetched += 1
                if summaries:
                    arch_pg = page if (page > 0 or provider.site_id != "hinatazaka46") else None
                    self.record_global_blog_frontier(provider.site_id, summaries, archive_page=arch_pg)
            except Exception as exc:
                errors.append(f"{provider.site_id}: {exc}")
                logger.warning("refresh_latest(%s) failed: %s", provider.site_id, exc)
        return {"fetched": fetched, "new_count": new_count, "errors": errors}

    def fetch_and_store_post(
        self,
        site_id: str,
        post_id: str,
        url: str = "",
        summary: BlogSummary | None = None,
        force_refresh: bool = False,
    ) -> BlogPost:
        provider = self.providers.get(site_id)
        if not provider:
            raise ValueError(f"未知或未启用的站点: {site_id}")

        # 1. Reuse already-fetched post detail in local SQLite unless force_refresh=True
        if not force_refresh:
            existing = self.storage.get_post(site_id, str(post_id))
            if existing and existing.get("detail_fetched"):
                return BlogPost(
                    site_id=site_id,
                    post_id=str(post_id),
                    url=existing.get("url") or (summary.url if summary else "") or url,
                    title=existing.get("title") or (summary.title if summary else ""),
                    title_zh=existing.get("title_zh") or "",
                    published_at=existing.get("published_at") or (summary.published_at if summary else ""),
                    member_id=existing.get("member_id") or (summary.member_id if summary else ""),
                    member_name_ja=existing.get("member_name_ja") or (summary.member_name_ja if summary else ""),
                    member_name_zh=existing.get("member_name_zh") or "",
                    body_text=existing.get("body_text") or "",
                    body_zh=existing.get("body_zh") or "",
                    image_urls=list(existing.get("image_urls") or []),
                    content_blocks=list(existing.get("content_blocks") or []),
                    translated_blocks=list(existing.get("translated_blocks") or []),
                    translated_engine=existing.get("translated_engine") or "",
                    translated_at=existing.get("translated_at") or "",
                    saved_dir=existing.get("saved_dir") or "",
                    downloaded_count=int(existing.get("downloaded_count") or 0),
                )

        # 2. If Hinatazaka summary already parsed full image_urls & body_text, reuse without extra HTTP roundtrip!
        if not force_refresh and summary and (summary.image_urls or summary.body_text) and summary.published_at:
            post = BlogPost(
                site_id=site_id,
                post_id=str(post_id),
                url=summary.url or url,
                title=summary.title,
                published_at=summary.published_at,
                member_id=summary.member_id,
                member_name_ja=summary.member_name_ja,
                body_text=summary.body_text,
                image_urls=list(summary.image_urls),
                content_blocks=list(summary.content_blocks),
            )
        else:
            post = provider.fetch_post_detail(post_id=str(post_id), url=url, bypass_cache=force_refresh)
            if summary:
                if not post.member_id and summary.member_id:
                    post.member_id = summary.member_id
                if not post.member_name_ja and summary.member_name_ja:
                    post.member_name_ja = summary.member_name_ja
                if not post.published_at and summary.published_at:
                    post.published_at = summary.published_at
                if not post.title and summary.title:
                    post.title = summary.title

        mem = self.storage.get_member(site_id, post.member_id) if post.member_id else None
        if not mem and post.member_name_ja:
            target_compact = re.sub(r"[\s\u3000]+", "", post.member_name_ja)
            for cand in self.storage.list_members(site_id=site_id, active_only=False):
                if re.sub(r"[\s\u3000]+", "", cand.name_ja) == target_compact:
                    mem = cand
                    post.member_id = cand.member_id
                    break
        post.member_name_zh = mem.name_zh if mem else self.guess_zh_name(post.member_name_ja)
        self.storage.save_post_detail(post)
        return post

    def grab_post(
        self,
        site_id: str,
        post_id: str,
        url: str = "",
        summary: BlogSummary | None = None,
        force_refresh: bool = False,
    ) -> DownloadResult:
        with self._get_post_lock(site_id, str(post_id)):
            post = self.fetch_and_store_post(
                site_id,
                post_id,
                url=url,
                summary=summary,
                force_refresh=force_refresh,
            )
            result = self.downloader.download_post(post)
            self.storage.save_downloaded_images(post, result.post.images, result.saved_dir)
        if (
            self.config.get("translation", "enabled", default=True)
            and self.config.get("translation", "auto_translate_new", default=False)
        ):
            try:
                self.translate_post(site_id, str(post_id), force=False)
            except Exception as exc:
                logger.warning("Auto-translate failed for %s:%s: %s", site_id, post_id, exc)
        self.event_bus.publish("post_grabbed", result.to_dict())
        return result

    def _write_translated_text_file(self, post: dict[str, Any]) -> None:
        """Write post_zh.txt (Chinese + bilingual) next to post.txt when post is downloaded locally."""
        if not self.config.get("save_post_text", default=True):
            return
        saved_dir = post.get("saved_dir") or ""
        if not saved_dir:
            return
        dest = Path(saved_dir)
        if not dest.exists() or not dest.is_dir():
            return
        title_zh = post.get("title_zh") or post.get("title") or "(无标题)"
        title_ja = post.get("title") or ""
        header = (
            f"成员: {post.get('member_name_zh') or post.get('member_name_ja')} ({post.get('member_name_ja')})\n"
            f"标题(中): {title_zh}\n"
            f"标题(日): {title_ja}\n"
            f"时间: {post.get('published_at')}\n"
            f"链接: {post.get('url')}\n"
            f"翻译引擎: {post.get('translated_engine') or 'google'}\n"
            f"{'=' * 44}\n\n"
        )
        body_zh = post.get("body_zh") or ""
        bilingual_lines: list[str] = []
        for blk in post.get("translated_blocks") or []:
            if blk.get("type") == "image":
                bilingual_lines.append(f"\n[图片 #{blk.get('idx', '')}]\n")
            elif blk.get("type") == "text":
                if blk.get("gap") and bilingual_lines:
                    bilingual_lines.append("")
                zh_line = blk.get("text_zh") or ""
                ja_line = blk.get("text") or ""
                if zh_line:
                    bilingual_lines.append(zh_line)
                if ja_line and ja_line != zh_line:
                    bilingual_lines.append(f"  {ja_line}")
        content = header + body_zh + "\n\n" + ("=" * 44) + "\n【双语对照】\n\n" + "\n".join(bilingual_lines) + "\n"
        try:
            (dest / "post_zh.txt").write_text(content, encoding="utf-8")
        except Exception as exc:
            logger.debug("Failed writing post_zh.txt for %s:%s: %s", post.get("site_id"), post.get("post_id"), exc)

    def translate_post(
        self,
        site_id: str,
        post_id: str,
        force: bool = False,
    ) -> dict[str, Any]:
        """Translate a blog post's title and text into Simplified Chinese (cached permanently in SQLite)."""
        if site_id not in self.providers:
            raise ValueError(f"未知或未启用的站点: {site_id}")
        if not self.config.get("translation", "enabled", default=True):
            raise ValueError("翻译功能已在设置中关闭")

        pid = str(post_id)
        with self._get_post_lock(f"tr:{site_id}", pid):
            post = self.storage.get_post(site_id, pid)
            if not post or not post.get("detail_fetched"):
                self.fetch_and_store_post(site_id, pid, url=(post or {}).get("url", ""))
                post = self.storage.get_post(site_id, pid)
            if not post:
                raise ValueError(f"未找到文章 {site_id}:{pid}")

            # Recover original interleaved photo/text blocks once for legacy pre-migration posts
            if not post.get("content_blocks") and post.get("image_urls"):
                try:
                    self.fetch_and_store_post(site_id, pid, url=post.get("url", ""), force_refresh=True)
                    post = self.storage.get_post(site_id, pid) or post
                except Exception as exc:
                    logger.debug("Could not refresh legacy blocks for %s:%s: %s", site_id, pid, exc)

            if not force and post.get("translated"):
                self._write_translated_text_file(post)
                return {"ok": True, "cached": True, "post": post}

            members = self.list_members()
            tr = self.translator.translate_post(
                title=post.get("title") or "",
                body_text=post.get("body_text") or "",
                content_blocks=post.get("content_blocks") or [],
                members=members,
            )
            self.storage.save_post_translation(
                site_id,
                pid,
                title_zh=tr["title_zh"],
                body_zh=tr["body_zh"],
                translated_blocks=tr["translated_blocks"],
                engine=tr["engine"],
            )
            updated = self.storage.get_post(site_id, pid) or post
            self._write_translated_text_file(updated)
            return {"ok": True, "cached": False, "post": updated}

    def grab_member_latest(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        count: int = 1,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """
        Grab the latest `count` blog post(s) and all images for a member specified by
        Chinese name, nickname/short name, Japanese name, or (site_id, member_id).
        """
        count = max(1, min(int(count), 20))
        member: MemberInfo | None = None
        candidates: list[MemberMatch] = []

        if site_id and member_id:
            member = self.storage.get_member(site_id, member_id)
            if not member:
                self.sync_members(site_id=site_id, fetch_avatars=False)
                member = self.storage.get_member(site_id, member_id)
            if member:
                self.enrich_member_in_place(member)
        else:
            member, candidates = self.resolve_member_strict(query, site_id=site_id)

        if not member:
            return {
                "ok": False,
                "ambiguous": len(candidates) > 1,
                "message": (
                    f"找到多位匹配的成员，请输入更具体的名字或点击下方候选成员"
                    if len(candidates) > 1
                    else f"未找到匹配「{query}」的成员，请检查名字或先同步成员列表"
                ),
                "candidates": [c.to_dict() for c in candidates],
            }

        provider = self.providers.get(member.site_id)
        if not provider:
            return {"ok": False, "message": f"站点 {member.site_id} 未启用"}

        summaries: list[BlogSummary] = []
        seen_ids: set[str] = set()
        page = 0
        while len(summaries) < count and page < 5:
            batch = provider.fetch_member_posts(member.member_id, page=page, bypass_cache=force_refresh)
            if not batch:
                break
            added_in_page = 0
            for item in batch:
                if item.post_id in seen_ids:
                    continue
                seen_ids.add(item.post_id)
                if not item.member_id:
                    item.member_id = member.member_id
                if not item.member_name_ja:
                    item.member_name_ja = member.name_ja
                self.storage.upsert_summary(item, member_name_zh=member.name_zh)
                summaries.append(item)
                added_in_page += 1
                if len(summaries) >= count:
                    break
            if added_in_page == 0:
                break
            page += 1

        if not summaries:
            return {
                "ok": False,
                "member": member.to_dict(),
                "message": f"未在官网找到 {member.name_zh or member.name_ja} 的博客文章",
            }

        results: list[DownloadResult] = []
        for s in summaries[:count]:
            res = self.grab_post(member.site_id, s.post_id, s.url, summary=s)
            results.append(res)

        return {
            "ok": True,
            "member": member.to_dict(),
            "results": [r.to_dict() for r in results],
            "total_posts": len(results),
            "total_images": sum(r.total_images for r in results),
            "downloaded_now": sum(r.downloaded_now for r in results),
            "skipped_existing": sum(r.skipped_existing for r in results),
            "failed_count": sum(r.failed_count for r in results),
        }

    # ---- Config & Local Explorer Helpers ----
    def test_proxy(self) -> dict[str, Any]:
        """Probe the key overseas hosts so the user can tell whether the current proxy node works.

        Instagram in particular depends on the exit IP: some nodes answer the public profile
        API with 429 while others work, so this gives quick, actionable feedback.
        """
        probes: list[tuple[str, str, str]] = [
            ("Instagram 主页", "https://www.instagram.com/", "page"),
            ("Instagram 公开接口", "https://www.instagram.com/api/v1/users/web_profile_info/?username=instagram", "api"),
            ("Instagram 图片 CDN", "https://static.cdninstagram.com/rsrc.php/yr/r/rzWiSjZRxk5.webp", "img"),
            ("YouTube 缩略图", "https://i.ytimg.com/vi/RjKcMVGvorU/hqdefault.jpg", "img"),
            ("YouTube RSS", "https://www.youtube.com/feeds/videos.xml?channel_id=UCmr9bYmymcBmQ1p2tLBRvwg", "feed"),
            ("TikTok 主页", "https://www.tiktok.com/@sakurazaka46.officialtk", "page"),
            ("X 主页", "https://x.com/sakurazaka46", "page"),
        ]
        results: list[dict[str, Any]] = []
        for name, url, kind in probes:
            item: dict[str, Any] = {"name": name, "url": url, "ok": False, "status": 0, "ms": 0, "note": ""}
            started = time.time()
            try:
                sess = self.http._get_session(url)
                resp = sess.get(url, timeout=12.0, stream=True, allow_redirects=True)
                item["status"] = int(resp.status_code)
                item["ok"] = 200 <= resp.status_code < 400
                try:
                    total = 0
                    for chunk in resp.iter_content(65536):
                        total += len(chunk)
                        if total > 1_500_000:
                            break
                    item["bytes"] = total
                finally:
                    resp.close()
                if kind == "api" and resp.status_code == 429:
                    item["note"] = "该节点被 Instagram 限流，换一个节点可能恢复"
                elif kind == "page" and item["ok"] and item.get("bytes", 0) < 200_000:
                    item["note"] = "页面内容偏少，可能被降级"
            except Exception as exc:
                item["note"] = f"{type(exc).__name__}: {str(exc)[:110]}"
            item["ms"] = int((time.time() - started) * 1000)
            results.append(item)

        ig_api = next((r for r in results if r["name"] == "Instagram 公开接口"), None)
        usable = sum(1 for r in results if r["ok"])
        raw_url = str(self.config.get("http_proxy", default="") or "").strip()
        enabled = self.config.get("proxy_enabled", default=None)
        return {
            "ok": True,
            "proxy": self.http.proxy,
            "proxy_url": raw_url,
            "proxy_enabled": bool(self._effective_proxy(raw_url, enabled)),
            "proxy_hosts": list(self.http._proxy_hosts),
            "results": results,
            "usable": usable,
            "total": len(results),
            "ig_ready": bool(ig_api and ig_api["ok"]),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        clean_patch = dict(patch)
        # Never allow empty download_dir (Path("") would dump into CWD)
        if "download_dir" in clean_patch and not str(clean_patch["download_dir"] or "").strip():
            clean_patch.pop("download_dir", None)
        if "max_download_workers" in clean_patch:
            try:
                clean_patch["max_download_workers"] = max(1, min(int(clean_patch["max_download_workers"]), 16))
            except Exception:
                clean_patch.pop("max_download_workers", None)
        if "request_timeout" in clean_patch:
            try:
                clean_patch["request_timeout"] = max(5.0, min(float(clean_patch["request_timeout"]), 120.0))
            except Exception:
                clean_patch.pop("request_timeout", None)
        if isinstance(clean_patch.get("monitor"), dict):
            mon_p = dict(clean_patch["monitor"])
            if "interval_seconds" in mon_p:
                try:
                    mon_p["interval_seconds"] = max(15, min(int(mon_p["interval_seconds"]), 3600))
                except Exception:
                    mon_p.pop("interval_seconds", None)
            clean_patch["monitor"] = mon_p
        if isinstance(clean_patch.get("cache"), dict):
            c_p = dict(clean_patch["cache"])
            if "dir" in c_p and not str(c_p["dir"] or "").strip():
                c_p.pop("dir", None)
            bounds = {
                "max_size_gb": (0.1, 200.0, float),
                "list_ttl_seconds": (10, 3600, int),
                "member_list_ttl_seconds": (10, 3600, int),
                "detail_ttl_hours": (1, 720, int),
                "artist_ttl_hours": (1, 720, int),
                "image_ttl_days": (1, 365, int),
                "tiktok_api_ttl_seconds": (30, 7200, int),
                "min_host_interval_ms": (0, 5000, int),
            }
            for field_name, (lo, hi, caster) in bounds.items():
                if field_name in c_p:
                    try:
                        c_p[field_name] = max(lo, min(caster(c_p[field_name]), hi))
                    except Exception:
                        c_p.pop(field_name, None)
            clean_patch["cache"] = c_p
        if isinstance(clean_patch.get("translation"), dict):
            t_p = dict(clean_patch["translation"])
            if "engine" in t_p and t_p["engine"] not in ("auto", "google", "openai"):
                t_p["engine"] = "auto"
            if "default_view_mode" in t_p and t_p["default_view_mode"] not in ("bilingual", "zh", "ja"):
                t_p["default_view_mode"] = "bilingual"
            for sk in ("openai_base_url", "openai_api_key", "openai_model"):
                if sk in t_p:
                    t_p[sk] = str(t_p[sk] or "").strip()
            clean_patch["translation"] = t_p
        if isinstance(clean_patch.get("instagram"), dict):
            ig_p = dict(clean_patch["instagram"])
            if "monitor_scope" in ig_p and ig_p["monitor_scope"] not in ("starred_only", "all"):
                ig_p["monitor_scope"] = "starred_only"
            if "monitor_interval_minutes" in ig_p:
                try:
                    ig_p["monitor_interval_minutes"] = max(2, min(int(ig_p["monitor_interval_minutes"]), 720))
                except Exception:
                    ig_p.pop("monitor_interval_minutes", None)
            if "monitor_batch_size" in ig_p:
                try:
                    ig_p["monitor_batch_size"] = max(1, min(int(ig_p["monitor_batch_size"]), 60))
                except Exception:
                    ig_p.pop("monitor_batch_size", None)
            if "api_ttl_seconds" in ig_p:
                try:
                    ig_p["api_ttl_seconds"] = max(30, min(int(ig_p["api_ttl_seconds"]), 7200))
                except Exception:
                    ig_p.pop("api_ttl_seconds", None)
            clean_patch["instagram"] = ig_p
        if isinstance(clean_patch.get("tiktok"), dict):
            tk_p = dict(clean_patch["tiktok"])
            if "monitor_interval_minutes" in tk_p:
                try:
                    tk_p["monitor_interval_minutes"] = max(2, min(int(tk_p["monitor_interval_minutes"]), 720))
                except Exception:
                    tk_p.pop("monitor_interval_minutes", None)
            if "monitor_pages" in tk_p:
                try:
                    tk_p["monitor_pages"] = max(1, min(int(tk_p["monitor_pages"]), 3))
                except Exception:
                    tk_p.pop("monitor_pages", None)
            if "auto_download_mode" in tk_p and tk_p["auto_download_mode"] not in ("none", "starred_only", "all"):
                tk_p["auto_download_mode"] = "none"
            clean_patch["tiktok"] = tk_p
        if isinstance(clean_patch.get("youtube"), dict):
            yt_p = dict(clean_patch["youtube"])
            if "monitor_interval_minutes" in yt_p:
                try:
                    yt_p["monitor_interval_minutes"] = max(2, min(int(yt_p["monitor_interval_minutes"]), 720))
                except Exception:
                    yt_p.pop("monitor_interval_minutes", None)
            clean_patch["youtube"] = yt_p

        updated = self.config.update(clean_patch)
        self.http.update_proxy(
            self._effective_proxy(
                str(updated.get("http_proxy") or ""),
                updated.get("proxy_enabled"),
            ),
            updated.get("proxy_hosts", None),
        )
        self.http.timeout = float(updated.get("request_timeout", 20))
        cache_cfg = updated.get("cache") or {}
        self.cache.configure(
            enabled=bool(cache_cfg.get("enabled", True)),
            max_bytes=int(max(0.1, float(cache_cfg.get("max_size_gb", 10.0))) * GB),
        )
        self.http.update_cache_config(cache_cfg)
        # Apply monitor toggle / interval wake-up immediately
        mon_patch = clean_patch.get("monitor")
        if isinstance(mon_patch, dict):
            if "enabled" in mon_patch:
                if mon_patch["enabled"]:
                    self.monitor.start()
                else:
                    self.monitor.stop()
            if "interval_seconds" in mon_patch and self.monitor.is_running:
                self.monitor.notify_config_changed()
        return updated

    def open_local_folder(self, folder_path: str) -> tuple[bool, str]:
        """Safely open a folder (or highlight a file) inside download_dir in OS file manager (Windows Explorer)."""
        try:
            root = self.config.download_dir.resolve()
            raw = (folder_path or "").strip()
            if raw == "__tiktok__":
                target = (root / "TikTok").resolve()
                target.mkdir(parents=True, exist_ok=True)
            elif raw == "__instagram__":
                target = (root / "Instagram").resolve()
                target.mkdir(parents=True, exist_ok=True)
            elif raw == "__x__":
                target = (root / "X_第三方").resolve()
                target.mkdir(parents=True, exist_ok=True)
            elif raw == "__hinata_msg__":
                target = self.hinata_msg.media_dir.resolve()
                target.mkdir(parents=True, exist_ok=True)
            elif not raw:
                target = root
            else:
                target = Path(raw).resolve()

            if not (target == root or root in target.parents):
                return False, "只能打开下载目录内的文件夹或文件"
            if not target.exists():
                # Fallback to parent folder if file was moved/renamed while folder still exists
                if target.parent.exists() and (target.parent == root or root in target.parent.parents):
                    target = target.parent
                else:
                    return False, "文件夹或文件不存在"

            if sys.platform == "win32":
                try:
                    import ctypes

                    ctypes.windll.user32.AllowSetForegroundWindow(-1)
                except Exception:
                    pass
                if target.is_file():
                    subprocess.Popen(["explorer", "/select,", str(target)])
                else:
                    subprocess.Popen(["explorer", str(target)])
                self._focus_windows_explorer_async(target)
                return True, str(target)
            if sys.platform == "darwin":
                if target.is_file():
                    subprocess.Popen(["open", "-R", str(target)])
                else:
                    subprocess.Popen(["open", str(target)])
                return True, str(target)
            subprocess.Popen(["xdg-open", str(target.parent if target.is_file() else target)])
            return True, str(target)
        except Exception as exc:
            return False, str(exc)

    @staticmethod
    def _focus_windows_explorer_async(target: Path) -> None:
        """Best-effort bring the opened Windows Explorer window to the foreground."""
        if sys.platform != "win32":
            return
        folder_name = (target.parent.name if target.is_file() else target.name).lower()

        def _worker() -> None:
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                matched: list[int] = []
                any_explorer: list[int] = []

                EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

                def _cb(hwnd: int, _lparam: int) -> bool:
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    cls_buf = ctypes.create_unicode_buffer(64)
                    user32.GetClassNameW(hwnd, cls_buf, 64)
                    if cls_buf.value != "CabinetWClass":
                        return True
                    any_explorer.append(hwnd)
                    title_buf = ctypes.create_unicode_buffer(512)
                    user32.GetWindowTextW(hwnd, title_buf, 512)
                    if folder_name and folder_name in title_buf.value.lower():
                        matched.append(hwnd)
                    return True

                cb = EnumWindowsProc(_cb)
                for delay in (0.2, 0.3, 0.5, 0.8):
                    time.sleep(delay)
                    matched.clear()
                    any_explorer.clear()
                    user32.EnumWindows(cb, 0)
                    hwnd = matched[0] if matched else 0
                    if hwnd:
                        if user32.IsIconic(hwnd):
                            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        fg = user32.GetForegroundWindow()
                        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                        cur_tid = kernel32.GetCurrentThreadId()
                        if fg_tid and fg_tid != cur_tid:
                            user32.AttachThreadInput(cur_tid, fg_tid, True)
                            user32.SetForegroundWindow(hwnd)
                            user32.BringWindowToTop(hwnd)
                            user32.AttachThreadInput(cur_tid, fg_tid, False)
                        else:
                            user32.SetForegroundWindow(hwnd)
                            user32.BringWindowToTop(hwnd)
                        break
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def get_post_zip(self, site_id: str, post_id: str) -> tuple[bytes, str] | None:
        if site_id not in self.providers:
            return None
        post = self.storage.get_post(site_id, post_id)
        files: list[Path] = []
        if post:
            for img in post.get("images", []):
                lp = img.get("local_path", "")
                if lp and Path(lp).exists():
                    files.append(Path(lp))
        if not files:
            # Auto-grab if not yet downloaded or missing on disk!
            res = self.grab_post(site_id, post_id, (post or {}).get("url", ""))
            files = [Path(i.local_path) for i in res.post.images if i.local_path and Path(i.local_path).exists()]
            post = self.storage.get_post(site_id, post_id) or post
        if not files or not post:
            return None
        data = self.downloader.build_zip_bytes(files)
        member_name = post.get("member_name_zh") or post.get("member_name_ja") or site_id
        date_str = (post.get("published_at") or "")[:10]
        filename = f"{member_name}_{date_str}_{post_id}.zip".strip("_")
        return data, filename

    def copy_post_images_to_clipboard(self, site_id: str, post_id: str, url: str = "") -> dict[str, Any]:
        """Ensure all images of a blog post are saved locally and copy them to Windows clipboard (CF_HDROP) for QQ."""
        if site_id not in self.providers:
            raise ValueError(f"未知或未启用的站点: {site_id}")
        post = self.storage.get_post(site_id, str(post_id))
        expected = int((post or {}).get("image_count") or 0)
        files: list[Path] = []
        if post and post.get("detail_fetched"):
            for img in sorted(post.get("images", []), key=lambda x: int(x.get("idx") or 0)):
                lp = img.get("local_path", "")
                if lp and Path(lp).exists() and Path(lp).is_file():
                    files.append(Path(lp))
        # Auto-grab when not yet downloaded or incomplete
        if not files or (expected > 0 and len(files) < expected):
            res = self.grab_post(site_id, str(post_id), url or (post or {}).get("url", ""))
            files = [
                Path(i.local_path)
                for i in sorted(res.post.images, key=lambda x: int(x.idx))
                if i.local_path and Path(i.local_path).exists() and Path(i.local_path).is_file()
            ]
            post = self.storage.get_post(site_id, str(post_id)) or res.post.to_dict()

        if not files:
            return {"ok": False, "message": "这篇博客没有可复制的图片", "count": 0, "files": []}

        ok, msg, copied = copy_files_to_clipboard(files)
        return {
            "ok": ok,
            "message": msg,
            "count": len(copied),
            "files": copied,
            "saved_dir": (post or {}).get("saved_dir") or "",
            "post": post,
        }

    def copy_ig_post_images_to_clipboard(self, site_id: str, shortcode: str) -> dict[str, Any]:
        """Ensure all photos of an Instagram post are saved locally and copy them to Windows clipboard (CF_HDROP) for QQ."""
        sc = str(shortcode).strip()
        post = self.storage.get_ig_post(site_id, sc)
        imgs_meta = (post or {}).get("images", [])
        expected = sum(1 for img in imgs_meta if not img.get("is_video")) if imgs_meta else int((post or {}).get("image_count") or 0)
        files: list[Path] = []
        if post:
            for img in sorted(imgs_meta, key=lambda x: int(x.get("idx") or 0)):
                if img.get("is_video"):
                    continue
                lp = img.get("local_path", "")
                if lp and Path(lp).exists() and Path(lp).is_file():
                    files.append(Path(lp))
        if not files or (expected > 0 and len(files) < expected):
            res = self.grab_ig_post(site_id, sc)
            files = [
                Path(i.local_path)
                for i in sorted(res.post.images, key=lambda x: int(x.idx))
                if not i.is_video and i.local_path and Path(i.local_path).exists() and Path(i.local_path).is_file()
            ]
            post = self.storage.get_ig_post(site_id, sc) or res.post.to_dict()

        if not files:
            return {"ok": False, "message": "这条 Instagram 动态没有可复制的图片", "count": 0, "files": []}

        ok, msg, copied = copy_files_to_clipboard(files)
        return {
            "ok": ok,
            "message": msg,
            "count": len(copied),
            "files": copied,
            "saved_dir": (post or {}).get("saved_dir") or "",
            "post": post,
        }

    # ---- TikTok Video Collection & tiksave.io HD Downloading ----
    def tiktok_accounts_info(self) -> list[dict[str, str]]:
        return list(TIKTOK_ACCOUNTS.values())

    def _dict_to_tiktok_video(self, row: dict[str, Any]) -> TikTokVideo:
        return TikTokVideo(
            site_id=row["site_id"],
            video_id=row["video_id"],
            handle=row.get("handle", ""),
            video_url=row["video_url"],
            title=row.get("title", ""),
            hashtags=list(row.get("hashtags") or []),
            views_text=row.get("views_text", ""),
            channel_name=row.get("channel_name", ""),
            published_at=row.get("published_at", ""),
            cover_url=row.get("cover_url", ""),
            cover_local_path=row.get("cover_local_path", ""),
            fallback_dl_url=row.get("fallback_dl_url", ""),
            matched_member_keys=list(row.get("matched_member_keys") or []),
            matched_member_names=list(row.get("matched_member_names") or []),
            hd_local_path=row.get("hd_local_path", ""),
            hd_filename=row.get("hd_filename", ""),
            hd_size_bytes=int(row.get("hd_size_bytes") or 0),
            quality_label=row.get("quality_label", ""),
            downloaded=bool(row.get("downloaded", False)),
            saved_dir=row.get("saved_dir", ""),
        )

    def sync_tiktok(
        self,
        site_id: str | None = None,
        pages: int = 2,
        download_covers: bool = True,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Collect latest TikTok videos + local covers + auto-match member tags."""
        members = self.ensure_members_loaded()
        target_sites = [site_id] if (site_id and site_id in TIKTOK_ACCOUNTS) else list(TIKTOK_ACCOUNTS.keys())
        fetched = 0
        new_count = 0
        matched_count = 0
        errors: list[str] = []

        all_videos: list[TikTokVideo] = []
        for sid in target_sites:
            try:
                vids = self.tiktok.fetch_profile_videos(sid, pages=pages, bypass_cache=force_refresh)
                for v in vids:
                    matched = match_members_in_caption(sid, v.title, v.hashtags, members)
                    v.matched_member_keys = [m.member_key for m in matched]
                    v.matched_member_names = [m.name_zh or m.name_ja for m in matched]
                    if matched:
                        matched_count += 1
                    all_videos.append(v)
            except Exception as exc:
                errors.append(f"{sid}: {exc}")
                logger.warning("sync_tiktok(%s) failed: %s", sid, exc)

        # Download & cache covers locally in parallel so covers never expire
        if download_covers and all_videos:
            def _dl_cov(v: TikTokVideo) -> None:
                if v.cover_url:
                    lp = self.tiktok.download_cover(v.site_id, v.video_id, v.cover_url)
                    if lp:
                        v.cover_local_path = lp

            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(_dl_cov, all_videos))

        for v in all_videos:
            is_new = self.storage.upsert_tiktok_video(v)
            if is_new:
                new_count += 1
            fetched += 1

        warnings: list[str] = []
        tk_warn = getattr(self.tiktok, "_last_fallback_warning", "")
        if tk_warn:
            warnings.append(tk_warn)
            self.tiktok._last_fallback_warning = ""
        return {
            "ok": len(errors) < len(target_sites),
            "fetched": fetched,
            "new_count": new_count,
            "matched_count": matched_count,
            "errors": errors,
            "warnings": warnings,
        }

    def list_tiktok_videos(
        self,
        site_id: str | None = None,
        member_key: str | None = None,
        query: str = "",
        downloaded_only: bool = False,
        limit: int = 60,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        # If user typed a Chinese member nickname/name into query, also resolve to member_key!
        if query and not member_key:
            mem, _ = self.resolve_member_strict(query, site_id=site_id)
            if mem:
                member_key = mem.member_key
                query = ""
        return self.storage.list_tiktok_videos(
            site_id=site_id,
            member_key=member_key,
            query=query,
            downloaded_only=downloaded_only,
            limit=limit,
            offset=offset,
        )

    def load_more_tiktok_videos(
        self,
        *,
        site_id: str | None = None,
        member_key: str | None = None,
        query: str = "",
        downloaded_only: bool = False,
        offset: int = 0,
        count: int = 10,
    ) -> dict[str, Any]:
        """Load next `count` TikTok videos; backfills next savetikpro cursor page & caches when local list runs out."""
        count = max(1, min(int(count), 30))
        offset = max(0, int(offset))
        target_total = offset + count
        fetched_from_web = 0
        new_count = 0
        errors: list[str] = []

        existing = self.list_tiktok_videos(
            site_id=site_id,
            member_key=member_key,
            query=query,
            downloaded_only=downloaded_only,
            limit=target_total + 1,
            offset=0,
        )
        can_backfill = not downloaded_only and not member_key and not query
        # Each "加载更多" click walks every account one page deeper (instead of waiting until
        # the local list is exhausted), so repeated clicks gradually pull the full history.
        pages_per_click = max(1, min(int(self.config.get("tiktok", "backfill_pages_per_click", default=1) or 1), 5))
        if can_backfill:
            target_sites = [site_id] if (site_id and site_id in TIKTOK_ACCOUNTS) else list(TIKTOK_ACCOUNTS.keys())
            max_pages = int(self.config.get("tiktok", "max_backfill_pages", default=20) or 20)
            max_pages = max(1, max_pages)
            candidates = []
            for sid in target_sites:
                raw_p = self.storage.get_state(f"tiktok_synced_pages:{sid}", "2")
                cur_p = int(raw_p) if raw_p.isdigit() else 2
                if cur_p < max_pages:
                    candidates.append((cur_p, sid))
            candidates.sort()
            if candidates:
                cur_p, pick_sid = candidates[0]
                next_p = min(max_pages, cur_p + pages_per_click)
                res = self.sync_tiktok(site_id=pick_sid, pages=next_p, download_covers=True, force_refresh=False)
                self.storage.set_state(f"tiktok_synced_pages:{pick_sid}", str(next_p))
                fetched_from_web = int(res.get("fetched") or 0)
                new_count = int(res.get("new_count") or 0)
                errors = list(res.get("errors") or [])
                existing = self.list_tiktok_videos(
                    site_id=site_id,
                    member_key=member_key,
                    query=query,
                    downloaded_only=downloaded_only,
                    limit=target_total + 1,
                    offset=0,
                )

        all_vids = existing[:target_total]
        slice_vids = all_vids[offset : offset + count]
        target_sites = [site_id] if (site_id and site_id in TIKTOK_ACCOUNTS) else list(TIKTOK_ACCOUNTS.keys())
        page_ceiling = max(1, int(self.config.get("tiktok", "max_backfill_pages", default=20) or 20))
        any_more_pages = can_backfill and any(
            int(self.storage.get_state(f"tiktok_synced_pages:{sid}", "2") or "2") < page_ceiling
            for sid in target_sites
        )
        has_more = (len(existing) > target_total) or any_more_pages

        return {
            "ok": True,
            "videos": slice_vids,
            "all_videos": all_vids if new_count > 0 else None,
            "has_more": has_more,
            "fetched_from_web": fetched_from_web,
            "new_count": new_count,
            "errors": errors,
            "stats": self.storage.stats(),
        }

    def download_tiktok_video(self, site_id: str, video_id: str) -> dict[str, Any]:
        with self._get_post_lock(f"tt:{site_id}", str(video_id)):
            row = self.storage.get_tiktok_video(site_id, str(video_id))
            if not row:
                acct = TIKTOK_ACCOUNTS.get(site_id)
                if not acct:
                    raise ValueError(f"未找到视频记录且未知站点: {site_id}")
                video = TikTokVideo(
                    site_id=site_id,
                    video_id=str(video_id),
                    handle=acct["handle"],
                    video_url=f"https://www.tiktok.com/@{acct['handle']}/video/{video_id}",
                    published_at=extract_tiktok_timestamp(str(video_id)),
                )
            else:
                video = self._dict_to_tiktok_video(row)

            # Re-match members if none yet and title is present
            if not video.matched_member_keys and video.title:
                members = self.ensure_members_loaded()
                matched = match_members_in_caption(video.site_id, video.title, video.hashtags, members)
                video.matched_member_keys = [m.member_key for m in matched]
                video.matched_member_names = [m.name_zh or m.name_ja for m in matched]

            last_pct = [-1]

            def _on_progress(done_b: int, total_b: int) -> None:
                if total_b <= 0:
                    return
                pct = min(99, int(done_b * 100 / total_b))
                if pct >= last_pct[0] + 3 or pct == 99:
                    last_pct[0] = pct
                    self.event_bus.publish(
                        "tiktok_progress",
                        {
                            "site_id": video.site_id,
                            "video_id": video.video_id,
                            "done_bytes": done_b,
                            "total_bytes": total_b,
                            "percent": pct,
                        },
                    )

            downloaded_vid = self.tiktok.download_hd_video(video, progress_cb=_on_progress)
            # Re-match if tiksave returned title we didn't have before
            if not downloaded_vid.matched_member_keys and downloaded_vid.title:
                members = self.ensure_members_loaded()
                matched = match_members_in_caption(downloaded_vid.site_id, downloaded_vid.title, downloaded_vid.hashtags, members)
                downloaded_vid.matched_member_keys = [m.member_key for m in matched]
                downloaded_vid.matched_member_names = [m.name_zh or m.name_ja for m in matched]

            self.storage.upsert_tiktok_video(downloaded_vid)
            stored = self.storage.get_tiktok_video(downloaded_vid.site_id, downloaded_vid.video_id) or downloaded_vid.to_dict()
        self.event_bus.publish("tiktok_downloaded", stored)
        self.notifier.notify_tiktok_downloaded(stored)
        return {"ok": True, "video": stored}

    def download_tiktok_url(self, url: str) -> dict[str, Any]:
        """Download any pasted TikTok video URL in HD via tiksave.io."""
        u = (url or "").strip()
        if not re.match(r"^https?://", u, re.I) or "tiktok.com" not in u.lower():
            return {"ok": False, "message": "请输入有效的 TikTok 视频链接（包含 tiktok.com）"}

        # Infer site_id / handle / video_id if present in URL
        site_id = "custom"
        handle = "tiktok"
        for sid, acct in TIKTOK_ACCOUNTS.items():
            if acct["handle"].lower() in u.lower():
                site_id = sid
                handle = acct["handle"]
                break
        m_handle = re.search(r"/@([^/?#]+)", u)
        if m_handle:
            handle = m_handle.group(1)
        m_vid = re.search(r"/video/(\d{15,22})", u)
        video_id = m_vid.group(1) if m_vid else str(abs(hash(u)) % 10**16)

        # First resolve via tiksave.io to also grab title & cover
        link_set = self.tiktok.resolve_tiksave_hd(u)
        title = link_set.title or ""
        hashtags = extract_hashtags(title)
        members = self.ensure_members_loaded()
        matched = match_members_in_caption(site_id if site_id in TIKTOK_ACCOUNTS else "", title, hashtags, members)
        if site_id == "custom" and matched:
            site_id = matched[0].site_id

        video = TikTokVideo(
            site_id=site_id,
            video_id=video_id,
            handle=handle,
            video_url=u,
            title=title,
            hashtags=hashtags,
            published_at=extract_tiktok_timestamp(video_id),
            cover_url=link_set.cover_url,
            matched_member_keys=[m.member_key for m in matched],
            matched_member_names=[m.name_zh or m.name_ja for m in matched],
        )
        with self._get_post_lock(f"tt:{site_id}", video_id):
            downloaded_vid = self.tiktok.download_hd_video(video, pre_resolved=link_set)
            self.storage.upsert_tiktok_video(downloaded_vid)
            stored = self.storage.get_tiktok_video(downloaded_vid.site_id, downloaded_vid.video_id) or downloaded_vid.to_dict()
        self.event_bus.publish("tiktok_downloaded", stored)
        self.notifier.notify_tiktok_downloaded(stored)
        return {"ok": True, "video": stored}

    def download_tiktok_member(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        count: int = 1,
        sync_pages: int = 3,
    ) -> dict[str, Any]:
        """Resolve member by Chinese name/nickname, find her tagged TikTok videos, and download HD MP4(s)."""
        count = max(1, min(int(count), 10))
        member: MemberInfo | None = None
        candidates: list[MemberMatch] = []

        if site_id and member_id:
            member = self.storage.get_member(site_id, member_id)
            if member:
                self.enrich_member_in_place(member)
        else:
            member, candidates = self.resolve_member_strict(query, site_id=site_id)

        if not member:
            return {
                "ok": False,
                "ambiguous": len(candidates) > 1,
                "message": (
                    "找到多位匹配成员，请选择具体成员"
                    if len(candidates) > 1
                    else f"未找到匹配「{query}」的成员"
                ),
                "candidates": [c.to_dict() for c in candidates],
            }

        videos = self.storage.list_tiktok_videos(site_id=member.site_id, member_key=member.member_key, limit=count)
        if len(videos) < count:
            self.sync_tiktok(site_id=member.site_id, pages=sync_pages, download_covers=True)
            videos = self.storage.list_tiktok_videos(site_id=member.site_id, member_key=member.member_key, limit=count)

        if not videos:
            return {
                "ok": False,
                "member": member.to_dict(),
                "message": f"最近 {sync_pages} 页官方 TikTok 中暂未发现带「{member.name_zh}」标签的视频，可增加同步页数后再试",
            }

        downloaded_list: list[dict[str, Any]] = []
        errors: list[str] = []
        for v in videos[:count]:
            try:
                res = self.download_tiktok_video(v["site_id"], v["video_id"])
                downloaded_list.append(res["video"])
            except Exception as exc:
                errors.append(f"{v['video_id']}: {exc}")

        return {
            "ok": len(downloaded_list) > 0,
            "member": member.to_dict(),
            "videos": downloaded_list,
            "errors": errors,
        }

    # ---- Official YouTube Video Collection (Browse-Only) ----
    def youtube_channels_info(self) -> list[dict[str, str]]:
        return list(YOUTUBE_CHANNELS)

    def sync_youtube(
        self,
        site_id: str | None = None,
        channel_key: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Collect latest official YouTube videos across the 4 groups and auto-match member tags."""
        members = self.ensure_members_loaded()
        targets = [
            c for c in YOUTUBE_CHANNELS
            if (not site_id or c["site_id"] == site_id)
            and (not channel_key or c["channel_key"] == channel_key)
        ]
        fetched = 0
        new_count = 0
        matched_count = 0
        errors: list[str] = []

        def _fetch_ch(ch: dict[str, str]) -> tuple[dict[str, str], list[YouTubeVideo], str]:
            try:
                vids = self.youtube.fetch_channel_videos(ch, bypass_cache=force_refresh)
                return ch, vids, ""
            except Exception as exc:
                return ch, [], f"{ch['channel_name']}: {exc}"

        with ThreadPoolExecutor(max_workers=min(4, max(1, len(targets)))) as pool:
            results = list(pool.map(_fetch_ch, targets))

        for ch, vids, err in results:
            if err:
                errors.append(err)
                logger.warning("sync_youtube(%s) failed: %s", ch["channel_key"], err)
                continue
            for v in vids:
                search_text = f"{v.title}\n{v.description}"
                matched = match_members_in_caption(v.site_id, search_text, extract_hashtags(search_text), members)
                v.matched_member_keys = [m.member_key for m in matched]
                v.matched_member_names = [m.name_zh or m.name_ja for m in matched]
                if matched:
                    matched_count += 1
                if self.storage.upsert_youtube_video(v):
                    new_count += 1
                fetched += 1

        return {
            "ok": len(errors) < len(targets) if targets else True,
            "fetched": fetched,
            "new_count": new_count,
            "matched_count": matched_count,
            "channel_count": len(targets),
            "errors": errors,
        }

    def list_youtube_videos(
        self,
        site_id: str | None = None,
        channel_key: str | None = None,
        member_key: str | None = None,
        query: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if query and not member_key:
            mem, _ = self.resolve_member_strict(query, site_id=site_id)
            if mem:
                member_key = mem.member_key
                query = ""
        return self.storage.list_youtube_videos(
            site_id=site_id,
            channel_key=channel_key,
            member_key=member_key,
            query=query,
            limit=limit,
            offset=offset,
        )

    # ---- Member Instagram Discovery, Grabbing, Translation & Monitoring ----
    def instagram_group_accounts_info(self) -> list[dict[str, str]]:
        return list(OFFICIAL_GROUP_IG_ACCOUNTS.values())

    def sync_instagram_handles(
        self,
        site_id: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Auto-discover official personal Instagram handles from all 4 official websites."""
        members = self.ensure_members_loaded()
        targets = [m for m in members if (not site_id or m.site_id == site_id)]
        discovered = self.instagram.discover_handles_batch(targets, bypass_cache=force_refresh)

        # Preserve any user custom_ig_handles overrides
        custom_ig = self.config.get("custom_ig_handles", default={}) or {}
        to_persist: dict[tuple[str, str], str] = {}
        by_site: dict[str, int] = {}
        for (sid, mid), handle in discovered.items():
            mkey = f"{sid}:{mid}"
            effective = str(custom_ig.get(mkey) or handle or "").strip()
            if effective:
                to_persist[(sid, mid)] = effective
                by_site[sid] = by_site.get(sid, 0) + 1
            elif mkey not in custom_ig:
                # Don't overwrite previously known handles with empty on transient fetch failures
                existing = self.storage.get_member(sid, mid)
                if existing and existing.instagram_handle:
                    by_site[sid] = by_site.get(sid, 0) + 1

        if to_persist:
            self.storage.update_member_instagram_handles(to_persist)

        accounts = self.list_instagram_accounts(site_id=site_id)
        return {
            "ok": True,
            "total_members": len(targets),
            "discovered_count": len(accounts),
            "by_site": by_site,
            "accounts": accounts,
        }

    @staticmethod
    def _parse_ig_handle(raw: str) -> str:
        s = (raw or "").strip()
        if not s:
            return ""
        # Extract handle from full Instagram profile URL if provided
        m = re.search(r"instagram\.com/([A-Za-z0-9._]+)/?", s, re.IGNORECASE)
        if m:
            handle = m.group(1)
        else:
            handle = s.lstrip("@").split("?")[0].split("#")[0].strip().strip("/")
        if handle.lower() in {"p", "reel", "reels", "stories", "explore", "accounts"}:
            return ""
        if not re.fullmatch(r"[A-Za-z0-9._]{1,64}", handle):
            return ""
        return handle

    def list_custom_ig_accounts(self) -> list[dict[str, Any]]:
        raw = self.config.get("instagram", "custom_accounts", default=[])
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            h = self._parse_ig_handle(str(item.get("handle") or ""))
            if not h or h.lower() in seen:
                continue
            seen.add(h.lower())
            out.append(
                {
                    "handle": h,
                    "label": str(item.get("label") or "").strip(),
                    "added_at": str(item.get("added_at") or "").strip(),
                    "profile_url": f"https://www.instagram.com/{h}/",
                }
            )
        return out

    def add_custom_ig_account(self, target: str, label: str = "") -> dict[str, Any]:
        handle = self._parse_ig_handle(target)
        if not handle:
            return {"ok": False, "message": "无效的 Instagram 账号 ID 或主页链接"}
        accounts = self.list_custom_ig_accounts()
        for acc in accounts:
            if acc["handle"].lower() == handle.lower():
                if label.strip() and label.strip() != acc.get("label"):
                    acc["label"] = label.strip()
                    self.config.set("instagram", "custom_accounts", value=[
                        {"handle": a["handle"], "label": a["label"], "added_at": a["added_at"]}
                        for a in accounts
                    ])
                    self.config.save()
                return {"ok": True, "account": acc, "already_exists": True, "accounts": accounts}
        entry = {
            "handle": handle,
            "label": label.strip(),
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "profile_url": f"https://www.instagram.com/{handle}/",
        }
        accounts.append(entry)
        self.config.set("instagram", "custom_accounts", value=[
            {"handle": a["handle"], "label": a["label"], "added_at": a["added_at"]}
            for a in accounts
        ])
        self.config.save()
        return {"ok": True, "account": entry, "already_exists": False, "accounts": accounts}

    def remove_custom_ig_account(self, handle: str) -> dict[str, Any]:
        clean = self._parse_ig_handle(handle)
        if not clean:
            return {"ok": False, "message": "无效的 Instagram 账号 ID"}
        accounts = self.list_custom_ig_accounts()
        kept = [a for a in accounts if a["handle"].lower() != clean.lower()]
        if len(kept) == len(accounts):
            return {"ok": False, "message": f"未找到自定义账号 @{clean}"}
        self.config.set("instagram", "custom_accounts", value=[
            {"handle": a["handle"], "label": a["label"], "added_at": a["added_at"]}
            for a in kept
        ])
        self.config.save()
        return {"ok": True, "removed": clean, "accounts": kept}

    def _custom_ig_members(self) -> list[Member]:
        out: list[Member] = []
        for acc in self.list_custom_ig_accounts():
            h = acc["handle"]
            disp = acc["label"] or f"@{h}"
            out.append(
                MemberInfo(
                    site_id="other",
                    member_id=h,
                    name_ja=disp,
                    name_zh=disp,
                    blog_url=acc["profile_url"],
                    instagram_handle=h,
                    starred=True,
                )
            )
        return out

    def _official_group_ig_members(self, site_id: str | None = None) -> list[MemberInfo]:
        from .instagram import OFFICIAL_GROUP_IG_ACCOUNTS

        out: list[MemberInfo] = []
        for sid, info in OFFICIAL_GROUP_IG_ACCOUNTS.items():
            if site_id and site_id != sid:
                continue
            h = info["handle"]
            disp = info["name_zh"]
            out.append(
                MemberInfo(
                    site_id=sid,
                    member_id="official_ig",
                    name_ja=disp,
                    name_zh=disp,
                    blog_url=info["profile_url"],
                    instagram_handle=h,
                    starred=True,
                )
            )
        return out

    def _ig_target_members(self, site_id: str | None = None, starred_only: bool = False) -> list[MemberInfo]:
        members = [] if site_id == "other" else self.list_members(site_id=site_id, starred_only=starred_only)
        if site_id != "other":
            members = list(members) + self._official_group_ig_members(site_id=site_id)
        if site_id in (None, "", "other"):
            members = list(members) + self._custom_ig_members()
        return members

    def list_instagram_accounts(
        self,
        site_id: str | None = None,
        starred_only: bool = False,
    ) -> list[dict[str, Any]]:
        members = self._ig_target_members(site_id=site_id, starred_only=starred_only)
        return [
            {
                "member_key": m.member_key,
                "site_id": m.site_id,
                "member_id": m.member_id,
                "name_ja": m.name_ja,
                "name_zh": m.name_zh,
                "avatar_url": m.avatar_url,
                "instagram_handle": m.instagram_handle,
                "profile_url": f"https://www.instagram.com/{m.instagram_handle}/",
                "starred": m.starred,
                "is_custom": m.site_id == "other",
                "is_official_group": m.member_id == "official_ig",
            }
            for m in members
            if m.instagram_handle
        ]

    def _dict_to_ig_post(self, row: dict[str, Any]) -> IgPost:
        img_objs: list[IgImageItem] = []
        for ir in row.get("images") or []:
            if isinstance(ir, dict):
                img_objs.append(
                    IgImageItem(
                        site_id=row["site_id"],
                        shortcode=row["shortcode"],
                        idx=int(ir.get("idx") or 0),
                        url=ir.get("url", ""),
                        b64_url=ir.get("b64_url", ""),
                        is_video=bool(ir.get("is_video")),
                        video_url=ir.get("video_url", ""),
                        video_b64=ir.get("video_b64", ""),
                        local_path=ir.get("local_path", ""),
                        filename=ir.get("filename", ""),
                        size_bytes=int(ir.get("size_bytes") or 0),
                        downloaded=bool(ir.get("downloaded")),
                        video_local_path=ir.get("video_local_path", ""),
                        video_filename=ir.get("video_filename", ""),
                        video_size_bytes=int(ir.get("video_size_bytes") or 0),
                        video_downloaded=bool(ir.get("video_downloaded")),
                        error=ir.get("error", ""),
                    )
                )
        return IgPost(
            site_id=row["site_id"],
            shortcode=row["shortcode"],
            handle=row.get("handle", ""),
            url=row["url"],
            post_type=row.get("post_type", "image"),
            caption=row.get("caption", ""),
            caption_zh=row.get("caption_zh", ""),
            translated_blocks=list(row.get("translated_blocks") or []),
            translated_engine=row.get("translated_engine", ""),
            translated_at=row.get("translated_at", ""),
            published_at=row.get("published_at", ""),
            member_id=row.get("member_id", ""),
            member_name_ja=row.get("member_name_ja", ""),
            member_name_zh=row.get("member_name_zh", ""),
            cover_url=row.get("cover_url", ""),
            cover_b64=row.get("cover_b64", ""),
            image_urls=list(row.get("image_urls") or []),
            image_b64s=list(row.get("image_b64s") or []),
            video_url=row.get("video_url", ""),
            video_b64=row.get("video_b64", ""),
            video_local_path=row.get("video_local_path", ""),
            video_filename=row.get("video_filename", ""),
            video_size_bytes=int(row.get("video_size_bytes") or 0),
            video_downloaded=bool(row.get("video_downloaded")),
            video_count=int(row.get("video_count") or 0),
            likes_count=int(row.get("likes_count") or 0),
            comments_count=int(row.get("comments_count") or 0),
            images=img_objs,
            saved_dir=row.get("saved_dir", ""),
            downloaded_count=int(row.get("downloaded_count") or 0),
        )

    def _write_ig_translated_text_file(self, post: dict[str, Any]) -> None:
        if not self.config.get("save_post_text", default=True):
            return
        saved_dir = post.get("saved_dir") or ""
        if not saved_dir:
            return
        dest = Path(saved_dir)
        if not dest.exists() or not dest.is_dir():
            return
        header = (
            f"成员: {post.get('member_name_zh') or post.get('member_name_ja') or post.get('handle')} (@{post.get('handle')})\n"
            f"时间: {post.get('published_at')}\n"
            f"链接: {post.get('url')}\n"
            f"翻译引擎: {post.get('translated_engine') or 'google'}\n"
            f"{'=' * 44}\n\n"
        )
        cap_zh = post.get("caption_zh") or ""
        cap_orig = post.get("caption") or ""
        bilingual_lines: list[str] = []
        for blk in post.get("translated_blocks") or []:
            if blk.get("type") != "text":
                continue
            if blk.get("gap") and bilingual_lines:
                bilingual_lines.append("")
            zh_line = blk.get("text_zh") or ""
            ja_line = blk.get("text") or ""
            if zh_line:
                bilingual_lines.append(zh_line)
            if ja_line and ja_line != zh_line:
                bilingual_lines.append(f"  {ja_line}")
        content = (
            header
            + (cap_zh or cap_orig)
            + "\n\n"
            + ("=" * 44)
            + "\n【双语对照】\n\n"
            + "\n".join(bilingual_lines)
            + "\n"
        )
        try:
            (dest / "post_zh.txt").write_text(content, encoding="utf-8")
        except Exception as exc:
            logger.debug("Failed writing IG post_zh.txt for %s:%s: %s", post.get("site_id"), post.get("shortcode"), exc)

    def _resolve_member_ig_handle(self, member: MemberInfo) -> str:
        """Return a member's Instagram handle, auto-probing her official profile page on demand if missing."""
        self.enrich_member_in_place(member)
        if member.instagram_handle:
            return member.instagram_handle
        discovered = self.instagram.discover_member_handle(member)
        if discovered:
            member.instagram_handle = discovered
            self.storage.update_member_instagram_handles({(member.site_id, member.member_id): discovered})
        return member.instagram_handle

    def grab_ig_post(
        self,
        site_id: str,
        shortcode: str,
        force_refresh: bool = False,
    ) -> IgDownloadResult:
        """Download all original carousel photos AND MP4 videos of an Instagram post to local archive."""
        sc = str(shortcode).strip()

        def _refresh_ig_post(cur: IgPost | None, bypass: bool) -> IgPost | None:
            handle = cur.handle if cur else ""
            is_story = bool((cur and cur.post_type == "story") or sc.startswith("story_"))
            refreshed: IgPost | None = None
            if is_story:
                if handle:
                    try:
                        fresh_stories = self.instagram.fetch_user_stories(
                            handle,
                            site_id=site_id,
                            member_id=cur.member_id if cur else "",
                            member_name_ja=cur.member_name_ja if cur else "",
                            member_name_zh=cur.member_name_zh if cur else "",
                            bypass_cache=bypass,
                        )
                        for fs in fresh_stories:
                            self.storage.upsert_ig_post(fs)
                            if fs.shortcode == sc:
                                refreshed = fs
                    except Exception as exc:
                        logger.debug("IG story refresh before grab failed (%s:%s): %s", site_id, sc, exc)
                return refreshed or cur
            if handle:
                try:
                    fresh_list = self.instagram.fetch_user_posts(
                        handle,
                        site_id=site_id,
                        member_id=cur.member_id if cur else "",
                        member_name_ja=cur.member_name_ja if cur else "",
                        member_name_zh=cur.member_name_zh if cur else "",
                        bypass_cache=bypass,
                    )
                    for fp in fresh_list:
                        self.storage.upsert_ig_post(fp)
                        if fp.shortcode == sc:
                            refreshed = fp
                except Exception as exc:
                    logger.debug("IG refresh before grab failed (%s:%s): %s", site_id, sc, exc)
            if refreshed is None:
                try:
                    refreshed = self.instagram.fetch_post_by_shortcode(
                        sc,
                        site_id=site_id,
                        handle=handle,
                        member_id=cur.member_id if cur else "",
                        member_name_ja=cur.member_name_ja if cur else "",
                        member_name_zh=cur.member_name_zh if cur else "",
                    )
                    self.storage.upsert_ig_post(refreshed)
                except Exception as exc:
                    if cur is None:
                        raise
                    logger.debug("IG shortcode refresh failed (%s:%s): %s", site_id, sc, exc)
            return refreshed or cur

        with self._get_post_lock(f"ig:{site_id}", sc):
            row = self.storage.get_ig_post(site_id, sc)
            post: IgPost | None = self._dict_to_ig_post(row) if row else None
            needs_video_url = bool(
                post is not None
                and (post.post_type == "video" or post.video_count > 0 or any(it.is_video for it in post.images))
                and not (post.video_url or post.video_b64 or any(it.video_url or it.video_b64 for it in post.images))
            )
            did_refresh = False
            if post is None or force_refresh or not post.image_urls or needs_video_url:
                post = _refresh_ig_post(post, bypass=bool(force_refresh or needs_video_url))
                did_refresh = True
            if post is None:
                raise RuntimeError(f"未能加载 Instagram 动态 {site_id}:{sc}")

            result = self.instagram.download_post(post)
            # Signed Instagram CDN URLs expire after a few hours; auto-refresh once on failure and retry!
            if not did_refresh and (result.failed_count > 0 or result.videos_failed_count > 0):
                fresh_post = _refresh_ig_post(post, bypass=True)
                if fresh_post is not None:
                    post = fresh_post
                    result = self.instagram.download_post(post)
            self.storage.save_ig_downloaded_images(post, result.post.images, result.saved_dir)

        if (
            self.config.get("translation", "enabled", default=True)
            and self.config.get("translation", "auto_translate_new", default=False)
            and (post.caption or "").strip()
        ):
            try:
                self.translate_ig_post(site_id, sc, force=False)
            except Exception as exc:
                logger.warning("Auto-translate failed for IG %s:%s: %s", site_id, sc, exc)

        self.event_bus.publish("ig_post_grabbed", result.to_dict())
        return result

    def translate_ig_post(
        self,
        site_id: str,
        shortcode: str,
        force: bool = False,
    ) -> dict[str, Any]:
        """Translate an Instagram post's caption into Simplified Chinese (cached permanently in SQLite)."""
        if not self.config.get("translation", "enabled", default=True):
            raise ValueError("翻译功能已在设置中关闭")
        sc = str(shortcode).strip()
        with self._get_post_lock(f"igtr:{site_id}", sc):
            post = self.storage.get_ig_post(site_id, sc)
            if not post:
                raise ValueError(f"未找到 Instagram 动态 {site_id}:{sc}")
            if not force and post.get("translated"):
                self._write_ig_translated_text_file(post)
                return {"ok": True, "cached": True, "post": post}
            caption = (post.get("caption") or "").strip()
            if not caption:
                return {"ok": True, "cached": True, "post": post}
            members = self.list_members()
            tr = self.translator.translate_post(
                title="",
                body_text=caption,
                content_blocks=None,
                members=members,
            )
            self.storage.save_ig_translation(
                site_id,
                sc,
                caption_zh=tr["body_zh"],
                translated_blocks=tr["translated_blocks"],
                engine=tr["engine"],
            )
            updated = self.storage.get_ig_post(site_id, sc) or post
            self._write_ig_translated_text_file(updated)
            return {"ok": True, "cached": False, "post": updated}

    def get_ig_post_zip(self, site_id: str, shortcode: str) -> tuple[bytes, str] | None:
        post = self.storage.get_ig_post(site_id, shortcode)
        files: list[Path] = []
        if post:
            for img in post.get("images", []):
                lp = img.get("local_path", "")
                if lp and Path(lp).exists():
                    files.append(Path(lp))
                vlp = img.get("video_local_path", "")
                if vlp and Path(vlp).exists():
                    files.append(Path(vlp))
        if not files:
            res = self.grab_ig_post(site_id, shortcode)
            for i in res.post.images:
                if i.local_path and Path(i.local_path).exists():
                    files.append(Path(i.local_path))
                if i.video_local_path and Path(i.video_local_path).exists():
                    files.append(Path(i.video_local_path))
            post = self.storage.get_ig_post(site_id, shortcode) or post
        if not files or not post:
            return None
        data = self.downloader.build_zip_bytes(files)
        label = post.get("member_name_zh") or post.get("handle") or site_id
        date_str = (post.get("published_at") or "")[:10]
        filename = f"IG_{label}_{date_str}_{shortcode}.zip".strip("_")
        return data, filename

    def _is_ig_story_archived(self, site_id: str, shortcode: str) -> bool:
        row = self.storage.get_ig_post(site_id, shortcode)
        if not row:
            return False
        if row.get("video_count") and not (row.get("video_downloaded") and row.get("video_exists")):
            return False
        return int(row.get("downloaded_count") or 0) > 0

    def _resolve_ig_target(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str = "",
    ) -> tuple[bool, MemberInfo | None, str, str, dict[str, Any] | None]:
        """Resolve an IG query/@handle/member_id into (ok, member, target_handle, eff_site, error_payload)."""
        q_raw = (query or "").strip()
        if not handle and q_raw and "instagram.com/" in q_raw.lower():
            parsed_h = clean_ig_handle(q_raw)
            if parsed_h:
                handle = parsed_h
        if not handle and q_raw.startswith("@"):
            handle = clean_ig_handle(q_raw)

        member: MemberInfo | None = None
        candidates: list[MemberMatch] = []
        if handle:
            clean_h = clean_ig_handle(handle)
            if not clean_h:
                return False, None, "", "", {"ok": False, "message": f"无效的 Instagram 用户名：{handle}"}
            for cand in self.list_members(site_id=site_id):
                if cand.instagram_handle.lower() == clean_h.lower():
                    member = cand
                    break
            eff_site = member.site_id if member else (site_id or "custom")
            if not member:
                for sid_k, grp in OFFICIAL_GROUP_IG_ACCOUNTS.items():
                    if grp["handle"].lower() == clean_h.lower():
                        eff_site = sid_k
                        break
            return True, member, clean_h, eff_site, None

        if site_id and member_id:
            member = self.storage.get_member(site_id, member_id)
            if not member:
                self.sync_members(site_id=site_id, fetch_avatars=False)
                member = self.storage.get_member(site_id, member_id)
            if member:
                self.enrich_member_in_place(member)
        else:
            member, candidates = self.resolve_member_strict(q_raw, site_id=site_id)

        if not member:
            maybe_h = clean_ig_handle(q_raw)
            if maybe_h and any(ch in maybe_h for ch in (".", "_")):
                for cand in self.list_members(site_id=site_id):
                    if cand.instagram_handle.lower() == maybe_h.lower():
                        member = cand
                        break
                if not member:
                    eff_site = site_id or "custom"
                    for sid_k, grp in OFFICIAL_GROUP_IG_ACCOUNTS.items():
                        if grp["handle"].lower() == maybe_h.lower():
                            eff_site = sid_k
                            break
                    return True, None, maybe_h, eff_site, None

        if not member:
            return False, None, "", "", {
                "ok": False,
                "ambiguous": len(candidates) > 1,
                "message": (
                    "找到多位匹配的成员，请输入更具体的名字或点击下方候选成员"
                    if len(candidates) > 1
                    else f"未找到匹配「{q_raw}」的成员，可输入中文简称或直接输入 @IG用户名"
                ),
                "candidates": [c.to_dict() for c in candidates],
            }

        target_handle = self._resolve_member_ig_handle(member)
        if not target_handle:
            return False, member, "", member.site_id, {
                "ok": False,
                "member": member.to_dict(),
                "message": (
                    f"{member.name_zh or member.name_ja} 官网暂未登记个人 Instagram 账号"
                    "（可在「成员 & 简称」页手动绑定或先点击「同步官网 IG 账号」）"
                ),
            }
        return True, member, target_handle, member.site_id, None

    def latest_ig_link(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str = "",
        auto_grab: bool = False,
    ) -> dict[str, Any]:
        """Resolve a member's newest Instagram post link across every available mirror endpoint.

        This is the fallback path: even when the archive list looks stale (or a mirror endpoint
        lags), this always reports the freshest shortcode the mirrors can see, tells you which
        endpoint supplied it, and can immediately archive it with auto_grab=True.
        """
        ok, member, target_handle, eff_site, err_payload = self._resolve_ig_target(
            query=(query or "").strip(),
            site_id=site_id,
            member_id=member_id,
            handle=handle,
        )
        if not ok:
            assert err_payload is not None
            return err_payload

        resolved = self.instagram.resolve_latest_post(target_handle, bypass_cache=True)
        if not resolved.get("ok"):
            return {
                "ok": False,
                "handle": target_handle,
                "member": member.to_dict() if member else None,
                "message": f"所有镜像接口都没能取到 @{target_handle} 的最新贴，请稍后再试或直接粘贴帖子链接。",
                "sources": resolved.get("sources") or [],
                "errors": resolved.get("errors") or [],
            }

        sc = str(resolved.get("shortcode") or "")
        stored = self.storage.list_ig_posts(
            site_id=eff_site if member else None,
            handle=target_handle,
            content_kind="posts",
            limit=1,
        )
        stored_sc = stored[0].get("shortcode") if stored else ""
        stored_at = (stored[0].get("published_at") or "") if stored else ""
        is_new = bool(sc) and sc != stored_sc

        payload: dict[str, Any] = {
            "ok": True,
            "handle": target_handle,
            "member": member.to_dict() if member else None,
            "shortcode": sc,
            "url": resolved.get("url") or f"https://www.instagram.com/p/{sc}/",
            "published_at": resolved.get("published_at") or "",
            "source": resolved.get("source") or "",
            "sources": resolved.get("sources") or [],
            "stored_shortcode": stored_sc,
            "stored_published_at": stored_at,
            "is_new": is_new,
        }

        if auto_grab and is_new:
            try:
                payload["grab"] = self.grab_ig_post(eff_site, sc).to_dict()
            except Exception as exc:
                payload["grab_error"] = str(exc)
        return payload

    def grab_member_ig_latest(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str = "",
        count: int = 1,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """
        Grab the latest `count` Instagram post(s) and all carousel original images for a member
        specified by Chinese name/nickname/abbreviation, (site_id, member_id), @handle, or IG URL.
        """
        count = max(1, min(int(count), 12))
        q_raw = (query or "").strip()

        # 1. Direct Instagram Story or post/reel URL pasted by user
        if q_raw and "instagram.com/" in q_raw.lower():
            story_handle, _ = parse_ig_story_url(q_raw)
            if story_handle:
                return self.grab_member_ig_stories(
                    handle=story_handle,
                    site_id=site_id,
                    force_refresh=force_refresh,
                )
            url_handle, url_sc = parse_ig_post_url(q_raw)
            if url_sc:
                matched_member: MemberInfo | None = None
                if url_handle:
                    for cand in self.list_members():
                        if cand.instagram_handle.lower() == url_handle.lower():
                            matched_member = cand
                            break
                eff_site = matched_member.site_id if matched_member else (site_id or "custom")
                post = self.instagram.fetch_post_by_shortcode(
                    url_sc,
                    site_id=eff_site,
                    handle=url_handle,
                    member_id=matched_member.member_id if matched_member else "",
                    member_name_ja=matched_member.name_ja if matched_member else "",
                    member_name_zh=matched_member.name_zh if matched_member else "",
                )
                self.storage.upsert_ig_post(post)
                dl = self.grab_ig_post(post.site_id, post.shortcode)
                return {
                    "ok": True,
                    "member": matched_member.to_dict() if matched_member else None,
                    "handle": post.handle,
                    "results": [dl.to_dict()],
                    "total_posts": 1,
                    "total_images": dl.total_images,
                    "downloaded_now": dl.downloaded_now,
                    "skipped_existing": dl.skipped_existing,
                    "failed_count": dl.failed_count,
                }

        ok, member, target_handle, eff_site, err_payload = self._resolve_ig_target(
            query=q_raw,
            site_id=site_id,
            member_id=member_id,
            handle=handle,
        )
        if not ok:
            assert err_payload is not None
            return err_payload

        posts = self.instagram.fetch_user_posts(
            target_handle,
            site_id=eff_site,
            member_id=member.member_id if member else "",
            member_name_ja=member.name_ja if member else f"@{target_handle}",
            member_name_zh=member.name_zh if member else f"@{target_handle}",
            bypass_cache=force_refresh,
        )
        if not posts:
            return {
                "ok": False,
                "member": member.to_dict() if member else None,
                "handle": target_handle,
                "message": f"未在 @{target_handle} 获取到公开的 Instagram 动态",
            }

        for p in posts:
            self.storage.upsert_ig_post(p)

        results: list[IgDownloadResult] = []
        for p in posts[:count]:
            res = self.grab_ig_post(p.site_id, p.shortcode)
            results.append(res)

        # Nothing new in the feed (e.g. the member only posted a 24h Story): fall back to
        # her active stories so "抓取 IG 原图" never silently returns an already-archived post.
        stories_new = 0
        stories_included = False
        if sum(r.downloaded_now for r in results) == 0 and bool(
            self.config.get("instagram", "stories_enabled", default=False)
        ):
            try:
                stories = self.instagram.fetch_user_stories(
                    target_handle,
                    site_id=eff_site,
                    member_id=member.member_id if member else "",
                    member_name_ja=member.name_ja if member else f"@{target_handle}",
                    member_name_zh=member.name_zh if member else f"@{target_handle}",
                    bypass_cache=True,
                )
                for s_item in stories:
                    if self.storage.upsert_ig_post(s_item):
                        stories_new += 1
                    if not self._is_ig_story_archived(s_item.site_id, s_item.shortcode):
                        results.append(self.grab_ig_post(s_item.site_id, s_item.shortcode))
                        stories_included = True
            except Exception as exc:
                logger.debug("story fallback for @%s failed: %s", target_handle, exc)

        return {
            "ok": True,
            "member": member.to_dict() if member else None,
            "handle": target_handle,
            "results": [r.to_dict() for r in results],
            "total_posts": len(results),
            "stories_included": stories_included,
            "stories_new": stories_new,
            "total_images": sum(r.total_images for r in results),
            "downloaded_now": sum(r.downloaded_now for r in results),
            "skipped_existing": sum(r.skipped_existing for r in results),
            "failed_count": sum(r.failed_count for r in results),
        }

    def grab_member_ig_stories(
        self,
        query: str = "",
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Fetch and permanently archive all active 24h public Instagram Stories for a member or @handle."""
        q_raw = (query or "").strip()
        if not handle and q_raw and "instagram.com/" in q_raw.lower():
            sh, _ = parse_ig_story_url(q_raw)
            if sh:
                handle = sh

        ok, member, target_handle, eff_site, err_payload = self._resolve_ig_target(
            query=q_raw,
            site_id=site_id,
            member_id=member_id,
            handle=handle,
        )
        if not ok:
            assert err_payload is not None
            return err_payload

        stories = self.instagram.fetch_user_stories(
            target_handle,
            site_id=eff_site,
            member_id=member.member_id if member else "",
            member_name_ja=member.name_ja if member else f"@{target_handle}",
            member_name_zh=member.name_zh if member else f"@{target_handle}",
            bypass_cache=force_refresh,
        )
        if not stories:
            who = (member.name_zh or member.name_ja) if member else f"@{target_handle}"
            return {
                "ok": True,
                "empty": True,
                "member": member.to_dict() if member else None,
                "handle": target_handle,
                "results": [],
                "total_stories": 0,
                "new_count": 0,
                "total_images": 0,
                "total_videos": 0,
                "downloaded_now": 0,
                "videos_downloaded_now": 0,
                "failed_count": 0,
                "message": f"{who} (@{target_handle}) 当前 24 小时内暂无公开快拍",
            }

        new_count = 0
        for s_item in stories:
            if self.storage.upsert_ig_post(s_item):
                new_count += 1

        results: list[IgDownloadResult] = []
        for s_item in stories:
            res = self.grab_ig_post(s_item.site_id, s_item.shortcode)
            results.append(res)

        return {
            "ok": True,
            "empty": False,
            "member": member.to_dict() if member else None,
            "handle": target_handle,
            "results": [r.to_dict() for r in results],
            "total_stories": len(results),
            "new_count": new_count,
            "total_images": sum(r.total_images for r in results),
            "total_videos": sum(r.total_videos for r in results),
            "downloaded_now": sum(r.downloaded_now for r in results),
            "videos_downloaded_now": sum(r.videos_downloaded_now for r in results),
            "skipped_existing": sum(r.skipped_existing for r in results),
            "failed_count": sum(r.failed_count for r in results),
        }

    def _rotated_ig_targets(
        self,
        targets: list[MemberInfo],
        limit_members: int,
        state_key: str,
    ) -> list[MemberInfo]:
        """Pick the members to refresh: starred first, then a rotating cursor over the rest.

        The old behaviour always refreshed the same first N members, so accounts whose
        handle sorted late (e.g. a freshly posting member in a large group) were never
        checked by tab entry or the manual buttons. Rotating the cursor guarantees every
        account is eventually covered across repeated refreshes.
        """
        if not targets:
            return []
        if limit_members <= 0:
            return targets
        if len(targets) <= limit_members:
            return targets

        starred = [m for m in targets if m.starred]
        rest = [m for m in targets if not m.starred]
        if not rest:
            return starred[:limit_members]

        slots = max(1, limit_members - len(starred))
        try:
            cursor = int(self.storage.get_state(state_key, "0") or 0)
        except (TypeError, ValueError):
            cursor = 0
        start = cursor % len(rest)
        rotated = rest[start:] + rest[:start]
        picked = (starred + rotated)[:limit_members]
        self.storage.set_state(state_key, str((start + slots) % len(rest)))
        return picked

    def refresh_instagram_posts(
        self,
        site_id: str | None = None,
        member_key: str | None = None,
        starred_only: bool = False,
        limit_members: int = 8,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Refresh latest Instagram posts for selected member(s) without hammering upstream."""
        if site_id == "following" and not member_key:
            return self.refresh_ig_following_feed(scroll_rounds=3)
        members = self._ig_target_members(site_id=site_id, starred_only=starred_only)
        if member_key:
            targets = [m for m in members if m.member_key == member_key]
            if targets and not targets[0].instagram_handle:
                self._resolve_member_ig_handle(targets[0])
            targets = [m for m in targets if m.instagram_handle]
        else:
            targets = [m for m in members if m.instagram_handle]
            if not targets and not starred_only:
                # Auto-discover official handles once if none synced yet
                self.sync_instagram_handles(site_id=site_id, force_refresh=False)
                members = self._ig_target_members(site_id=site_id, starred_only=starred_only)
                targets = [m for m in members if m.instagram_handle]
            # Prioritize starred members first, then most recently active across all 4 groups
            targets.sort(key=lambda m: (0 if m.starred else 1, m.latest_activity_at == "", m.site_id, m.name_ja))
            targets = self._rotated_ig_targets(targets, limit_members, "ig_posts_refresh_cursor")

        fetched = 0
        new_count = 0
        checked_handles: list[str] = []
        errors: list[str] = []
        stealth = bool(self.config.get("monitor", "stealth_jitter", default=True))

        wv_results: dict[str, list[IgPost]] = {}
        ig_auth_st = self.ig_auth_status()
        if ig_auth_st.get("logged_in") and not ig_auth_st.get("expired") and targets:
            def _on_wv_member(done: int, total: int, tgt: dict[str, str], _posts: list[IgPost]) -> None:
                self.event_bus.publish(
                    "ig_refresh_progress",
                    {
                        "done": done,
                        "total": total,
                        "name": tgt.get("member_name_zh") or tgt.get("member_name_ja") or tgt.get("handle", ""),
                        "handle": tgt.get("handle", ""),
                        "new_count": new_count,
                    },
                )

            try:
                wv_results = self.instagram.fetch_profiles_via_playwright(
                    [
                        {
                            "handle": m.instagram_handle,
                            "site_id": m.site_id,
                            "member_id": m.member_id,
                            "member_name_ja": m.name_ja,
                            "member_name_zh": m.name_zh,
                        }
                        for m in targets
                        if m.instagram_handle
                    ],
                    on_member=_on_wv_member,
                )
            except Exception as exc:
                logger.warning("refresh_instagram_posts batch WebView failed: %s", exc)

        for idx_m, m in enumerate(targets):
            hl = (m.instagram_handle or "").lower()
            if hl in wv_results:
                posts = wv_results[hl]
                checked_handles.append(m.instagram_handle)
                for p in posts:
                    if self.storage.upsert_ig_post(p):
                        new_count += 1
                    fetched += 1
                continue

            if idx_m > 0 and not force_refresh and stealth:
                time.sleep(random.uniform(0.8, 1.5))
            self.event_bus.publish(
                "ig_refresh_progress",
                {
                    "done": idx_m + 1,
                    "total": len(targets),
                    "name": m.name_zh or m.name_ja,
                    "handle": m.instagram_handle,
                    "new_count": new_count,
                },
            )
            try:
                posts = self.instagram.fetch_user_posts(
                    m.instagram_handle,
                    site_id=m.site_id,
                    member_id=m.member_id,
                    member_name_ja=m.name_ja,
                    member_name_zh=m.name_zh,
                    bypass_cache=force_refresh,
                )
                checked_handles.append(m.instagram_handle)
                for p in posts:
                    if self.storage.upsert_ig_post(p):
                        new_count += 1
                    fetched += 1
            except Exception as exc:
                errors.append(f"{m.name_zh or m.name_ja}(@{m.instagram_handle}): {exc}")
                logger.warning("refresh_instagram_posts(%s) failed: %s", m.instagram_handle, exc)

        warnings: list[str] = []
        ig_warn = getattr(self.instagram, "_last_fallback_warning", "")
        if ig_warn:
            warnings.append(ig_warn)
            self.instagram._last_fallback_warning = ""
        return {
            "ok": len(errors) < len(targets) if targets else True,
            "checked_members": len(checked_handles),
            "fetched": fetched,
            "new_count": new_count,
            "errors": errors,
            "warnings": warnings,
        }

    def refresh_instagram_stories(
        self,
        site_id: str | None = None,
        member_key: str | None = None,
        starred_only: bool = False,
        limit_members: int = 8,
        auto_download: bool = True,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Refresh active 24h Instagram Stories for target member(s) and permanently archive media locally."""
        members = self._ig_target_members(site_id=site_id, starred_only=starred_only)
        if member_key:
            targets = [m for m in members if m.member_key == member_key]
            if targets and not targets[0].instagram_handle:
                self._resolve_member_ig_handle(targets[0])
            targets = [m for m in targets if m.instagram_handle]
        else:
            targets = [m for m in members if m.instagram_handle]
            targets.sort(key=lambda m: (0 if m.starred else 1, m.latest_activity_at == "", m.site_id, m.name_ja))
            targets = self._rotated_ig_targets(targets, limit_members, "ig_stories_refresh_cursor")

        fetched = 0
        new_count = 0
        archived_count = 0
        checked_handles: list[str] = []
        errors: list[str] = []
        stealth = bool(self.config.get("monitor", "stealth_jitter", default=True))

        for idx_m, m in enumerate(targets):
            if idx_m > 0 and not force_refresh and stealth:
                time.sleep(random.uniform(0.8, 1.5))
            self.event_bus.publish(
                "ig_refresh_progress",
                {
                    "done": idx_m + 1,
                    "total": len(targets),
                    "name": m.name_zh or m.name_ja,
                    "handle": m.instagram_handle,
                    "new_count": new_count,
                },
            )
            try:
                stories = self.instagram.fetch_user_stories(
                    m.instagram_handle,
                    site_id=m.site_id,
                    member_id=m.member_id,
                    member_name_ja=m.name_ja,
                    member_name_zh=m.name_zh,
                    bypass_cache=force_refresh,
                )
                checked_handles.append(m.instagram_handle)
                for s_item in stories:
                    is_new = self.storage.upsert_ig_post(s_item)
                    if is_new:
                        new_count += 1
                    fetched += 1
                    if auto_download and (is_new or not self._is_ig_story_archived(s_item.site_id, s_item.shortcode)):
                        try:
                            self.grab_ig_post(s_item.site_id, s_item.shortcode)
                            archived_count += 1
                        except Exception as dl_exc:
                            errors.append(f"{m.name_zh}(@{m.instagram_handle}) 快拍下载: {dl_exc}")
            except Exception as exc:
                errors.append(f"{m.name_zh or m.name_ja}(@{m.instagram_handle}): {exc}")
                logger.warning("refresh_instagram_stories(%s) failed: %s", m.instagram_handle, exc)

        return {
            "ok": len(errors) < len(targets) if targets else True,
            "checked_members": len(checked_handles),
            "fetched": fetched,
            "new_count": new_count,
            "archived_count": archived_count,
            "errors": errors,
        }

    def list_ig_posts(
        self,
        site_id: str | None = None,
        member_id: str | None = None,
        handle: str | None = None,
        starred_only: bool = False,
        downloaded_only: bool = False,
        content_kind: str = "all",
        query: str = "",
        limit: int = 40,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        starred_keys = self.config.get("starred_members", default=[]) if starred_only else None
        q = (query or "").strip()
        if q and not member_id and not handle:
            if q.startswith("@"):
                handle = clean_ig_handle(q)
                q = ""
            else:
                mem, _ = self.resolve_member_strict(q, site_id=site_id)
                if mem:
                    site_id = mem.site_id
                    member_id = mem.member_id
                    q = ""
        return self.storage.list_ig_posts(
            site_id=site_id,
            member_id=member_id,
            handle=handle,
            starred_keys=starred_keys,
            downloaded_only=downloaded_only,
            content_kind=content_kind,
            query=q,
            limit=limit,
            offset=offset,
        )

    def load_more_ig_posts(
        self,
        *,
        site_id: str | None = None,
        handle: str | None = None,
        starred_only: bool = False,
        downloaded_only: bool = False,
        content_kind: str = "all",
        offset: int = 0,
        count: int = 10,
    ) -> dict[str, Any]:
        """
        Load next `count` (default 10) chronologically sorted IG posts or stories.
        If local SQLite cache runs low, gently fetches up to 3 unfetched IG members from the filtered group
        so the timeline expands across all members chronologically instead of stopping at 1-2 members.
        """
        count = max(1, min(int(count), 30))
        offset = max(0, int(offset))
        kind = (content_kind or "all").strip().lower()

        if site_id == "following":
            local_posts = self.list_ig_posts(
                site_id="following",
                handle=handle,
                downloaded_only=downloaded_only,
                content_kind=kind,
                limit=count,
                offset=offset,
            )
            fetched_new = 0
            if len(local_posts) < count:
                rounds = max(6, min(15, 5 + offset // 3))
                sync_res = self.refresh_ig_following_feed(scroll_rounds=rounds)
                fetched_new = int(sync_res.get("new_count") or 0)
                local_posts = self.list_ig_posts(
                    site_id="following",
                    handle=handle,
                    downloaded_only=downloaded_only,
                    content_kind=kind,
                    limit=count,
                    offset=offset,
                )
            return {
                "ok": True,
                "posts": local_posts,
                "fetched_new": fetched_new,
                "has_more": True,
                "stats": self.storage.get_stats(),
            }
        target_total = offset + count
        fetched_from_web = 0
        new_count = 0
        checked_members = 0
        errors: list[str] = []

        existing = self.list_ig_posts(
            site_id=site_id,
            handle=handle,
            starred_only=starred_only,
            downloaded_only=downloaded_only,
            content_kind=kind,
            limit=target_total + 1,
            offset=0,
        )

        # Gradual history crawl: every "加载更多" click refreshes a small batch of members,
        # rotating through the roster so repeated clicks slowly accumulate history across all
        # members (the mirror only exposes each member's newest page, so depth comes from
        # revisiting members over time rather than from paging one profile).
        ig_cfg = self.config.get("instagram", default={}) or {}
        backfill_batch = max(1, min(int(ig_cfg.get("backfill_batch_size", 3)), 10))
        min_revisit = max(0.0, float(ig_cfg.get("backfill_min_revisit_seconds", 120)))
        can_backfill = not downloaded_only
        crawl_more = False
        if can_backfill:
            members = [m for m in self.list_members(site_id=site_id, starred_only=starred_only) if m.instagram_handle]
            if handle:
                members = [m for m in members if m.instagram_handle.lower() == handle.strip().lstrip("@").lower()]
            now_ts = time.time()
            eligible = []
            for m in members:
                try:
                    last = float(self.storage.get_state(f"ig_crawl_ts:{m.instagram_handle.lower()}", "0") or 0)
                except (TypeError, ValueError):
                    last = 0.0
                if now_ts - last >= min_revisit:
                    eligible.append(m)
            if eligible:
                if handle:
                    batch_mems = eligible[:1]
                else:
                    batch_mems = self._rotated_ig_targets(eligible, backfill_batch, "ig_loadmore_cursor")
                crawl_more = True
                auto_dl_s = bool(ig_cfg.get("auto_download_stories", False))
                stealth = bool(self.config.get("monitor", "stealth_jitter", default=True))
                for idx_m, m in enumerate(batch_mems):
                    if idx_m > 0 and stealth:
                        time.sleep(random.uniform(0.8, 1.5))
                    try:
                        if kind == "stories":
                            items = self.instagram.fetch_user_stories(
                                m.instagram_handle,
                                site_id=m.site_id,
                                member_id=m.member_id,
                                member_name_ja=m.name_ja,
                                member_name_zh=m.name_zh,
                                bypass_cache=False,
                            )
                        else:
                            items = self.instagram.fetch_user_posts(
                                m.instagram_handle,
                                site_id=m.site_id,
                                member_id=m.member_id,
                                member_name_ja=m.name_ja,
                                member_name_zh=m.name_zh,
                                bypass_cache=False,
                            )
                        checked_members += 1
                        self.storage.set_state(f"ig_crawl_ts:{m.instagram_handle.lower()}", str(int(now_ts)))
                        for p in items:
                            is_n = self.storage.upsert_ig_post(p)
                            if is_n:
                                new_count += 1
                            fetched_from_web += 1
                            if kind == "stories" and auto_dl_s and (is_n or not self._is_ig_story_archived(p.site_id, p.shortcode)):
                                try:
                                    self.grab_ig_post(p.site_id, p.shortcode)
                                except Exception:
                                    pass
                    except Exception as exc:
                        errors.append(f"{m.name_zh}(@{m.instagram_handle}): {exc}")
                        logger.warning("load_more_ig_posts(%s) failed: %s", m.instagram_handle, exc)
                existing = self.list_ig_posts(
                    site_id=site_id,
                    handle=handle,
                    starred_only=starred_only,
                    downloaded_only=downloaded_only,
                    content_kind=kind,
                    limit=target_total + 1,
                    offset=0,
                )

        all_posts = existing[:target_total]
        slice_posts = all_posts[offset : offset + count]
        has_more = (len(existing) > target_total) or crawl_more

        return {
            "ok": True,
            "posts": slice_posts,
            "all_posts": all_posts if new_count > 0 else None,
            "has_more": has_more,
            "backfill_available": crawl_more,
            "checked_members": checked_members,
            "fetched_from_web": fetched_from_web,
            "new_count": new_count,
            "errors": errors,
            "stats": self.storage.stats(),
        }

    def check_instagram_updates(
        self,
        force: bool = False,
        web_base_url: str = "",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """
        Stealth-paced background monitor pass for member Instagram updates:
        - Uses round-robin batching (default 4 members/cycle) + randomized 2.5~5.5s spacing so traffic stays quiet.
        - Seeds each monitored member on first check so initial seed doesn't spam notifications.
        - Auto-downloads new posts' photos & videos per monitor.auto_download_mode.
        - Fires SSE, Windows Toast, Bark/Webhook & records in notifications table.
        """
        ig_cfg = self.config.get("instagram", default={}) or {}
        mon_cfg = self.config.get("monitor", default={}) or {}
        scope = str(ig_cfg.get("monitor_scope") or "starred_only")
        batch_size = max(1, min(int(ig_cfg.get("monitor_batch_size", 25)), 80))
        stealth = bool(mon_cfg.get("stealth_jitter", True))
        auto_dl_mode = mon_cfg.get("auto_download_mode", "all")
        notify_mode = mon_cfg.get("notify_mode", "all")
        notify_on_seed = bool(mon_cfg.get("notify_on_initial_seed", False))
        starred_set = set(self.config.get("starred_members", default=[]))

        members = self._ig_target_members(site_id=None, starred_only=(scope == "starred_only"))
        all_targets = [m for m in members if m.instagram_handle]
        # If starred_only is selected but user hasn't starred any IG member yet, gently rotate a small slice
        # of active IG members so background IG updates still work out-of-the-box without bursting.
        if not all_targets and scope == "starred_only" and not starred_set:
            all_targets = [m for m in self.list_members(starred_only=False) if m.instagram_handle]
            batch_size = min(batch_size, 3)

        if not force and len(all_targets) > batch_size:
            all_targets.sort(key=lambda m: (0 if m.starred else 1, m.member_key))
            try:
                cursor = int(self.storage.get_state("ig_monitor_cursor", "0") or "0") % len(all_targets)
            except ValueError:
                cursor = 0
            rotated = all_targets[cursor:] + all_targets[:cursor]
            targets = rotated[:batch_size]
            self.storage.set_state("ig_monitor_cursor", str((cursor + len(targets)) % len(all_targets)))
        else:
            targets = all_targets

        new_posts_out: list[dict[str, Any]] = []
        errors: list[str] = []

        def _handle_newly_discovered(
            newly_list: list[IgPost],
            is_starred: bool,
        ) -> None:
            should_download = auto_dl_mode == "all" or (auto_dl_mode == "starred_only" and is_starred)
            should_notify = notify_mode == "all" or (notify_mode == "starred_only" and is_starred)
            if not (should_download or should_notify) or not newly_list:
                return
            for p in reversed(newly_list):
                try:
                    if should_download:
                        dl_res = self.grab_ig_post(p.site_id, p.shortcode)
                        p = dl_res.post
                    p.is_new = True
                    if should_notify:
                        channels = self.notifier.notify_new_ig_post(p, web_base_url=web_base_url)
                        pseudo_blog = BlogPost(
                            site_id=p.site_id,
                            post_id=f"ig:{p.shortcode}",
                            url=p.url,
                            title=f"[IG] {(p.caption or '').strip().splitlines()[0][:40] if (p.caption or '').strip() else '@' + p.handle}",
                            published_at=p.published_at,
                            member_id=p.member_id,
                            member_name_ja=p.member_name_ja,
                            member_name_zh=p.member_name_zh,
                            image_urls=p.image_urls,
                            saved_dir=p.saved_dir,
                            downloaded_count=p.downloaded_count,
                        )
                        self.storage.record_notification(pseudo_blog, channels)
                    new_posts_out.append(p.to_dict())
                except Exception as exc:
                    errors.append(f"{p.site_id}:{p.shortcode}: {exc}")
                    logger.warning("Failed handling new IG post %s:%s: %s", p.site_id, p.shortcode, exc)

        # Batch WebView GraphQL check when user is logged into IG: visits all target members'
        # official IG profiles in ONE shared headless Edge session (no 429, no mirror lag, works
        # regardless of whether user follows those members).
        webview_results: dict[str, list[IgPost]] = {}
        ig_auth_st = self.ig_auth_status()
        if ig_auth_st.get("logged_in") and not ig_auth_st.get("expired") and targets:
            try:
                webview_results = self.instagram.fetch_profiles_via_playwright(
                    [
                        {
                            "handle": m.instagram_handle,
                            "site_id": m.site_id,
                            "member_id": m.member_id,
                            "member_name_ja": m.name_ja,
                            "member_name_zh": m.name_zh,
                        }
                        for m in targets
                        if m.instagram_handle
                    ],
                    stop_event=stop_event,
                )
            except Exception as exc:
                logger.warning("IG monitor batch WebView failed: %s", exc)

        for idx_m, m in enumerate(targets):
            if stop_event is not None and stop_event.is_set():
                break
            hl = (m.instagram_handle or "").lower()
            seed_key = f"ig_seeded:{m.member_key}"
            already_seeded = self.storage.get_state(seed_key) == "1"

            if hl in webview_results:
                posts = webview_results[hl]
            else:
                if idx_m > 0 and not force and stealth:
                    gap = random.uniform(2.5, 5.5)
                    if stop_event is not None:
                        if stop_event.wait(timeout=gap):
                            break
                    else:
                        time.sleep(gap)
                try:
                    posts = self.instagram.fetch_user_posts(
                        m.instagram_handle,
                        site_id=m.site_id,
                        member_id=m.member_id,
                        member_name_ja=m.name_ja,
                        member_name_zh=m.name_zh,
                        bypass_cache=force,
                    )
                except Exception as exc:
                    errors.append(f"{m.name_zh}(@{m.instagram_handle}): {exc}")
                    posts = []

            newly_discovered: list[IgPost] = []
            for p in posts:
                if self.storage.upsert_ig_post(p):
                    newly_discovered.append(p)

            is_starred = m.member_key in starred_set
            if not already_seeded:
                self.storage.set_state(seed_key, "1")
                if not notify_on_seed:
                    newly_discovered = []

            _handle_newly_discovered(newly_discovered, is_starred)

            # Check active 24h IG Stories for this member and permanently archive before expiration
            if bool(ig_cfg.get("stories_enabled", False)):
                story_seed_key = f"ig_stories_seeded:{m.member_key}"
                story_already_seeded = self.storage.get_state(story_seed_key) == "1"
                try:
                    stories = self.instagram.fetch_user_stories(
                        m.instagram_handle,
                        site_id=m.site_id,
                        member_id=m.member_id,
                        member_name_ja=m.name_ja,
                        member_name_zh=m.name_zh,
                        bypass_cache=force,
                    )
                except Exception as exc_s:
                    logger.debug("IG stories check(%s) failed: %s", m.instagram_handle, exc_s)
                    stories = []

                new_stories: list[IgPost] = []
                auto_dl_stories = bool(ig_cfg.get("auto_download_stories", False))
                for s_item in stories:
                    if self.storage.upsert_ig_post(s_item):
                        new_stories.append(s_item)
                    elif auto_dl_stories and not self._is_ig_story_archived(s_item.site_id, s_item.shortcode):
                        try:
                            self.grab_ig_post(s_item.site_id, s_item.shortcode)
                        except Exception:
                            pass

                if not story_already_seeded:
                    self.storage.set_state(story_seed_key, "1")
                    if auto_dl_stories:
                        for s_item in stories:
                            try:
                                if not self._is_ig_story_archived(s_item.site_id, s_item.shortcode):
                                    self.grab_ig_post(s_item.site_id, s_item.shortcode)
                            except Exception:
                                pass
                    if not notify_on_seed:
                        continue

                should_dl_s = auto_dl_stories or should_download
                for s_item in reversed(new_stories):
                    try:
                        if should_dl_s:
                            dl_s = self.grab_ig_post(s_item.site_id, s_item.shortcode)
                            s_item = dl_s.post
                        s_item.is_new = True
                        if should_notify:
                            channels = self.notifier.notify_new_ig_post(s_item, web_base_url=web_base_url)
                            pseudo_story = BlogPost(
                                site_id=s_item.site_id,
                                post_id=f"ig:{s_item.shortcode}",
                                url=s_item.url,
                                title=f"[IG 快拍] @{s_item.handle} 24h快拍",
                                published_at=s_item.published_at,
                                member_id=s_item.member_id,
                                member_name_ja=s_item.member_name_ja,
                                member_name_zh=s_item.member_name_zh,
                                image_urls=s_item.image_urls,
                                saved_dir=s_item.saved_dir,
                                downloaded_count=s_item.downloaded_count,
                            )
                            self.storage.record_notification(pseudo_story, channels)
                        new_posts_out.append(s_item.to_dict())
                    except Exception as exc_sd:
                        errors.append(f"{s_item.site_id}:{s_item.shortcode}: {exc_sd}")
                        logger.warning("Failed handling new IG story %s:%s: %s", s_item.site_id, s_item.shortcode, exc_sd)

        return {
            "ok": True,
            "checked_members": len(targets),
            "total_pool": len(all_targets),
            "new_posts": new_posts_out,
            "errors": errors,
        }

    def check_tiktok_updates(
        self,
        force: bool = False,
        web_base_url: str = "",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """
        Stealth-paced background monitor pass for the 4 official TikTok accounts:
        - Checks accounts sequentially (1 page each by default) with 3.0~6.0s random spacing.
        - Seeds per account on first check so initial seed never floods notifications.
        - Optional HD auto-download per tiktok.auto_download_mode ('none' | 'starred_only' | 'all').
        """
        tk_cfg = self.config.get("tiktok", default={}) or {}
        mon_cfg = self.config.get("monitor", default={}) or {}
        pages = max(1, min(int(tk_cfg.get("monitor_pages", 1)), 3))
        tk_dl_mode = str(tk_cfg.get("auto_download_mode") or "none")
        notify_mode = str(mon_cfg.get("notify_mode") or "all")
        notify_on_seed = bool(mon_cfg.get("notify_on_initial_seed", False))
        stealth = bool(mon_cfg.get("stealth_jitter", True))
        starred_set = set(self.config.get("starred_members", default=[]))
        auto_dl_members = set(tk_cfg.get("auto_download_members") or [])

        members = self.ensure_members_loaded()
        target_sites = list(TIKTOK_ACCOUNTS.keys())
        if not force and stealth:
            random.shuffle(target_sites)

        new_videos_out: list[dict[str, Any]] = []
        errors: list[str] = []
        checked = 0

        for idx_s, sid in enumerate(target_sites):
            if stop_event is not None and stop_event.is_set():
                break
            if idx_s > 0 and not force and stealth:
                gap = random.uniform(3.0, 6.0)
                if stop_event is not None:
                    if stop_event.wait(timeout=gap):
                        break
                else:
                    time.sleep(gap)

            seed_key = f"tt_seeded:{sid}"
            already_seeded = self.storage.get_state(seed_key) == "1"
            try:
                vids = self.tiktok.fetch_profile_videos(sid, pages=pages, bypass_cache=force)
                checked += 1
            except Exception as exc:
                errors.append(f"{sid}: {exc}")
                logger.warning("check_tiktok_updates(%s) failed: %s", sid, exc)
                continue

            newly_discovered: list[TikTokVideo] = []
            for v in vids:
                matched = match_members_in_caption(sid, v.title, v.hashtags, members)
                v.matched_member_keys = [m.member_key for m in matched]
                v.matched_member_names = [m.name_zh or m.name_ja for m in matched]
                if self.storage.upsert_tiktok_video(v):
                    newly_discovered.append(v)

            # Politely download covers only for newly discovered videos (never re-fetch existing covers)
            for v in newly_discovered:
                if v.cover_url:
                    lp = self.tiktok.download_cover(v.site_id, v.video_id, v.cover_url)
                    if lp:
                        v.cover_local_path = lp
                        self.storage.upsert_tiktok_video(v)

            if not already_seeded:
                self.storage.set_state(seed_key, "1")
                if not notify_on_seed:
                    continue

            for v in reversed(newly_discovered):
                has_starred = any(k in starred_set for k in v.matched_member_keys)
                has_auto_member = any(k in auto_dl_members for k in v.matched_member_keys)
                should_dl = tk_dl_mode == "all" or (tk_dl_mode == "starred_only" and has_starred) or has_auto_member
                should_notify = notify_mode == "all" or (notify_mode == "starred_only" and has_starred)
                stored = self.storage.get_tiktok_video(v.site_id, v.video_id) or v.to_dict()
                if should_dl:
                    try:
                        dl_res = self.download_tiktok_video(v.site_id, v.video_id)
                        stored = dl_res.get("video") or stored
                    except Exception as exc:
                        errors.append(f"tt_dl {v.site_id}:{v.video_id}: {exc}")
                if should_notify:
                    channels = self.notifier.notify_new_tiktok_video(stored, web_base_url=web_base_url)
                    who = " / ".join(stored.get("matched_member_names") or []) or sid
                    pseudo = BlogPost(
                        site_id=v.site_id,
                        post_id=f"tt:{v.video_id}",
                        url=v.video_url,
                        title=f"[TikTok] {(v.title or '').strip()[:44] or v.video_id}",
                        published_at=v.published_at,
                        member_id="",
                        member_name_ja=who,
                        member_name_zh=who,
                        image_urls=[v.cover_url] if v.cover_url else [],
                        saved_dir=str(stored.get("saved_dir") or ""),
                        downloaded_count=1 if stored.get("downloaded") else 0,
                    )
                    self.storage.record_notification(pseudo, channels)
                new_videos_out.append(stored)

        return {
            "ok": True,
            "checked_accounts": checked,
            "new_videos": new_videos_out,
            "errors": errors,
        }

    def check_youtube_updates(
        self,
        force: bool = False,
        web_base_url: str = "",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """
        Stealth-paced background monitor pass for the 7 official YouTube channels (browse-only RSS/Atom):
        - Checks channels sequentially with 2.0~4.5s randomized spacing so requests never burst.
        - Seeds per channel on first check so initial seed never floods notifications.
        """
        mon_cfg = self.config.get("monitor", default={}) or {}
        notify_mode = str(mon_cfg.get("notify_mode") or "all")
        notify_on_seed = bool(mon_cfg.get("notify_on_initial_seed", False))
        stealth = bool(mon_cfg.get("stealth_jitter", True))
        starred_set = set(self.config.get("starred_members", default=[]))

        members = self.ensure_members_loaded()
        targets = list(YOUTUBE_CHANNELS)
        if not force and stealth:
            random.shuffle(targets)

        new_videos_out: list[dict[str, Any]] = []
        errors: list[str] = []
        checked = 0

        for idx_c, ch in enumerate(targets):
            if stop_event is not None and stop_event.is_set():
                break
            if idx_c > 0 and not force and stealth:
                gap = random.uniform(2.0, 4.5)
                if stop_event is not None:
                    if stop_event.wait(timeout=gap):
                        break
                else:
                    time.sleep(gap)

            seed_key = f"yt_seeded:{ch['channel_key']}"
            already_seeded = self.storage.get_state(seed_key) == "1"
            try:
                vids = self.youtube.fetch_channel_videos(ch, bypass_cache=force)
                checked += 1
            except Exception as exc:
                errors.append(f"{ch['channel_name']}: {exc}")
                logger.warning("check_youtube_updates(%s) failed: %s", ch["channel_key"], exc)
                continue

            newly_discovered: list[YouTubeVideo] = []
            for v in vids:
                search_text = f"{v.title}\n{v.description}"
                matched = match_members_in_caption(v.site_id, search_text, extract_hashtags(search_text), members)
                v.matched_member_keys = [m.member_key for m in matched]
                v.matched_member_names = [m.name_zh or m.name_ja for m in matched]
                if self.storage.upsert_youtube_video(v):
                    newly_discovered.append(v)

            if not already_seeded:
                self.storage.set_state(seed_key, "1")
                if not notify_on_seed:
                    continue

            for v in reversed(newly_discovered):
                has_starred = any(k in starred_set for k in v.matched_member_keys)
                should_notify = notify_mode == "all" or (notify_mode == "starred_only" and has_starred)
                vd = v.to_dict()
                if should_notify:
                    channels = self.notifier.notify_new_youtube_video(vd, web_base_url=web_base_url)
                    who = " / ".join(v.matched_member_names) or v.channel_name
                    pseudo = BlogPost(
                        site_id=v.site_id,
                        post_id=f"yt:{v.video_id}",
                        url=v.video_url,
                        title=f"[YouTube] {(v.title or '').strip()[:44] or v.video_id}",
                        published_at=v.published_at,
                        member_id="",
                        member_name_ja=v.channel_name,
                        member_name_zh=who,
                        image_urls=[v.thumbnail_url] if v.thumbnail_url else [],
                    )
                    self.storage.record_notification(pseudo, channels)
                new_videos_out.append(vd)

        return {
            "ok": True,
            "checked_channels": checked,
            "new_videos": new_videos_out,
            "errors": errors,
        }

    # ---- X (Twitter / Third-Party) Collection & Tab-Enter Active Refresh ----
    def get_x_sources(self, site_id: str | None = None) -> dict[str, Any]:
        """Return merged built-in presets + user custom X @accounts & #tags per group."""
        x_cfg = self.config.get("x", default={}) or {}
        custom_accts = x_cfg.get("custom_accounts") or {}
        custom_tags = x_cfg.get("custom_tags") or {}
        disabled = {str(x).lower() for x in (x_cfg.get("disabled_presets") or [])}

        target_sites = [site_id] if (site_id and site_id in self.providers) else list(self.providers.keys())
        by_site: dict[str, dict[str, list[dict[str, Any]]]] = {}
        flat_accounts: list[dict[str, Any]] = []
        flat_tags: list[dict[str, Any]] = []

        for sid in target_sites:
            preset = DEFAULT_X_SOURCES.get(sid, {"accounts": [], "tags": []})
            accts: list[dict[str, Any]] = []
            seen_a: set[str] = set()
            for it in preset.get("accounts", []):
                h = clean_x_handle(it.get("handle", ""))
                if not h or h.lower() in seen_a:
                    continue
                if f"{sid}:@{h}".lower() in disabled:
                    continue
                seen_a.add(h.lower())
                entry = {
                    "site_id": sid,
                    "source_type": "account",
                    "handle": h,
                    "source_key": f"@{h}",
                    "label": it.get("label") or f"@{h}",
                    "category": it.get("category") or "official",
                    "is_preset": True,
                    "x_url": f"https://x.com/{h}",
                }
                accts.append(entry)
                flat_accounts.append(entry)

            for it in custom_accts.get(sid) or []:
                h = clean_x_handle(it.get("handle", "") if isinstance(it, dict) else str(it))
                if not h or h.lower() in seen_a:
                    continue
                seen_a.add(h.lower())
                lbl = (it.get("label") if isinstance(it, dict) else "") or f"@{h}"
                entry = {
                    "site_id": sid,
                    "source_type": "account",
                    "handle": h,
                    "source_key": f"@{h}",
                    "label": lbl,
                    "category": "custom",
                    "is_preset": False,
                    "x_url": f"https://x.com/{h}",
                }
                accts.append(entry)
                flat_accounts.append(entry)

            tags: list[dict[str, Any]] = []
            seen_t: set[str] = set()
            for it in preset.get("tags", []):
                t = clean_x_tag(it.get("tag", ""))
                if not t or t.lower() in seen_t:
                    continue
                if f"{sid}:#{t}".lower() in disabled:
                    continue
                seen_t.add(t.lower())
                entry = {
                    "site_id": sid,
                    "source_type": "tag",
                    "tag": t,
                    "source_key": f"#{t}",
                    "label": it.get("label") or f"#{t}",
                    "is_preset": True,
                    "x_url": f"https://x.com/search?q=%23{t}",
                }
                tags.append(entry)
                flat_tags.append(entry)

            for raw_t in custom_tags.get(sid) or []:
                t = clean_x_tag(str(raw_t))
                if not t or t.lower() in seen_t:
                    continue
                seen_t.add(t.lower())
                entry = {
                    "site_id": sid,
                    "source_type": "tag",
                    "tag": t,
                    "source_key": f"#{t}",
                    "label": f"#{t}",
                    "is_preset": False,
                    "x_url": f"https://x.com/search?q=%23{t}",
                }
                tags.append(entry)
                flat_tags.append(entry)

            by_site[sid] = {"accounts": accts, "tags": tags}

        return {"by_site": by_site, "accounts": flat_accounts, "tags": flat_tags}

    def add_x_source(self, site_id: str, source_type: str, value: str, label: str = "") -> dict[str, Any]:
        sid = site_id if site_id in self.providers else "sakurazaka46"
        added = self.config.add_x_source(sid, source_type, value, label=label)
        return {"ok": True, "added": added, "sources": self.get_x_sources()}

    def remove_x_source(
        self,
        site_id: str,
        source_type: str,
        value: str,
        is_preset: bool = False,
    ) -> dict[str, Any]:
        res = self.config.remove_x_source(site_id, source_type, value, is_preset=is_preset)
        return {"ok": True, "removed": res, "sources": self.get_x_sources()}

    def _dict_to_x_post(self, row: dict[str, Any]) -> XPost:
        imgs: list[XImageItem] = []
        for ir in row.get("images") or []:
            if isinstance(ir, dict):
                imgs.append(
                    XImageItem(
                        site_id=row["site_id"],
                        tweet_id=row["tweet_id"],
                        idx=int(ir.get("idx") or 0),
                        url=ir.get("url", ""),
                        local_path=ir.get("local_path", ""),
                        filename=ir.get("filename", ""),
                        size_bytes=int(ir.get("size_bytes") or 0),
                        downloaded=bool(ir.get("downloaded")),
                        error=ir.get("error", ""),
                    )
                )
        return XPost(
            site_id=row["site_id"],
            tweet_id=row["tweet_id"],
            handle=row.get("handle", ""),
            url=row["url"],
            author_name=row.get("author_name", ""),
            author_avatar=row.get("author_avatar", ""),
            source_type=row.get("source_type", "tag"),
            source_key=row.get("source_key", ""),
            source_label=row.get("source_label", ""),
            source_thread_title=row.get("source_thread_title", ""),
            source_thread_url=row.get("source_thread_url", ""),
            text=row.get("text", ""),
            text_zh=row.get("text_zh", ""),
            translated_blocks=list(row.get("translated_blocks") or []),
            translated_engine=row.get("translated_engine", ""),
            translated_at=row.get("translated_at", ""),
            published_at=row.get("published_at", ""),
            hashtags=list(row.get("hashtags") or []),
            matched_member_keys=list(row.get("matched_member_keys") or []),
            matched_member_names=list(row.get("matched_member_names") or []),
            image_urls=list(row.get("image_urls") or []),
            has_video=bool(row.get("has_video", False)),
            video_url=row.get("video_url", ""),
            likes_count=int(row.get("likes_count") or 0),
            retweets_count=int(row.get("retweets_count") or 0),
            images=imgs,
            saved_dir=row.get("saved_dir", ""),
            downloaded_count=int(row.get("downloaded_count") or 0),
        )

    def _enrich_and_store_x_posts(self, sid: str, posts: list[XPost], members: list[MemberInfo]) -> tuple[int, int]:
        fetched = 0
        new_count = 0
        for p in posts:
            matched = match_members_in_caption(sid, p.text, p.hashtags, members)
            p.matched_member_keys = [m.member_key for m in matched]
            p.matched_member_names = [m.name_zh or m.name_ja for m in matched]
            if self.storage.upsert_x_post(p):
                new_count += 1
            fetched += 1
        return fetched, new_count

    def sync_x(
        self,
        site_id: str | None = None,
        *,
        tag_filter: str | None = None,
        account_filter: str | None = None,
        page: int = 1,
        max_threads: int = 3,
        force_refresh: bool = False,
        polite_limit: bool = False,
    ) -> dict[str, Any]:
        """
        Sync X / third-party community tweets (official/show @accounts & #tags) via Posfie.
        Triggered ONLY on page entry or explicit user action (never background-monitored).
        """
        members = self.ensure_members_loaded()
        sources = self.get_x_sources(site_id=site_id)
        by_site = sources["by_site"]
        target_sites = list(by_site.keys())

        fetched = 0
        new_count = 0
        errors: list[str] = []

        for idx_s, sid in enumerate(target_sites):
            if idx_s > 0 and polite_limit and not force_refresh:
                time.sleep(random.uniform(0.35, 0.75))

            spec = by_site[sid]
            acct_map = {a["handle"].lower(): a for a in spec["accounts"]}
            tags = spec["tags"]

            if account_filter:
                clean_a = clean_x_handle(account_filter)
                if clean_a:
                    try:
                        posts = self.x_client.fetch_posfie_search_tweets(
                            sid,
                            clean_a,
                            max_threads=max(2, max_threads),
                            account_map=acct_map,
                            bypass_cache=force_refresh,
                        )
                        f_c, n_c = self._enrich_and_store_x_posts(sid, posts, members)
                        fetched += f_c
                        new_count += n_c
                    except Exception as exc:
                        errors.append(f"{sid}:@{clean_a}: {exc}")
                        logger.warning("sync_x account search (%s @%s) failed: %s", sid, clean_a, exc)
                continue

            if tag_filter:
                tags_to_fetch = [clean_x_tag(tag_filter)]
            elif polite_limit and not site_id:
                # In "All groups" mode, softly fetch each group's primary tag first (4 groups -> super gentle!)
                tags_to_fetch = [t["tag"] for t in tags[:1]]
            else:
                tags_to_fetch = [t["tag"] for t in tags[:3]]

            # Also include any custom user tags/accounts explicitly added for this group when site_id is focused
            custom_accts = [a for a in spec["accounts"] if not a.get("is_preset")]
            if site_id and custom_accts and not tag_filter:
                for ca in custom_accts[:2]:
                    try:
                        posts = self.x_client.fetch_posfie_search_tweets(
                            sid,
                            ca["handle"],
                            max_threads=2,
                            account_map=acct_map,
                            bypass_cache=force_refresh,
                        )
                        f_c, n_c = self._enrich_and_store_x_posts(sid, posts, members)
                        fetched += f_c
                        new_count += n_c
                    except Exception as exc:
                        errors.append(f"{sid}:@{ca['handle']}: {exc}")

            for t in tags_to_fetch:
                if not t:
                    continue
                try:
                    posts = self.x_client.fetch_posfie_tag_tweets(
                        sid,
                        t,
                        page=page,
                        max_threads=2 if (polite_limit and not site_id) else max_threads,
                        account_map=acct_map,
                        bypass_cache=force_refresh,
                    )
                    f_c, n_c = self._enrich_and_store_x_posts(sid, posts, members)
                    fetched += f_c
                    new_count += n_c
                except Exception as exc:
                    errors.append(f"{sid}:#{t}: {exc}")
                    logger.warning("sync_x tag (%s #%s) failed: %s", sid, t, exc)

            # Track highest synced page for Load More backfill
            cur_pg_raw = self.storage.get_state(f"x_synced_page:{sid}", "0")
            cur_pg = int(cur_pg_raw) if cur_pg_raw.isdigit() else 0
            if page > cur_pg:
                self.storage.set_state(f"x_synced_page:{sid}", str(page))

        return {
            "ok": len(errors) < len(target_sites) if target_sites else True,
            "fetched": fetched,
            "new_count": new_count,
            "errors": errors,
            "stats": self.storage.stats(),
        }

    def list_x_posts(
        self,
        *,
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
        q = (query or "").strip()
        if q and not member_key and not source_key:
            mem, _ = self.resolve_member_strict(q, site_id=site_id)
            if mem:
                member_key = mem.member_key
                q = ""
        return self.storage.list_x_posts(
            site_id=site_id,
            source_type=source_type,
            source_key=source_key,
            member_key=member_key,
            has_media=has_media,
            downloaded_only=downloaded_only,
            query=q,
            limit=limit,
            offset=offset,
        )

    def load_more_x_posts(
        self,
        *,
        site_id: str | None = None,
        source_type: str | None = None,
        source_key: str | None = None,
        member_key: str | None = None,
        has_media: bool = False,
        downloaded_only: bool = False,
        query: str = "",
        offset: int = 0,
        count: int = 10,
    ) -> dict[str, Any]:
        """Load next `count` (10) chronologically older X posts, backfilling cached Posfie pages if needed."""
        count = max(1, min(int(count), 30))
        offset = max(0, int(offset))
        target_total = offset + count

        existing = self.list_x_posts(
            site_id=site_id,
            source_type=source_type,
            source_key=source_key,
            member_key=member_key,
            has_media=has_media,
            downloaded_only=downloaded_only,
            query=query,
            limit=target_total + 1,
            offset=0,
        )

        fetched_from_web = 0
        new_count = 0
        errors: list[str] = []
        can_backfill = not downloaded_only and not query
        target_sites = [site_id] if (site_id and site_id in self.providers) else list(self.providers.keys())
        max_page = max(1, int(self.config.get("x", "max_backfill_pages", default=12) or 12))

        if can_backfill and len(existing) < target_total:
            # Find shallowest site(s) and advance by 1 Posfie page (with secondary tags included!)
            candidates = []
            for sid in target_sites:
                raw_pg = self.storage.get_state(f"x_synced_page:{sid}", "1")
                cur_pg = int(raw_pg) if raw_pg.isdigit() else 1
                if cur_pg < max_page:
                    candidates.append((cur_pg, sid))
            candidates.sort()
            for cur_pg, pick_sid in candidates[: (1 if site_id else 2)]:
                next_pg = cur_pg + 1
                tag_arg = source_key.lstrip("#") if (source_key and source_key.startswith("#")) else None
                acct_arg = source_key.lstrip("@") if (source_key and source_key.startswith("@")) else None
                res = self.sync_x(
                    site_id=pick_sid,
                    tag_filter=tag_arg,
                    account_filter=acct_arg,
                    page=next_pg,
                    max_threads=3,
                    force_refresh=False,
                    polite_limit=False,
                )
                fetched_from_web += int(res.get("fetched") or 0)
                new_count += int(res.get("new_count") or 0)
                errors.extend(res.get("errors") or [])

            if fetched_from_web > 0:
                existing = self.list_x_posts(
                    site_id=site_id,
                    source_type=source_type,
                    source_key=source_key,
                    member_key=member_key,
                    has_media=has_media,
                    downloaded_only=downloaded_only,
                    query=query,
                    limit=target_total + 1,
                    offset=0,
                )

        all_posts = existing[:target_total]
        slice_posts = all_posts[offset : offset + count]
        has_remote_more = can_backfill and any(
            int(self.storage.get_state(f"x_synced_page:{sid}", "1") or "1") < max_page
            for sid in target_sites
        )
        has_more = (len(existing) > target_total) or (has_remote_more and not errors)

        return {
            "ok": True,
            "posts": slice_posts,
            "all_posts": all_posts if new_count > 0 else None,
            "has_more": has_more,
            "fetched_from_web": fetched_from_web,
            "new_count": new_count,
            "errors": errors,
            "stats": self.storage.stats(),
        }

    def grab_x_post(
        self,
        site_id: str,
        tweet_id: str,
        force_refresh: bool = False,
    ) -> XDownloadResult:
        """Hydrate missing media via FXTwitter if needed and download original tweet photos locally."""
        tid = str(tweet_id).strip()
        with self._get_post_lock(f"x:{site_id}", tid):
            row = self.storage.get_x_post(site_id, tid)
            if not row:
                raise ValueError(f"未找到 X 动态 {site_id}:{tid}")
            post = self._dict_to_x_post(row)

            # Hydrate full-resolution media/video metadata from api.fxtwitter.com when needed
            if force_refresh or not post.image_urls or (post.has_video and not post.video_url):
                try:
                    hydrated = self.x_client.fetch_tweet_by_url_or_id(
                        post.handle or "i",
                        tid,
                        site_id=site_id,
                        source_type=post.source_type,
                        source_key=post.source_key,
                        source_label=post.source_label,
                        bypass_cache=force_refresh,
                    )
                    if hydrated.image_urls:
                        post.image_urls = hydrated.image_urls
                    if hydrated.video_url:
                        post.video_url = hydrated.video_url
                        post.has_video = True
                    if hydrated.text and len(hydrated.text) >= len(post.text):
                        post.text = hydrated.text
                    if hydrated.published_at:
                        post.published_at = hydrated.published_at
                    if hydrated.author_avatar:
                        post.author_avatar = hydrated.author_avatar
                    if hydrated.likes_count:
                        post.likes_count = hydrated.likes_count
                    if hydrated.retweets_count:
                        post.retweets_count = hydrated.retweets_count
                    self.storage.upsert_x_post(post)
                except Exception as exc:
                    logger.debug("FXTwitter hydrate skipped for @%s/%s: %s", post.handle, tid, exc)

            result = self.x_client.download_post(post)
            self.storage.save_x_downloaded_images(post, result.post.images, result.saved_dir)

        if (
            self.config.get("translation", "enabled", default=True)
            and self.config.get("translation", "auto_translate_new", default=False)
            and (post.text or "").strip()
        ):
            try:
                self.translate_x_post(site_id, tid, force=False)
            except Exception as exc:
                logger.warning("Auto-translate failed for X %s:%s: %s", site_id, tid, exc)

        self.event_bus.publish("x_post_grabbed", result.to_dict())
        return result

    def grab_x_url(self, url: str, site_id: str | None = None, download: bool = True) -> dict[str, Any]:
        """Parse any x.com / twitter.com status URL, fetch via FXTwitter, match members, and download photos."""
        parsed = parse_x_status_url(url)
        if not parsed:
            return {"ok": False, "message": "请输入有效的 X / Twitter 推文链接（例如 https://x.com/.../status/...）"}
        handle, tweet_id = parsed
        # Quick pre-fetch to inspect text & hashtags before deciding group
        post = self.x_client.fetch_tweet_by_url_or_id(
            handle,
            tweet_id,
            site_id=site_id or "sakurazaka46",
            source_type="url",
            source_key=f"@{handle}",
            source_label=f"@{handle}",
        )
        eff_site = site_id if (site_id and site_id in self.providers) else infer_site_id_for_tweet(
            handle=post.handle or handle,
            text=post.text,
            hashtags=post.hashtags,
            fallback="sakurazaka46",
        )
        post.site_id = eff_site
        members = self.ensure_members_loaded()
        matched = match_members_in_caption(eff_site, post.text, post.hashtags, members)
        post.matched_member_keys = [m.member_key for m in matched]
        post.matched_member_names = [m.name_zh or m.name_ja for m in matched]
        self.storage.upsert_x_post(post)

        dl_res: XDownloadResult | None = None
        if download and post.image_urls:
            dl_res = self.grab_x_post(eff_site, tweet_id)

        stored = self.storage.get_x_post(eff_site, tweet_id) or post.to_dict()
        return {
            "ok": True,
            "post": stored,
            "saved_dir": dl_res.saved_dir if dl_res else stored.get("saved_dir", ""),
            "total_images": dl_res.total_images if dl_res else len(stored.get("image_urls") or []),
            "downloaded_now": dl_res.downloaded_now if dl_res else 0,
            "stats": self.storage.stats(),
        }

    def copy_x_post_images_to_clipboard(self, site_id: str, tweet_id: str) -> dict[str, Any]:
        """Ensure all photos of an X post are downloaded locally and copy them to Windows clipboard (CF_HDROP) for QQ."""
        tid = str(tweet_id).strip()
        post = self.storage.get_x_post(site_id, tid)
        if not post:
            raise ValueError(f"未找到 X 动态 {site_id}:{tid}")
        expected = int(post.get("image_count") or 0)
        files: list[Path] = []
        for img in sorted(post.get("images", []), key=lambda x: int(x.get("idx") or 0)):
            lp = img.get("local_path", "")
            if lp and Path(lp).exists() and Path(lp).is_file():
                files.append(Path(lp))
        if not files or (expected > 0 and len(files) < expected):
            res = self.grab_x_post(site_id, tid)
            files = [
                Path(i.local_path)
                for i in sorted(res.post.images, key=lambda x: int(x.idx))
                if i.local_path and Path(i.local_path).exists() and Path(i.local_path).is_file()
            ]
            post = self.storage.get_x_post(site_id, tid) or res.post.to_dict()

        if not files:
            return {"ok": False, "message": "这条 X 动态没有可复制的图片", "count": 0, "files": []}

        ok, msg, copied = copy_files_to_clipboard(files)
        return {
            "ok": ok,
            "message": msg,
            "count": len(copied),
            "files": copied,
            "saved_dir": (post or {}).get("saved_dir") or "",
            "post": post,
        }

    def _write_x_translated_text_file(self, post: dict[str, Any]) -> None:
        if not self.config.get("save_post_text", default=True):
            return
        saved_dir = post.get("saved_dir") or ""
        if not saved_dir:
            return
        dest = Path(saved_dir)
        if not dest.exists() or not dest.is_dir():
            return
        header = (
            f"作者: {post.get('author_name') or post.get('handle')} (@{post.get('handle')})\n"
            f"来源: {post.get('source_label') or post.get('source_key')}\n"
            f"时间: {post.get('published_at')}\n"
            f"链接: {post.get('url')}\n"
            f"翻译引擎: {post.get('translated_engine') or 'google'}\n"
            f"{'=' * 44}\n\n"
        )
        txt_zh = post.get("text_zh") or ""
        txt_orig = post.get("text") or ""
        bilingual_lines: list[str] = []
        for blk in post.get("translated_blocks") or []:
            if blk.get("type") != "text":
                continue
            if blk.get("gap") and bilingual_lines:
                bilingual_lines.append("")
            zh_line = blk.get("text_zh") or ""
            ja_line = blk.get("text") or ""
            if zh_line:
                bilingual_lines.append(zh_line)
            if ja_line and ja_line != zh_line:
                bilingual_lines.append(f"  {ja_line}")
        content = (
            header
            + (txt_zh or txt_orig)
            + "\n\n"
            + ("=" * 44)
            + "\n【双语对照】\n\n"
            + "\n".join(bilingual_lines)
            + "\n"
        )
        try:
            (dest / "post_zh.txt").write_text(content, encoding="utf-8")
        except Exception as exc:
            logger.debug("Failed writing X post_zh.txt for %s:%s: %s", post.get("site_id"), post.get("tweet_id"), exc)

    def translate_x_post(
        self,
        site_id: str,
        tweet_id: str,
        force: bool = False,
    ) -> dict[str, Any]:
        """Translate an X tweet into Simplified Chinese (cached permanently in SQLite)."""
        if not self.config.get("translation", "enabled", default=True):
            raise ValueError("翻译功能已在设置中关闭")
        tid = str(tweet_id).strip()
        with self._get_post_lock(f"xtr:{site_id}", tid):
            post = self.storage.get_x_post(site_id, tid)
            if not post:
                raise ValueError(f"未找到 X 动态 {site_id}:{tid}")
            if not force and post.get("translated"):
                self._write_x_translated_text_file(post)
                return {"ok": True, "cached": True, "post": post}
            body = (post.get("text") or "").strip()
            if not body:
                return {"ok": True, "cached": True, "post": post}
            members = self.list_members()
            tr = self.translator.translate_post(
                title="",
                body_text=body,
                content_blocks=None,
                members=members,
            )
            self.storage.save_x_translation(
                site_id,
                tid,
                text_zh=tr["body_zh"],
                translated_blocks=tr["translated_blocks"],
                engine=tr["engine"],
            )
            updated = self.storage.get_x_post(site_id, tid) or post
            self._write_x_translated_text_file(updated)
            return {"ok": True, "cached": False, "post": updated}

    def get_x_post_zip(self, site_id: str, tweet_id: str) -> tuple[bytes, str] | None:
        tid = str(tweet_id).strip()
        post = self.storage.get_x_post(site_id, tid)
        files: list[Path] = []
        if post:
            for img in post.get("images", []):
                lp = img.get("local_path", "")
                if lp and Path(lp).exists():
                    files.append(Path(lp))
        if not files:
            res = self.grab_x_post(site_id, tid)
            files = [Path(i.local_path) for i in res.post.images if i.local_path and Path(i.local_path).exists()]
            post = self.storage.get_x_post(site_id, tid) or post
        if not files or not post:
            return None
        data = self.downloader.build_zip_bytes(files)
        label = post.get("handle") or post.get("author_name") or site_id
        date_str = (post.get("published_at") or "")[:10]
        filename = f"X_{label}_{date_str}_{tid}.zip".strip("_")
        return data, filename

    def trigger_tab_refresh(
        self,
        tab: str,
        *,
        site_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """
        Unified background active-refresh governor for entering content tabs (`feed`, `instagram`, `tiktok`, `youtube`, `x`).
        Enforces per-tab in-flight deduplication, per-tab cooldown windows, and cross-tab global throttling
        so rapid tab switching never triggers duplicate bursts or trips upstream/gateway limits.
        """
        tab_name = (tab or "").strip().lower()
        valid_tabs = ("feed", "instagram", "tiktok", "youtube", "x")
        if tab_name not in valid_tabs:
            return {"ok": False, "tab": tab_name, "status": "unsupported", "skipped": True, "new_count": 0}

        tr_cfg = self.config.get("tab_refresh", default={}) or {}
        if not force and not bool(tr_cfg.get("enabled", True)):
            return {"ok": True, "tab": tab_name, "status": "disabled", "skipped": True, "new_count": 0}

        default_cooldowns = {
            "feed": 90,
            "instagram": 300,
            "tiktok": 300,
            "youtube": 600,
            "x": 180,
        }
        cfg_cooldowns = tr_cfg.get("cooldown_seconds") or {}
        cooldown_s = max(0.0, float(cfg_cooldowns.get(tab_name, default_cooldowns[tab_name])))
        min_gap_s = max(0.0, float(tr_cfg.get("min_global_gap_seconds", 3)))
        cooldown_key = f"x:{site_id or 'all'}" if tab_name == "x" else tab_name

        now = time.time()
        with self._tab_refresh_lock:
            if tab_name in self._tab_refresh_inflight:
                return {"ok": True, "tab": tab_name, "status": "in_flight", "skipped": True, "new_count": 0}
            if not force:
                last_tab_ts = self._tab_refresh_last_ts.get(cooldown_key, 0.0)
                if tab_name == "x" and site_id:
                    # Selecting a specific group shortly after syncing "all" X groups also respects cooldown
                    last_tab_ts = max(last_tab_ts, self._tab_refresh_last_ts.get("x:all", 0.0))
                if cooldown_s > 0 and last_tab_ts > 0 and (now - last_tab_ts) < cooldown_s:
                    rem = int(max(1, cooldown_s - (now - last_tab_ts)))
                    return {
                        "ok": True,
                        "tab": tab_name,
                        "status": "cooldown",
                        "skipped": True,
                        "cooldown_remaining": rem,
                        "new_count": 0,
                    }
                if min_gap_s > 0 and self._tab_refresh_global_ts > 0 and (now - self._tab_refresh_global_ts) < min_gap_s:
                    return {
                        "ok": True,
                        "tab": tab_name,
                        "status": "throttled",
                        "skipped": True,
                        "new_count": 0,
                    }

            self._tab_refresh_inflight.add(tab_name)
            self._tab_refresh_global_ts = now

        res: dict[str, Any] = {}
        try:
            if tab_name == "feed":
                res = self.refresh_latest(site_id=site_id, page=0, force_refresh=force)
            elif tab_name == "instagram":
                res = self.refresh_instagram_posts(
                    site_id=site_id,
                    limit_members=6 if force else 4,
                    force_refresh=force,
                )
                ig_cfg = self.config.get("instagram", default={}) or {}
                if bool(ig_cfg.get("stories_enabled", False)):
                    st_res = self.refresh_instagram_stories(
                        site_id=site_id,
                        limit_members=4 if force else 3,
                        auto_download=bool(ig_cfg.get("auto_download_stories", False)),
                        force_refresh=force,
                    )
                    res["fetched"] = int(res.get("fetched") or 0) + int(st_res.get("fetched") or 0)
                    res["new_count"] = int(res.get("new_count") or 0) + int(st_res.get("new_count") or 0)
                    res["stories_fetched"] = int(st_res.get("fetched") or 0)
                    res["stories_new"] = int(st_res.get("new_count") or 0)
                    res["errors"] = list(res.get("errors") or []) + list(st_res.get("errors") or [])
            elif tab_name == "tiktok":
                res = self.sync_tiktok(
                    site_id=site_id,
                    pages=2 if force else 1,
                    download_covers=True,
                    force_refresh=force,
                )
            elif tab_name == "youtube":
                res = self.sync_youtube(
                    site_id=site_id,
                    force_refresh=force,
                )
            elif tab_name == "x":
                res = self.sync_x(
                    site_id=site_id,
                    max_threads=3 if force else 2,
                    force_refresh=force,
                    polite_limit=not bool(site_id),
                )
        finally:
            done_ts = time.time()
            with self._tab_refresh_lock:
                self._tab_refresh_inflight.discard(tab_name)
                self._tab_refresh_last_ts[cooldown_key] = done_ts

        return {
            "ok": bool(res.get("ok", True)),
            "tab": tab_name,
            "status": "refreshed",
            "skipped": False,
            "fetched": int(res.get("fetched") or 0),
            "new_count": int(res.get("new_count") or 0),
            "errors": list(res.get("errors") or []),
            "stats": self.storage.stats(),
        }

    # ---- Hinatazaka Message (大野 愛実) ----
    def hinata_msg_status(self) -> dict[str, Any]:
        return self.hinata_msg.auth_status()

    def hinata_msg_login(self, timeout_seconds: int = 300) -> dict[str, Any]:
        return self.hinata_msg.login_interactive(timeout_seconds=timeout_seconds)

    def sync_hinata_messages(
        self,
        group_id: int = 84,
        count: int = 200,
        incremental: bool = True,
        backfill: bool = False,
    ) -> dict[str, Any]:
        from .hinata_msg import HinataAuthExpiredError

        updated_from = ""
        updated_to = ""
        if backfill:
            updated_to = self.storage.get_oldest_hinata_message_time(group_id)
        elif incremental and self.storage.count_hinata_messages(group_id) >= 20:
            updated_from = self.storage.get_state(f"hinata_msg_cursor_{group_id}", "") or ""
        try:
            res = self.hinata_msg.fetch_timeline(
                group_id=group_id,
                count=count,
                updated_from=updated_from,
                updated_to=updated_to,
            )
        except HinataAuthExpiredError as exc:
            return {"ok": False, "auth_expired": True, "message": str(exc)}
        except Exception as exc:
            return {"ok": False, "auth_expired": False, "message": f"拉取失败：{exc}"}

        items = res.get("messages") or []
        queried_at = res.get("queried_at") or ""

        def _dl(item: Any) -> None:
            if item.file_url:
                lp = self.hinata_msg.download_media_file(
                    item.file_url, item.msg_id, is_thumb=False, msg_type=item.msg_type
                )
                if lp:
                    item.local_file_path = lp
                    item.file_downloaded = True
            if item.thumbnail_url:
                tp = self.hinata_msg.download_media_file(
                    item.thumbnail_url, item.msg_id, is_thumb=True, msg_type=item.msg_type
                )
                if tp:
                    item.local_thumb_path = tp
            if item.text:
                existing = self.storage.get_hinata_message(item.msg_id)
                self.hinata_msg.save_text_file(
                    item.msg_id,
                    item.published_at,
                    item.text,
                    text_zh=(existing or {}).get("text_zh", ""),
                )

        if items:
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(_dl, items))

        new_count = 0
        for item in items:
            if self.storage.upsert_hinata_message(item):
                new_count += 1

        if queried_at and not backfill:
            self.storage.set_state(f"hinata_msg_cursor_{group_id}", queried_at)
        self.hinata_msg.ensure_member_avatar(member_id=136)

        return {
            "ok": True,
            "fetched": len(items),
            "new_count": new_count,
            "queried_at": queried_at,
        }

    def list_hinata_messages(
        self,
        group_id: int = 84,
        msg_type: str = "",
        query: str = "",
        limit: int = 60,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.storage.list_hinata_messages(
            group_id=group_id,
            msg_type=msg_type,
            query=query,
            limit=limit,
            offset=offset,
        )

    def get_hinata_message(self, msg_id: int) -> dict[str, Any] | None:
        return self.storage.get_hinata_message(msg_id)

    def translate_hinata_message(self, msg_id: int, force: bool = False) -> dict[str, Any]:
        if not self.config.get("translation", "enabled", default=True):
            return {"ok": False, "error": "翻译功能已在设置中关闭"}
        msg = self.storage.get_hinata_message(msg_id)
        if not msg:
            return {"ok": False, "error": "未找到该消息"}
        if not force and (msg.get("text_zh") or "").strip():
            return {"ok": True, "cached": True, "message": msg}
        text = (msg.get("text") or "").strip()
        if not text:
            return {"ok": True, "cached": True, "message": msg}
        members = self.list_members()
        tr = self.translator.translate_post(
            title="",
            body_text=text,
            content_blocks=None,
            members=members,
        )
        self.storage.save_hinata_message_translation(msg_id, tr["body_zh"])
        updated = self.storage.get_hinata_message(msg_id) or msg
        self.hinata_msg.save_text_file(
            msg_id,
            updated.get("published_at", ""),
            updated.get("text", ""),
            text_zh=updated.get("text_zh", ""),
        )
        return {"ok": True, "cached": False, "message": updated}

    def get_hinata_avatar_path(self) -> Path | None:
        return self.hinata_msg.ensure_member_avatar(member_id=136, force=False)

    def get_analytics_dashboard(self) -> dict[str, Any]:
        stats = self.storage.get_detailed_stats()
        dl_root = self.config.download_dir

        def _dir_bytes(path: Path) -> tuple[int, int]:
            if not path.exists():
                return 0, 0
            total_b = 0
            cnt = 0
            for f in path.rglob("*"):
                if f.is_file():
                    try:
                        total_b += f.stat().st_size
                        cnt += 1
                    except OSError:
                        pass
            return total_b, cnt

        storage_breakdown: list[dict[str, Any]] = []
        for label, sub in (
            ("樱坂46 博客", dl_root / "樱坂46"),
            ("日向坂46 博客", dl_root / "日向坂46"),
            ("乃木坂46 博客", dl_root / "乃木坂46"),
            ("仆青 博客", dl_root / "仆青"),
            ("Instagram", dl_root / "Instagram"),
            ("TikTok", dl_root / "TikTok"),
            ("日向坂 MSG", dl_root / "HinataMsg"),
            ("X 第三方", dl_root / "X_第三方"),
        ):
            b, c = _dir_bytes(sub)
            storage_breakdown.append({"label": label, "bytes": b, "files": c})

        stats["storage"] = {
            "total_bytes": sum(x["bytes"] for x in storage_breakdown),
            "total_files": sum(x["files"] for x in storage_breakdown),
            "breakdown": storage_breakdown,
        }
        stats["risk_control"] = self.storage.get_risk_stats()
        return stats

    # ---- Instagram Persistent Session Auth ----
    def ig_auth_status(self) -> dict[str, Any]:
        return self.instagram.ig_auth_status()

    def ig_auth_login(self, timeout_seconds: int = 300) -> dict[str, Any]:
        return self.instagram.login_ig_interactive(timeout_seconds=timeout_seconds)

    def ig_auth_logout(self) -> dict[str, Any]:
        self.instagram.clear_ig_auth()
        return {"ok": True, "status": self.instagram.ig_auth_status()}

    def refresh_ig_following_feed(self, scroll_rounds: int = 3) -> dict[str, Any]:
        try:
            posts = self.instagram.fetch_following_feed_posts(scroll_rounds=scroll_rounds)
        except Exception as exc:
            return {"ok": False, "checked_members": 0, "fetched": 0, "new_count": 0, "errors": [str(exc)], "message": str(exc)}
        new_count = 0
        handles: set[str] = set()
        for p in posts:
            handles.add(p.handle)
            if self.storage.upsert_ig_post(p):
                new_count += 1
        return {
            "ok": True,
            "checked_members": len(handles),
            "fetched": len(posts),
            "new_count": new_count,
            "errors": [],
        }

    # ---- TikTok Per-Member Auto HD Download ----
    def list_tiktok_auto_dl_members(self) -> list[dict[str, Any]]:
        raw = self.config.get("tiktok", "auto_download_members", default=[])
        keys = [str(k).strip() for k in (raw or []) if str(k).strip()]
        members = self.ensure_members_loaded()
        by_key = {m.member_key: m for m in members}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for k in keys:
            if k in seen:
                continue
            seen.add(k)
            m = by_key.get(k)
            out.append(
                {
                    "member_key": k,
                    "site_id": m.site_id if m else (k.split(":", 1)[0] if ":" in k else ""),
                    "name_zh": (m.name_zh or m.name_ja) if m else k,
                    "name_ja": m.name_ja if m else k,
                }
            )
        return out

    def add_tiktok_auto_dl_member(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "message": "请输入成员中文名、简称或外号"}
        members = self.ensure_members_loaded()
        matches = self.resolve_members(q, members=members)
        if not matches:
            return {"ok": False, "message": f"未匹配到成员「{q}」"}
        m = matches[0]
        raw = list(self.config.get("tiktok", "auto_download_members", default=[]) or [])
        if m.member_key not in raw:
            raw.append(m.member_key)
            self.config.set("tiktok", "auto_download_members", value=raw)
            self.config.save()
        return {
            "ok": True,
            "member": {"member_key": m.member_key, "site_id": m.site_id, "name_zh": m.name_zh or m.name_ja},
            "members": self.list_tiktok_auto_dl_members(),
        }

    def remove_tiktok_auto_dl_member(self, member_key: str) -> dict[str, Any]:
        k = (member_key or "").strip()
        raw = list(self.config.get("tiktok", "auto_download_members", default=[]) or [])
        kept = [x for x in raw if str(x).strip() != k]
        self.config.set("tiktok", "auto_download_members", value=kept)
        self.config.save()
        return {"ok": True, "removed": k, "members": self.list_tiktok_auto_dl_members()}

    # ---- TikTok Persistent Session Auth ----
    def tiktok_auth_status(self) -> dict[str, Any]:
        return self.tiktok.tiktok_auth_status()

    def tiktok_auth_login(self, timeout_seconds: int = 300) -> dict[str, Any]:
        return self.tiktok.login_tiktok_interactive(timeout_seconds=timeout_seconds)

    def tiktok_auth_logout(self) -> dict[str, Any]:
        self.tiktok.clear_tiktok_auth()
        return {"ok": True, "status": self.tiktok.tiktok_auth_status()}

    # ---- Official Live & Event Schedule ----
    def sync_live_events(self, site_id: str | None = None) -> dict[str, Any]:
        events, errors = self.live_fetcher.fetch_all(site_id=site_id)
        saved = self.storage.replace_live_events(events, site_id=site_id)
        now_s = time.strftime("%Y-%m-%d %H:%M:%S")
        self.storage.set_state("live_events_synced_at", now_s)
        return {
            "ok": len(events) > 0 or not errors,
            "count": saved,
            "synced_at": now_s,
            "errors": errors,
        }

    def list_live_events(
        self,
        *,
        site_id: str | None = None,
        category: str | None = None,
        include_past: bool = False,
        month: str = "",
        auto_sync_if_empty: bool = True,
    ) -> dict[str, Any]:
        today_s = time.strftime("%Y-%m-%d")
        all_rows = self.storage.list_live_events(limit=1500)
        sync_errors: list[str] = []
        if not all_rows and auto_sync_if_empty:
            sync_res = self.sync_live_events()
            sync_errors = sync_res.get("errors") or []
            all_rows = self.storage.list_live_events(limit=1500)
        from_date = "" if include_past else today_s
        events = self.storage.list_live_events(
            site_id=site_id or None,
            category=category or None,
            from_date=from_date,
            month=month,
            limit=800,
        )
        upcoming_count = sum(1 for r in all_rows if r.get("event_date", "") >= today_s)
        return {
            "events": events,
            "total": len(all_rows),
            "upcoming_count": upcoming_count,
            "today": today_s,
            "synced_at": self.storage.get_state("live_events_synced_at", ""),
            "errors": sync_errors,
        }
