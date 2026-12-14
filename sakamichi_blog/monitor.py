"""Background blog update monitor with dual-signal change detection."""
from __future__ import annotations

import logging
import random
import threading
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .service import BlogService

logger = logging.getLogger(__name__)


def _jitter_seconds(base_seconds: float, stealth: bool = True) -> float:
    """Apply ±20% randomized jitter so background polling never forms a robotic periodic beacon."""
    if not stealth:
        return base_seconds
    return max(15.0, base_seconds * random.uniform(0.82, 1.22))


class BlogMonitor:
    def __init__(self, service: BlogService) -> None:
        self.service = service
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._check_lock = threading.Lock()
        self._ig_lock = threading.Lock()
        self._tk_lock = threading.Lock()
        self._yt_lock = threading.Lock()
        self._running = False
        self._last_check_at = ""
        self._last_check_duration = 0.0
        self._last_error = ""
        self._total_checks = 0
        self._total_new_posts = 0
        self._next_ig_ts = 0.0
        self._next_hinata_msg_ts = 0.0
        self._next_hm_keepalive_ts = 0.0
        self._next_social_keepalive_ts = 0.0
        self._last_ig_check_at = ""
        self._total_new_ig_posts = 0
        self._next_tiktok_ts = 0.0
        self._last_tiktok_check_at = ""
        self._total_new_tiktok_videos = 0
        self._next_youtube_ts = 0.0
        self._last_youtube_check_at = ""
        self._total_new_youtube_videos = 0
        self._web_base_url = ""

    def set_web_base_url(self, url: str) -> None:
        self._web_base_url = url

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def status(self) -> dict[str, Any]:
        mon_cfg = self.service.config.get("monitor", default={}) or {}
        return {
            "running": self.is_running,
            "enabled_in_config": bool(mon_cfg.get("enabled", True)),
            "interval_seconds": int(mon_cfg.get("interval_seconds", 60)),
            "stealth_jitter": bool(mon_cfg.get("stealth_jitter", True)),
            "auto_download_mode": mon_cfg.get("auto_download_mode", "all"),
            "notify_mode": mon_cfg.get("notify_mode", "all"),
            "last_check_at": self._last_check_at,
            "last_check_duration": round(self._last_check_duration, 2),
            "last_error": self._last_error,
            "total_checks": self._total_checks,
            "total_new_posts": self._total_new_posts,
            "ig_monitor_enabled": bool(self.service.config.get("instagram", "monitor_enabled", default=True)),
            "ig_last_check_at": self._last_ig_check_at,
            "total_new_ig_posts": self._total_new_ig_posts,
            "tiktok_monitor_enabled": bool(self.service.config.get("tiktok", "monitor_enabled", default=True)),
            "tiktok_last_check_at": self._last_tiktok_check_at,
            "total_new_tiktok_videos": self._total_new_tiktok_videos,
            "youtube_monitor_enabled": bool(self.service.config.get("youtube", "monitor_enabled", default=True)),
            "youtube_last_check_at": self._last_youtube_check_at,
            "total_new_youtube_videos": self._total_new_youtube_videos,
        }

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="sakamichi-monitor", daemon=True)
        self._thread.start()
        self.service.event_bus.publish("monitor_status", self.status())

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self.service.event_bus.publish("monitor_status", self.status())

    def trigger_now(self) -> dict[str, Any]:
        """Run an immediate fresh check synchronously (bypassing list cache) and return results."""
        return self.check_once(force=True)

    def notify_config_changed(self) -> None:
        """Wake sleeping loop immediately so updated poll interval takes effect right away."""
        self._wake_event.set()

    def _spawn_secondary(self, lock: threading.Lock, name: str, fn: Any) -> None:
        if not lock.acquire(blocking=False):
            return

        def _runner() -> None:
            try:
                fn()
            finally:
                lock.release()

        threading.Thread(target=_runner, name=name, daemon=True).start()

    def _loop(self) -> None:
        # Ensure initial member sync if DB is empty
        if not self.service.storage.list_members(active_only=False):
            try:
                self.service.sync_members(fetch_avatars=True)
            except Exception as exc:
                logger.warning("Initial member sync failed: %s", exc)

        # Stagger initial secondary platform checks so startup never fires a burst across all platforms!
        boot_ts = time.time()
        if self._next_youtube_ts == 0.0:
            self._next_youtube_ts = boot_ts + random.uniform(15.0, 30.0)
        if self._next_tiktok_ts == 0.0:
            self._next_tiktok_ts = boot_ts + random.uniform(25.0, 45.0)
        if self._next_ig_ts == 0.0:
            self._next_ig_ts = boot_ts + random.uniform(10.0, 20.0)
        if self._next_hm_keepalive_ts == 0.0:
            self._next_hm_keepalive_ts = boot_ts + 2700.0  # 45 min
        if self._next_social_keepalive_ts == 0.0:
            self._next_social_keepalive_ts = boot_ts + 21600.0  # 6 hours

        while not self._stop_event.is_set():
            try:
                self.check_once(force=False)
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("Monitor check error: %s", exc)

            # Run AT MOST ONE due secondary platform per cycle so gateway traffic stays gentle & spread out
            mon_cfg = self.service.config.get("monitor", default={}) or {}
            stealth = bool(mon_cfg.get("stealth_jitter", True))
            now_ts = time.time()
            ran_secondary = False

            if not self._stop_event.is_set():
                if now_ts >= self._next_hinata_msg_ts:
                    self._next_hinata_msg_ts = now_ts + _jitter_seconds(60, stealth)
                    st = self.service.hinata_msg_status()
                    if st.get("logged_in"):
                        try:
                            hm_res = self.service.sync_hinata_messages(group_id=84, count=50, incremental=True)
                            if hm_res.get("ok") and hm_res.get("new_count", 0) > 0:
                                self.service.event_bus.publish("hinata_msg_new", hm_res)
                                try:
                                    if not self.service.notifier.is_quiet_hours():
                                        from .notifier import _send_windows_toast

                                        _send_windows_toast(
                                            title="💬 大野 愛実 有新 MSG",
                                            body=f"已自动抓取并保存 {hm_res['new_count']} 条新消息",
                                            open_path=str(self.service.hinata_msg.media_dir),
                                            action_label="打开 MSG 目录",
                                        )
                                except Exception:
                                    pass
                            elif hm_res.get("auth_expired"):
                                self.service.event_bus.publish("hinata_msg_expired", hm_res)
                                try:
                                    from .notifier import notify_desktop

                                    notify_desktop(
                                        title="⚠️ 日向坂 MSG 登录凭证已失效",
                                        body="请打开网页端点击「立即二次登录」刷新凭证",
                                    )
                                except Exception:
                                    pass
                        except Exception as exc:
                            logger.warning("Hinatazaka Message monitor check error: %s", exc)

            if not self._stop_event.is_set():
                ig_cfg = self.service.config.get("instagram", default={}) or {}
                if bool(ig_cfg.get("monitor_enabled", True)) and now_ts >= self._next_ig_ts:
                    ig_interval_s = max(2, int(ig_cfg.get("monitor_interval_minutes", 2))) * 60
                    self._next_ig_ts = now_ts + _jitter_seconds(ig_interval_s, stealth)

                    def _run_ig() -> None:
                        try:
                            ig_res = self.service.check_instagram_updates(
                                force=False,
                                web_base_url=self._web_base_url,
                                stop_event=self._stop_event,
                            )
                            self._last_ig_check_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            self._total_new_ig_posts += len(ig_res.get("new_posts") or [])
                            self.service.event_bus.publish("monitor_status", self.status())
                        except Exception as exc:
                            logger.warning("Instagram monitor check error: %s", exc)

                    self._spawn_secondary(self._ig_lock, "sakamichi-ig-monitor", _run_ig)

            if not self._stop_event.is_set():
                tk_cfg = self.service.config.get("tiktok", default={}) or {}
                if bool(tk_cfg.get("monitor_enabled", True)) and now_ts >= self._next_tiktok_ts:
                    tk_interval_s = max(2, int(tk_cfg.get("monitor_interval_minutes", 3))) * 60
                    self._next_tiktok_ts = now_ts + _jitter_seconds(tk_interval_s, stealth)

                    def _run_tk() -> None:
                        try:
                            tk_res = self.service.check_tiktok_updates(
                                force=False,
                                web_base_url=self._web_base_url,
                                stop_event=self._stop_event,
                            )
                            self._last_tiktok_check_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            self._total_new_tiktok_videos += len(tk_res.get("new_videos") or [])
                            self.service.event_bus.publish("monitor_status", self.status())
                        except Exception as exc:
                            logger.warning("TikTok monitor check error: %s", exc)

                    self._spawn_secondary(self._tk_lock, "sakamichi-tk-monitor", _run_tk)

            if not self._stop_event.is_set():
                yt_cfg = self.service.config.get("youtube", default={}) or {}
                if bool(yt_cfg.get("monitor_enabled", True)) and now_ts >= self._next_youtube_ts:
                    yt_interval_s = max(2, int(yt_cfg.get("monitor_interval_minutes", 3))) * 60
                    self._next_youtube_ts = now_ts + _jitter_seconds(yt_interval_s, stealth)

                    def _run_yt() -> None:
                        try:
                            yt_res = self.service.check_youtube_updates(
                                force=False,
                                web_base_url=self._web_base_url,
                                stop_event=self._stop_event,
                            )
                            self._last_youtube_check_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            self._total_new_youtube_videos += len(yt_res.get("new_videos") or [])
                            self.service.event_bus.publish("monitor_status", self.status())
                        except Exception as exc:
                            logger.warning("YouTube monitor check error: %s", exc)

                    self._spawn_secondary(self._yt_lock, "sakamichi-yt-monitor", _run_yt)

            if not self._stop_event.is_set() and now_ts >= self._next_hm_keepalive_ts:
                self._next_hm_keepalive_ts = now_ts + 2700.0  # Proactive 45-min Firebase idToken refresh
                try:
                    hm_st = self.service.hinata_msg_status()
                    if hm_st.get("logged_in"):
                        self.service.hinata_msg.refresh_auth_silent()
                except Exception as exc:
                    logger.debug("HinataMsg proactive keepalive error: %s", exc)

            if not self._stop_event.is_set() and now_ts >= self._next_social_keepalive_ts:
                self._next_social_keepalive_ts = now_ts + 21600.0  # Proactive 6-hour IG & TikTok cookie keepalive
                try:
                    if self.service.ig_auth_status().get("logged_in"):
                        self.service.instagram.keepalive_ig_session()
                except Exception as exc:
                    logger.debug("IG keepalive error: %s", exc)
                try:
                    if self.service.tiktok_auth_status().get("logged_in"):
                        self.service.tiktok.keepalive_tiktok_session()
                except Exception as exc:
                    logger.debug("TikTok keepalive error: %s", exc)

            interval = max(15, int(mon_cfg.get("interval_seconds", 60)))
            sleep_s = _jitter_seconds(float(interval), stealth)
            self._wake_event.wait(timeout=sleep_s)
            self._wake_event.clear()

    def check_once(self, force: bool = False) -> dict[str, Any]:
        if not self._check_lock.acquire(blocking=False):
            return {"busy": True, "new_posts": []}

        t0 = time.time()
        new_posts_out: list[dict[str, Any]] = []
        errors: list[str] = []
        try:
            mon_cfg = self.service.config.get("monitor", default={}) or {}
            auto_dl_mode = mon_cfg.get("auto_download_mode", "all")
            notify_mode = mon_cfg.get("notify_mode", "all")
            notify_on_seed = bool(mon_cfg.get("notify_on_initial_seed", False))
            starred_set = set(self.service.config.get("starred_members", default=[]))
            interval = max(15, int(mon_cfg.get("interval_seconds", 60)))
            cfg_list_ttl = int(self.service.config.get("cache", "list_ttl_seconds", default=45))
            # Keep polling TTL slightly shorter than poll interval so scheduled checks stay timely
            # while still letting manual refreshes reuse the freshly cached page.
            poll_ttl = None if force else float(min(cfg_list_ttl, max(10, interval - 5)))

            stealth = bool(mon_cfg.get("stealth_jitter", True))
            site_items = list(self.service.providers.items())
            if not force and stealth and len(site_items) > 1:
                random.shuffle(site_items)

            for site_idx, (site_id, provider) in enumerate(site_items):
                if self._stop_event.is_set():
                    break
                if site_idx > 0 and not force and stealth:
                    if self._stop_event.wait(timeout=random.uniform(0.8, 2.2)):
                        break
                seed_key = f"seeded:{site_id}"
                already_seeded = self.service.storage.get_state(seed_key) == "1"

                # Snapshot previous member update hints to catch updates even if delayed in card list
                prev_hints = {
                    m.member_id: m.latest_update_hint
                    for m in self.service.storage.list_members(site_id=site_id, active_only=False)
                }

                try:
                    summaries, member_hints = provider.fetch_latest_posts(
                        page=0,
                        bypass_cache=force,
                        cache_ttl=poll_ttl,
                    )
                except Exception as exc:
                    err_msg = f"{site_id}: {exc}"
                    errors.append(err_msg)
                    logger.warning("Failed polling %s: %s", site_id, exc)
                    continue

                if member_hints:
                    # Enrich Chinese names before persisting
                    for m in member_hints:
                        self.service.enrich_member_in_place(m)
                    self.service.storage.upsert_members(member_hints, mark_missing_inactive=False)

                if summaries:
                    arch_pg = 0 if site_id != "hinatazaka46" else None
                    self.service.record_global_blog_frontier(site_id, summaries, archive_page=arch_pg)

                # Detect members whose dropdown timestamp changed (including brand-new members' first blog!)
                changed_member_ids: list[str] = []
                if already_seeded:
                    for m in member_hints:
                        old_hint = prev_hints.get(m.member_id, "")
                        if m.latest_update_hint and m.latest_update_hint != old_hint:
                            changed_member_ids.append(m.member_id)

                # Merge summaries with any newly updated member's top post unless an UNSEEN post of hers is already present
                seen_post_ids = {s.post_id for s in summaries}
                unseen_members_in_feed = {
                    s.member_id
                    for s in summaries
                    if s.member_id and not self.service.storage.has_post(site_id, s.post_id)
                }
                for m_id in changed_member_ids:
                    if m_id in unseen_members_in_feed:
                        continue
                    try:
                        # Bypass member-list cache because we know her dropdown timestamp just changed
                        m_posts = provider.fetch_member_posts(m_id, page=0, bypass_cache=True)
                        if m_posts and m_posts[0].post_id not in seen_post_ids:
                            summaries.insert(0, m_posts[0])
                            seen_post_ids.add(m_posts[0].post_id)
                    except Exception as exc:
                        logger.debug("Fallback fetch_member_posts(%s, %s) failed: %s", site_id, m_id, exc)

                # Process oldest -> newest among new summaries so chronological order is preserved
                newly_discovered = []
                for summary in summaries:
                    mem = self.service.storage.get_member(site_id, summary.member_id) if summary.member_id else None
                    zh_name = mem.name_zh if mem else self.service.guess_zh_name(summary.member_name_ja)
                    is_new = self.service.storage.upsert_summary(summary, member_name_zh=zh_name)
                    if is_new:
                        newly_discovered.append(summary)

                if not already_seeded:
                    self.service.storage.set_state(seed_key, "1")
                    if not notify_on_seed:
                        continue

                for summary in reversed(newly_discovered):
                    member_key = f"{site_id}:{summary.member_id}" if summary.member_id else ""
                    is_starred = member_key in starred_set

                    should_download = (
                        auto_dl_mode == "all"
                        or (auto_dl_mode == "starred_only" and is_starred)
                    )
                    should_notify = (
                        notify_mode == "all"
                        or (notify_mode == "starred_only" and is_starred)
                    )

                    if not should_download and not should_notify:
                        continue

                    try:
                        if should_download:
                            dl_res = self.service.grab_post(site_id, summary.post_id, summary.url, summary=summary)
                            post = dl_res.post
                        else:
                            post = self.service.fetch_and_store_post(site_id, summary.post_id, summary.url, summary=summary)
                        post.is_new = True

                        if should_notify:
                            channels = self.service.notifier.notify_new_post(post, web_base_url=self._web_base_url)
                            self.service.storage.record_notification(post, channels)

                        new_posts_out.append(post.to_dict())
                        self._total_new_posts += 1
                    except Exception as exc:
                        errors.append(f"{site_id}:{summary.post_id}: {exc}")
                        logger.warning("Failed handling new post %s:%s: %s", site_id, summary.post_id, exc)

            self._total_checks += 1
            self._last_check_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._last_check_duration = time.time() - t0
            self._last_error = "; ".join(errors) if errors else ""
            self.service.event_bus.publish("monitor_status", self.status())
            return {
                "busy": False,
                "checked_at": self._last_check_at,
                "duration": round(self._last_check_duration, 2),
                "new_posts": new_posts_out,
                "errors": errors,
            }
        finally:
            self._check_lock.release()
