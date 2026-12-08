"""Configuration manager with JSON persistence."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = Path(os.environ.get("SAKAMICHI_DATA_DIR") or (PROJECT_ROOT / "data")).expanduser().resolve()
DEFAULT_CACHE_DIR = DEFAULT_DATA_DIR / "cache"
DEFAULT_DOWNLOAD_DIR = PROJECT_ROOT / "downloads"


def resolve_project_path(raw: str | Path | None, default: Path) -> Path:
    """Resolve empty/relative paths portably against PROJECT_ROOT while preserving explicit absolute paths."""
    val = str(raw or "").strip()
    if not val:
        return default.resolve()
    p = Path(val).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p.resolve()


DEFAULT_CONFIG: dict[str, Any] = {
    "download_dir": "downloads",
    "folder_layout": "by_member",  # "by_member" | "by_date"
    "save_post_text": True,
    "save_meta_json": True,
    "max_download_workers": 8,
    "http_proxy": os.environ.get("SAKAMICHI_PROXY", ""),
    # Master switch: when false the proxy address is kept but every request goes out directly.
    "proxy_enabled": False,
    # When the proxy is only needed for blocked overseas hosts, list them here so domestic
    # sites (official blogs, mirrors) keep going out directly and stay fast. Empty = proxy all.
    "proxy_hosts": [
        "instagram.com",
        "cdninstagram.com",
        "fbcdn.net",
        "tiktok.com",
        "tiktokcdn.com",
        "tiktokcdn-us.com",
        "tiktokcdn-eu.com",
        "tiktokv.com",
        "youtube.com",
        "ytimg.com",
        "ggpht.com",
        "googlevideo.com",
        "x.com",
        "twitter.com",
        "twimg.com",
        "t.co",
        "api.openai.com",
        "openai.com",
        "telegram.org",
        "t.me",
        "discord.com",
        "discordapp.com",
    ],
    "request_timeout": 20,
    "enabled_sites": ["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"],
    "cache": {
        "enabled": True,
        "dir": "data/cache",
        "max_size_gb": 10.0,
        "list_ttl_seconds": 45,
        "member_list_ttl_seconds": 90,
        "detail_ttl_hours": 168,
        "artist_ttl_hours": 12,
        "image_ttl_days": 30,
        "tiktok_api_ttl_seconds": 300,
        "min_host_interval_ms": 250,
        "stale_on_error": True,
    },
    "translation": {
        "enabled": True,
        "engine": "auto",  # "auto" | "google" | "openai"
        "auto_translate_on_open": True,
        "auto_translate_new": False,
        "default_view_mode": "bilingual",  # "bilingual" | "zh" | "ja"
        "openai_base_url": "https://api.openai.com/v1",
        "openai_api_key": "",
        "openai_model": "gpt-4o-mini",
    },
    "monitor": {
        "enabled": True,
        "interval_seconds": 60,
        "auto_download_mode": "all",  # "all" | "starred_only" | "none"
        "notify_mode": "all",         # "all" | "starred_only"
        "notify_on_initial_seed": False,
        "stealth_jitter": True,       # Randomize polling intervals & add polite request spacing
    },
    "instagram": {
        "monitor_enabled": True,
        "monitor_scope": "all",           # "starred_only" | "all"
        "monitor_interval_minutes": 5,
        "monitor_batch_size": 25,         # Round-robin batch cap per background cycle
        "backfill_batch_size": 5,         # Members refreshed per "加载更多" click
        "backfill_min_revisit_seconds": 60,   # Don't re-crawl the same member within this window
        "api_ttl_seconds": 120,
        "stories_enabled": False,
        "auto_download_stories": False,
        "stories_ttl_seconds": 90,
    },
    "tiktok": {
        "monitor_enabled": True,
        "monitor_interval_minutes": 5,
        "monitor_pages": 1,               # Lightweight 1-page check per account in background
        "max_backfill_pages": 20,         # Depth ceiling when clicking "加载更多"
        "backfill_pages_per_click": 1,    # Pages pulled from the mirror per "加载更多" click
        "auto_download_mode": "none",     # "none" | "starred_only" | "all"
        "auto_download_members": [],      # List of member_keys whose TikTok videos auto-download HD
    },
    "youtube": {
        "monitor_enabled": True,
        "monitor_interval_minutes": 10,
    },
    "x": {
        "custom_accounts": {},   # {site_id: [{"handle": "...", "label": "..."}]}
        "custom_tags": {},       # {site_id: ["tag1", "tag2"]}
        "disabled_presets": [],  # ["site_id:@handle", "site_id:#tag"]
        "max_backfill_pages": 12,  # Depth ceiling when clicking "加载更多"
    },
    "tab_refresh": {
        "enabled": True,
        "debounce_ms": 800,
        "min_global_gap_seconds": 2,
        "cooldown_seconds": {
            "feed": 30,
            "instagram": 60,
            "tiktok": 60,
            "youtube": 120,
            "x": 60,
        },
    },
    "notifications": {
        "windows_toast": True,
        "browser_push": True,
        "quiet_hours_enabled": True,
        "quiet_start_hour": 22,
        "quiet_end_hour": 9,
        "webhook_type": "none",  # "none" | "bark" | "telegram" | "discord" | "serverchan" | "pushplus" | "feishu" | "dingtalk" | "wecom" | "custom"
        "webhook_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "bark_url": "",
        "serverchan_key": "",
        "pushplus_token": "",
    },
    "web": {
        "host": "0.0.0.0",
        "port": 8765,
    },
    "custom_aliases": {},  # {"sakurazaka46:69": ["我的小月亮", "甜瞳"]}
    "custom_ig_handles": {},  # {"sakurazaka46:69": "example_handle"}
    "starred_members": [], # ["sakurazaka46:69", "hinatazaka46:12"]
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


class ConfigManager:
    def __init__(self, config_path: Path | str | None = None) -> None:
        self.path = Path(config_path) if config_path else (DEFAULT_DATA_DIR / "config.json")
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = _deep_merge(DEFAULT_CONFIG, raw)
                except Exception:
                    self._data = copy.deepcopy(DEFAULT_CONFIG)
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.save()
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.path)

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, *keys: str, default: Any = None) -> Any:
        with self._lock:
            cur: Any = self._data
            for key in keys:
                if not isinstance(cur, dict) or key not in cur:
                    return default
                cur = cur[key]
            return copy.deepcopy(cur)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._data = _deep_merge(self._data, patch)
            self.save()
            return copy.deepcopy(self._data)

    def set_starred(self, member_key: str, starred: bool) -> list[str]:
        with self._lock:
            cur = set(self._data.get("starred_members", []))
            if starred:
                cur.add(member_key)
            else:
                cur.discard(member_key)
            self._data["starred_members"] = sorted(cur)
            self.save()
            return list(self._data["starred_members"])

    def set_custom_aliases(self, member_key: str, aliases: list[str]) -> list[str]:
        cleaned = []
        seen = set()
        for a in aliases:
            a = a.strip()
            if a and a.lower() not in seen:
                cleaned.append(a)
                seen.add(a.lower())
        with self._lock:
            mapping = self._data.setdefault("custom_aliases", {})
            if cleaned:
                mapping[member_key] = cleaned
            else:
                mapping.pop(member_key, None)
            self.save()
            return cleaned

    def set_custom_ig_handle(self, member_key: str, handle: str) -> str:
        clean = (handle or "").strip().lstrip("@").strip().strip("/")
        if "/" in clean:
            clean = clean.split("/")[-1].split("?")[0].strip()
        with self._lock:
            mapping = self._data.setdefault("custom_ig_handles", {})
            if clean:
                mapping[member_key] = clean
            else:
                mapping.pop(member_key, None)
            self.save()
            return clean

    def add_x_source(self, site_id: str, source_type: str, value: str, label: str = "") -> dict[str, Any]:
        """Add or re-enable a custom X @account or #tag under `site_id`."""
        sid = (site_id or "").strip() or "sakurazaka46"
        stype = (source_type or "").strip().lower()
        raw = (value or "").strip()
        if "/" in raw:
            raw = raw.rstrip("/").split("/")[-1].split("?")[0].strip()
        with self._lock:
            x_cfg = self._data.setdefault("x", {})
            disabled = list(x_cfg.get("disabled_presets") or [])
            if stype == "account":
                clean = raw.lstrip("@#").strip()
                if not clean:
                    raise ValueError("请输入有效的 X 账号用户名")
                preset_key = f"{sid}:@{clean}".lower()
                disabled = [d for d in disabled if str(d).lower() != preset_key]
                x_cfg["disabled_presets"] = disabled
                accts_map = x_cfg.setdefault("custom_accounts", {})
                items = list(accts_map.get(sid) or [])
                lbl = (label or "").strip() or f"@{clean}"
                found = False
                for it in items:
                    if str(it.get("handle", "")).lower() == clean.lower():
                        it["handle"] = clean
                        it["label"] = lbl
                        found = True
                        break
                if not found:
                    items.append({"handle": clean, "label": lbl})
                accts_map[sid] = items
                self.save()
                return {"site_id": sid, "source_type": "account", "value": clean, "label": lbl}
            elif stype == "tag":
                clean = raw.lstrip("#@").strip()
                if not clean:
                    raise ValueError("请输入有效的 X 标签名称")
                preset_key = f"{sid}:#{clean}".lower()
                disabled = [d for d in disabled if str(d).lower() != preset_key]
                x_cfg["disabled_presets"] = disabled
                tags_map = x_cfg.setdefault("custom_tags", {})
                items = list(tags_map.get(sid) or [])
                if not any(str(t).lower() == clean.lower() for t in items):
                    items.append(clean)
                tags_map[sid] = items
                self.save()
                return {"site_id": sid, "source_type": "tag", "value": clean, "label": f"#{clean}"}
            raise ValueError(f"不支持的来源类型: {source_type}")

    def remove_x_source(
        self,
        site_id: str,
        source_type: str,
        value: str,
        is_preset: bool = False,
    ) -> dict[str, Any]:
        """Remove a custom X source, or hide a built-in preset via `disabled_presets`."""
        sid = (site_id or "").strip()
        stype = (source_type or "").strip().lower()
        clean = (value or "").strip().lstrip("@#").strip()
        with self._lock:
            x_cfg = self._data.setdefault("x", {})
            if is_preset and clean and sid:
                marker = f"{sid}:{'@' if stype == 'account' else '#'}{clean}"
                disabled = list(x_cfg.get("disabled_presets") or [])
                if not any(str(d).lower() == marker.lower() for d in disabled):
                    disabled.append(marker)
                x_cfg["disabled_presets"] = disabled
            if stype == "account":
                accts_map = x_cfg.setdefault("custom_accounts", {})
                if sid in accts_map:
                    accts_map[sid] = [
                        it for it in (accts_map.get(sid) or [])
                        if str(it.get("handle", "")).lower() != clean.lower()
                    ]
                    if not accts_map[sid]:
                        accts_map.pop(sid, None)
            elif stype == "tag":
                tags_map = x_cfg.setdefault("custom_tags", {})
                if sid in tags_map:
                    tags_map[sid] = [
                        t for t in (tags_map.get(sid) or [])
                        if str(t).lower() != clean.lower()
                    ]
                    if not tags_map[sid]:
                        tags_map.pop(sid, None)
            self.save()
            return {"ok": True, "site_id": sid, "source_type": stype, "value": clean}

    @property
    def download_dir(self) -> Path:
        raw = os.environ.get("SAKAMICHI_DOWNLOAD_DIR") or self.get("download_dir", default="downloads")
        p = resolve_project_path(raw, DEFAULT_DOWNLOAD_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p
