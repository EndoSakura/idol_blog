"""10 GB bounded local disk cache with SQLite metadata index, LRU eviction, and single-flight coalescing."""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

GB = 1024 * 1024 * 1024
DEFAULT_MAX_CACHE_BYTES = 10 * GB
MAX_SINGLE_ENTRY_BYTES = 50 * 1024 * 1024  # Cap individual cached object at 50 MB


@dataclass
class CacheEntry:
    cache_key: str
    url: str
    category: str
    data: bytes
    content_type: str
    etag: str
    last_modified: str
    status_code: int
    size_bytes: int
    created_at: float
    expires_at: float
    last_accessed_at: float
    hit_count: int
    is_stale: bool = False


class DiskCache:
    """
    Thread-safe, crash-safe local disk cache bounded by `max_bytes` (default 10 GB).

    - Stores binary blobs sharded under `<cache_dir>/blobs/<h[:2]>/<hash>.bin`.
    - Tracks metadata, TTL, ETag/Last-Modified, LRU timestamps, and persistent stats in SQLite (WAL).
    - Automatically evicts expired entries first, then Least Recently Used (LRU) entries down to 90% watermark.
    - Provides per-key single-flight locks so concurrent requests for the same uncached URL only hit upstream once.
    """

    def __init__(
        self,
        cache_dir: Path | str,
        max_bytes: int = DEFAULT_MAX_CACHE_BYTES,
        enabled: bool = True,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.blobs_dir = self.cache_dir / "blobs"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir.mkdir(parents=True, exist_ok=True)

        self.enabled = bool(enabled)
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.RLock()
        self._closed = False

        # Single-flight lock registry with reference counts (zero memory leak)
        self._sf_guard = threading.Lock()
        self._sf_locks: dict[str, list[Any]] = {}  # key_hash -> [Lock, refcount]

        self._db_path = self.cache_dir / "cache_index.db"
        self._conn = sqlite3.connect(str(self._db_path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._total_bytes = self._recalc_total_bytes_locked()
        if self._total_bytes > self.max_bytes:
            self._evict_locked(target_bytes=int(self.max_bytes * 0.90))

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;

                CREATE TABLE IF NOT EXISTS cache_entries (
                    key_hash TEXT PRIMARY KEY,
                    cache_key TEXT NOT NULL,
                    url TEXT NOT NULL,
                    category TEXT NOT NULL,
                    content_type TEXT DEFAULT '',
                    etag TEXT DEFAULT '',
                    last_modified TEXT DEFAULT '',
                    status_code INTEGER DEFAULT 200,
                    size_bytes INTEGER NOT NULL,
                    blob_rel TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL,
                    hit_count INTEGER DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_cache_lru
                    ON cache_entries (last_accessed_at ASC);
                CREATE INDEX IF NOT EXISTS idx_cache_exp
                    ON cache_entries (expires_at ASC);
                CREATE INDEX IF NOT EXISTS idx_cache_cat
                    ON cache_entries (category);

                CREATE TABLE IF NOT EXISTS cache_metrics (
                    key TEXT PRIMARY KEY,
                    val INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._conn.close()
                except Exception:
                    pass

    @staticmethod
    def hash_key(cache_key: str) -> str:
        return hashlib.sha256(cache_key.encode("utf-8")).hexdigest()

    def _blob_path_for(self, key_hash: str) -> tuple[str, Path]:
        rel = f"{key_hash[:2]}/{key_hash}.bin"
        return rel, self.blobs_dir / key_hash[:2] / f"{key_hash}.bin"

    def _recalc_total_bytes_locked(self) -> int:
        row = self._conn.execute("SELECT COALESCE(SUM(size_bytes), 0) AS s FROM cache_entries").fetchone()
        return int(row["s"]) if row else 0

    def _inc_metric_locked(self, key: str, delta: int = 1) -> None:
        if delta == 0:
            return
        self._conn.execute(
            "INSERT INTO cache_metrics(key, val) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET val = val + excluded.val",
            (key, int(delta)),
        )

    @staticmethod
    def _unlink_safe(path: Path) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass

    def configure(self, *, enabled: bool | None = None, max_bytes: int | None = None) -> None:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if max_bytes is not None:
                self.max_bytes = max(1024, int(max_bytes))
                if not self._closed and self._total_bytes > self.max_bytes:
                    self._evict_locked(target_bytes=int(self.max_bytes * 0.90))

    @contextlib.contextmanager
    def singleflight(self, cache_key: str) -> Iterator[None]:
        """Serialize concurrent fetches for the same cache key while unrelated keys run in parallel."""
        h = self.hash_key(cache_key)
        with self._sf_guard:
            slot = self._sf_locks.get(h)
            if slot is None:
                slot = [threading.Lock(), 0]
                self._sf_locks[h] = slot
            slot[1] += 1
            lock: threading.Lock = slot[0]

        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._sf_guard:
                slot = self._sf_locks.get(h)
                if slot is not None:
                    slot[1] -= 1
                    if slot[1] <= 0:
                        self._sf_locks.pop(h, None)

    def _read_entry_locked(self, key_hash: str) -> tuple[sqlite3.Row, bytes] | None:
        row = self._conn.execute(
            "SELECT * FROM cache_entries WHERE key_hash=?",
            (key_hash,),
        ).fetchone()
        if not row:
            return None
        blob_path = self.blobs_dir / row["blob_rel"]
        try:
            data = blob_path.read_bytes()
        except OSError:
            # Blob missing on disk; clean orphaned index row
            self._conn.execute("DELETE FROM cache_entries WHERE key_hash=?", (key_hash,))
            self._conn.commit()
            self._total_bytes = self._recalc_total_bytes_locked()
            return None
        return row, data

    def get(self, cache_key: str, *, allow_stale: bool = False) -> CacheEntry | None:
        """Fetch a cached entry; updates LRU timestamp and hit metrics on a fresh hit."""
        if not self.enabled:
            return None
        key_hash = self.hash_key(cache_key)
        now = time.time()
        with self._lock:
            if self._closed:
                return None
            found = self._read_entry_locked(key_hash)
            if not found:
                return None
            row, data = found
            is_stale = now > float(row["expires_at"])
            if is_stale and not allow_stale:
                return None

            self._conn.execute(
                "UPDATE cache_entries SET last_accessed_at=?, hit_count=hit_count+1 WHERE key_hash=?",
                (now, key_hash),
            )
            if is_stale:
                self._inc_metric_locked("stale_fallbacks", 1)
            else:
                self._inc_metric_locked("hits", 1)
            self._inc_metric_locked("saved_bytes", len(data))
            self._conn.commit()

            return CacheEntry(
                cache_key=row["cache_key"],
                url=row["url"],
                category=row["category"],
                data=data,
                content_type=row["content_type"],
                etag=row["etag"],
                last_modified=row["last_modified"],
                status_code=int(row["status_code"]),
                size_bytes=len(data),
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                last_accessed_at=now,
                hit_count=int(row["hit_count"]) + 1,
                is_stale=is_stale,
            )

    def peek(self, cache_key: str) -> CacheEntry | None:
        """Read cached entry even if expired without recording a hit (for 304 validation or stale fallback)."""
        if not self.enabled:
            return None
        key_hash = self.hash_key(cache_key)
        now = time.time()
        with self._lock:
            if self._closed:
                return None
            found = self._read_entry_locked(key_hash)
            if not found:
                return None
            row, data = found
            return CacheEntry(
                cache_key=row["cache_key"],
                url=row["url"],
                category=row["category"],
                data=data,
                content_type=row["content_type"],
                etag=row["etag"],
                last_modified=row["last_modified"],
                status_code=int(row["status_code"]),
                size_bytes=len(data),
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                last_accessed_at=float(row["last_accessed_at"]),
                hit_count=int(row["hit_count"]),
                is_stale=now > float(row["expires_at"]),
            )

    def touch_revalidated(
        self,
        cache_key: str,
        ttl_seconds: float,
        etag: str = "",
        last_modified: str = "",
    ) -> None:
        """Refresh TTL after receiving HTTP 304 Not Modified."""
        if not self.enabled:
            return
        key_hash = self.hash_key(cache_key)
        now = time.time()
        new_exp = now + max(1.0, float(ttl_seconds))
        with self._lock:
            if self._closed:
                return
            row = self._conn.execute(
                "SELECT size_bytes, etag, last_modified FROM cache_entries WHERE key_hash=?",
                (key_hash,),
            ).fetchone()
            if not row:
                return
            self._conn.execute(
                """
                UPDATE cache_entries
                SET expires_at=?, last_accessed_at=?, hit_count=hit_count+1,
                    etag=?, last_modified=?
                WHERE key_hash=?
                """,
                (
                    new_exp,
                    now,
                    etag or row["etag"],
                    last_modified or row["last_modified"],
                    key_hash,
                ),
            )
            self._inc_metric_locked("revalidated_304", 1)
            self._inc_metric_locked("saved_bytes", int(row["size_bytes"]))
            self._conn.commit()

    def record_stale_fallback(self, cache_key: str, size_bytes: int) -> None:
        key_hash = self.hash_key(cache_key)
        now = time.time()
        with self._lock:
            if self._closed:
                return
            self._conn.execute(
                "UPDATE cache_entries SET last_accessed_at=?, hit_count=hit_count+1 WHERE key_hash=?",
                (now, key_hash),
            )
            self._inc_metric_locked("stale_fallbacks", 1)
            self._inc_metric_locked("saved_bytes", max(0, int(size_bytes)))
            self._conn.commit()

    def record_miss(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._closed:
                return
            self._inc_metric_locked("misses", 1)
            self._conn.commit()

    def put(
        self,
        cache_key: str,
        url: str,
        data: bytes,
        *,
        category: str = "other",
        ttl_seconds: float = 60.0,
        content_type: str = "",
        etag: str = "",
        last_modified: str = "",
        status_code: int = 200,
    ) -> bool:
        """Atomically write data to disk cache and enforce max_bytes cap via expired-first + LRU eviction."""
        if not self.enabled:
            return False
        size = len(data)
        if size <= 0:
            return False
        if size > MAX_SINGLE_ENTRY_BYTES or size > self.max_bytes:
            return False

        key_hash = self.hash_key(cache_key)
        blob_rel, blob_path = self._blob_path_for(key_hash)
        blob_path.parent.mkdir(parents=True, exist_ok=True)

        # Write temp blob outside DB lock for high throughput
        tmp_path = blob_path.parent / f".{key_hash}.{threading.get_ident()}.{time.monotonic_ns()}.tmp"
        try:
            tmp_path.write_bytes(data)
        except OSError as exc:
            logger.debug("Cache temp write failed for %s: %s", url, exc)
            self._unlink_safe(tmp_path)
            return False

        now = time.time()
        expires_at = now + max(1.0, float(ttl_seconds))

        try:
            with self._lock:
                if self._closed:
                    self._unlink_safe(tmp_path)
                    return False

                # Replace target blob atomically (retry briefly on Windows transient share lock)
                replaced = False
                for attempt in range(3):
                    try:
                        tmp_path.replace(blob_path)
                        replaced = True
                        break
                    except PermissionError:
                        if attempt < 2:
                            time.sleep(0.03 * (attempt + 1))
                if not replaced:
                    self._unlink_safe(tmp_path)
                    return False

                prev = self._conn.execute(
                    "SELECT size_bytes FROM cache_entries WHERE key_hash=?",
                    (key_hash,),
                ).fetchone()
                prev_size = int(prev["size_bytes"]) if prev else 0

                self._conn.execute(
                    """
                    INSERT INTO cache_entries(
                        key_hash, cache_key, url, category, content_type,
                        etag, last_modified, status_code, size_bytes, blob_rel,
                        created_at, expires_at, last_accessed_at, hit_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    ON CONFLICT(key_hash) DO UPDATE SET
                        url=excluded.url,
                        category=excluded.category,
                        content_type=excluded.content_type,
                        etag=excluded.etag,
                        last_modified=excluded.last_modified,
                        status_code=excluded.status_code,
                        size_bytes=excluded.size_bytes,
                        blob_rel=excluded.blob_rel,
                        created_at=excluded.created_at,
                        expires_at=excluded.expires_at,
                        last_accessed_at=excluded.last_accessed_at
                    """,
                    (
                        key_hash,
                        cache_key,
                        url,
                        category,
                        content_type,
                        etag,
                        last_modified,
                        int(status_code),
                        size,
                        blob_rel,
                        now,
                        expires_at,
                        now,
                    ),
                )
                self._total_bytes = max(0, self._total_bytes - prev_size + size)
                self._conn.commit()

                if self._total_bytes > self.max_bytes:
                    target = int(self.max_bytes * 0.90)
                    self._evict_locked(target_bytes=target, exclude_hash=key_hash)
            return True
        except Exception as exc:
            logger.debug("Cache put failed for %s: %s", url, exc)
            self._unlink_safe(tmp_path)
            return False

    def _evict_locked(self, target_bytes: int, exclude_hash: str = "") -> tuple[int, int]:
        """Evict expired entries first, then LRU entries until total_bytes <= target_bytes."""
        now = time.time()
        evicted_count = 0
        evicted_bytes = 0

        # Phase 1: Prune expired entries oldest-first
        exp_rows = self._conn.execute(
            "SELECT key_hash, blob_rel, size_bytes FROM cache_entries "
            "WHERE expires_at <= ? AND key_hash != ? ORDER BY expires_at ASC",
            (now, exclude_hash),
        ).fetchall()
        for r in exp_rows:
            if self._total_bytes <= target_bytes:
                break
            self._conn.execute("DELETE FROM cache_entries WHERE key_hash=?", (r["key_hash"],))
            self._unlink_safe(self.blobs_dir / r["blob_rel"])
            sz = int(r["size_bytes"])
            self._total_bytes = max(0, self._total_bytes - sz)
            evicted_count += 1
            evicted_bytes += sz

        # Phase 2: LRU eviction
        if self._total_bytes > target_bytes:
            lru_rows = self._conn.execute(
                "SELECT key_hash, blob_rel, size_bytes FROM cache_entries "
                "WHERE key_hash != ? ORDER BY last_accessed_at ASC, created_at ASC",
                (exclude_hash,),
            ).fetchall()
            for r in lru_rows:
                if self._total_bytes <= target_bytes:
                    break
                self._conn.execute("DELETE FROM cache_entries WHERE key_hash=?", (r["key_hash"],))
                self._unlink_safe(self.blobs_dir / r["blob_rel"])
                sz = int(r["size_bytes"])
                self._total_bytes = max(0, self._total_bytes - sz)
                evicted_count += 1
                evicted_bytes += sz

        if evicted_count > 0:
            self._inc_metric_locked("evicted_entries", evicted_count)
            self._inc_metric_locked("evicted_bytes", evicted_bytes)
            self._conn.commit()
            logger.info(
                "DiskCache evicted %d entries (%.2f MB) to stay within %.2f GB limit",
                evicted_count,
                evicted_bytes / (1024 * 1024),
                self.max_bytes / GB,
            )
        return evicted_count, evicted_bytes

    def clear(self, *, category: str | None = None, expired_only: bool = False) -> dict[str, Any]:
        """Clear expired, category-specific, or all cache entries (never touches downloads/)."""
        now = time.time()
        removed_count = 0
        removed_bytes = 0
        with self._lock:
            if self._closed:
                return {"removed_entries": 0, "removed_bytes": 0}

            sql = "SELECT key_hash, blob_rel, size_bytes FROM cache_entries WHERE 1=1"
            params: list[Any] = []
            if expired_only:
                sql += " AND expires_at <= ?"
                params.append(now)
            if category:
                if category == "html":
                    sql += " AND category LIKE 'html%'"
                else:
                    sql += " AND category = ?"
                    params.append(category)

            rows = self._conn.execute(sql, params).fetchall()
            for r in rows:
                self._conn.execute("DELETE FROM cache_entries WHERE key_hash=?", (r["key_hash"],))
                self._unlink_safe(self.blobs_dir / r["blob_rel"])
                removed_count += 1
                removed_bytes += int(r["size_bytes"])

            # If clearing everything (not filtered), also sweep any stray orphan .bin/.tmp files in blobs/
            if not expired_only and not category:
                for root_dir, _, files in os.walk(self.blobs_dir):
                    for fn in files:
                        self._unlink_safe(Path(root_dir) / fn)

            self._conn.commit()
            self._total_bytes = self._recalc_total_bytes_locked()

        return {
            "removed_entries": removed_count,
            "removed_bytes": removed_bytes,
            "stats": self.stats(),
        }

    def stats(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            if self._closed:
                return {"enabled": self.enabled, "max_bytes": self.max_bytes, "used_bytes": 0}

            total_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS sz FROM cache_entries"
            ).fetchone()
            entry_count = int(total_row["cnt"]) if total_row else 0
            used_bytes = int(total_row["sz"]) if total_row else 0
            self._total_bytes = used_bytes

            exp_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS sz FROM cache_entries WHERE expires_at <= ?",
                (now,),
            ).fetchone()
            expired_count = int(exp_row["cnt"]) if exp_row else 0
            expired_bytes = int(exp_row["sz"]) if exp_row else 0

            cat_rows = self._conn.execute(
                "SELECT category, COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS sz "
                "FROM cache_entries GROUP BY category"
            ).fetchall()
            raw_cats: dict[str, dict[str, int]] = {}
            grouped: dict[str, dict[str, int]] = {
                "image": {"count": 0, "bytes": 0},
                "html": {"count": 0, "bytes": 0},
                "api": {"count": 0, "bytes": 0},
            }
            for r in cat_rows:
                cat = r["category"]
                c_cnt = int(r["cnt"])
                c_sz = int(r["sz"])
                raw_cats[cat] = {"count": c_cnt, "bytes": c_sz}
                if cat.startswith("html"):
                    grouped["html"]["count"] += c_cnt
                    grouped["html"]["bytes"] += c_sz
                elif cat == "image":
                    grouped["image"]["count"] += c_cnt
                    grouped["image"]["bytes"] += c_sz
                else:
                    grouped["api"]["count"] += c_cnt
                    grouped["api"]["bytes"] += c_sz

            metrics: dict[str, int] = {}
            for mr in self._conn.execute("SELECT key, val FROM cache_metrics").fetchall():
                metrics[mr["key"]] = int(mr["val"])

        hits = metrics.get("hits", 0)
        misses = metrics.get("misses", 0)
        revalidated = metrics.get("revalidated_304", 0)
        stale_fb = metrics.get("stale_fallbacks", 0)
        saved_requests = hits + revalidated + stale_fb
        total_lookups = saved_requests + misses
        hit_rate = round((saved_requests / total_lookups) * 100.0, 1) if total_lookups > 0 else 0.0
        used_percent = round((used_bytes / self.max_bytes) * 100.0, 2) if self.max_bytes > 0 else 0.0

        return {
            "enabled": self.enabled,
            "cache_dir": str(self.cache_dir),
            "max_bytes": self.max_bytes,
            "max_size_gb": round(self.max_bytes / GB, 2),
            "used_bytes": used_bytes,
            "used_percent": min(100.0, used_percent),
            "entry_count": entry_count,
            "expired_count": expired_count,
            "expired_bytes": expired_bytes,
            "by_group": grouped,
            "by_category": raw_cats,
            "hits": hits,
            "misses": misses,
            "revalidated_304": revalidated,
            "stale_fallbacks": stale_fb,
            "saved_requests": saved_requests,
            "saved_bytes": metrics.get("saved_bytes", 0),
            "hit_rate": hit_rate,
            "evicted_entries": metrics.get("evicted_entries", 0),
            "evicted_bytes": metrics.get("evicted_bytes", 0),
        }
