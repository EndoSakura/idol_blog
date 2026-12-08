"""Resilient thread-safe HTTP client with 10 GB disk caching, conditional 304, single-flight, and polite host rate limiting."""
from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

if TYPE_CHECKING:
    from .cache import DiskCache

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,zh-CN;q=0.9,zh;q=0.8,en;q=0.7",
}

DEFAULT_CACHE_POLICY: dict[str, Any] = {
    "list_ttl_seconds": 45,
    "member_list_ttl_seconds": 90,
    "detail_ttl_hours": 168,
    "artist_ttl_hours": 12,
    "image_ttl_days": 30,
    "tiktok_api_ttl_seconds": 300,
    "min_host_interval_ms": 250,
    "stale_on_error": True,
}


class _FallbackProxySession(requests.Session):
    """Session that prefers configured proxy and falls back to direct connection on ProxyError."""

    def __init__(self, client: "HttpClient") -> None:
        super().__init__()
        self._client = client

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        if self.proxies and "proxies" not in kwargs:
            if time.monotonic() < self._client._proxy_down_until:
                kwargs["proxies"] = {"http": None, "https": None}
            else:
                try:
                    return super().request(method, url, **kwargs)
                except requests.exceptions.ProxyError:
                    self._client._proxy_down_until = time.monotonic() + 60.0
                    logger.warning("Proxy unavailable for %s; falling back to direct connection", url)
                    kwargs["proxies"] = {"http": None, "https": None}
        return super().request(method, url, **kwargs)


class HttpClient:
    def __init__(
        self,
        proxy: str = "",
        timeout: float = 20.0,
        max_retries: int = 3,
        pool_maxsize: int = 16,
        cache: DiskCache | None = None,
        cache_config: dict[str, Any] | None = None,
        proxy_hosts: list[str] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.timeout = timeout
        self.max_retries = max_retries
        self.proxy = proxy.strip()
        self._proxy_version = 0
        self._proxy_down_until = 0.0
        self._proxy_hosts: list[str] = [h.strip().lower() for h in (proxy_hosts or []) if str(h).strip()]
        self._pool_maxsize = pool_maxsize
        self._local = threading.local()

        self.cache: DiskCache | None = cache
        self._cache_policy: dict[str, Any] = dict(DEFAULT_CACHE_POLICY)
        if cache_config:
            self.update_cache_config(cache_config)

        # Polite per-host request spacing (anti-hammering)
        self._host_guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last_ts: dict[str, float] = {}

    def update_cache_config(self, cfg: dict[str, Any]) -> None:
        with self._lock:
            for k in DEFAULT_CACHE_POLICY:
                if k in cfg:
                    self._cache_policy[k] = cfg[k]

    def _policy_val(self, key: str) -> Any:
        with self._lock:
            return self._cache_policy.get(key, DEFAULT_CACHE_POLICY[key])

    def resolve_cache_policy(self, url: str, default_category: str = "html") -> tuple[str, float]:
        """Classify URL and compute appropriate TTL in seconds based on live cache policy."""
        u = url.lower()
        if default_category == "image":
            days = max(1.0, float(self._policy_val("image_ttl_days")))
            return "image", days * 86400.0
        if "/diary/detail/" in u or "/blog/detail/" in u:
            hours = max(1.0, float(self._policy_val("detail_ttl_hours")))
            return "html_detail", hours * 3600.0
        if "/search/artist" in u or "/artist/" in u or "/feature/profile" in u or "/api/list/member" in u:
            hours = max(1.0, float(self._policy_val("artist_ttl_hours")))
            return "html_artist", hours * 3600.0
        if (
            ("ct=" in u and ("/diary/" in u or "/api/list/blog" in u))
            or ("writer=" in u and "writer=0" not in u and "/blog/" in u)
        ):
            secs = max(10.0, float(self._policy_val("member_list_ttl_seconds")))
            return "html_member", secs
        if "/diary/" in u or "/blog/list/" in u or "/api/list/blog" in u:
            secs = max(10.0, float(self._policy_val("list_ttl_seconds")))
            return "html_list", secs
        secs = max(10.0, float(self._policy_val("list_ttl_seconds")))
        return default_category, secs

    def _throttle_host(self, url: str) -> None:
        """Enforce gentle minimum spacing between upstream requests to the same host."""
        min_ms = max(0, int(self._policy_val("min_host_interval_ms") or 0))
        if min_ms <= 0:
            return
        host = (urlparse(url).hostname or "").lower()
        if not host or host in ("127.0.0.1", "localhost"):
            return
        with self._host_guard:
            hlock = self._host_locks.get(host)
            if hlock is None:
                hlock = threading.Lock()
                self._host_locks[host] = hlock
        min_gap = min_ms / 1000.0
        with hlock:
            now = time.monotonic()
            prev = self._host_last_ts.get(host, 0.0)
            wait = min_gap - (now - prev)
            if wait > 0:
                time.sleep(wait)
            self._host_last_ts[host] = time.monotonic()

    def _build_session(self, proxy: str) -> requests.Session:
        session = _FallbackProxySession(self)
        session.headers.update(DEFAULT_HEADERS)
        adapter = HTTPAdapter(
            pool_connections=self._pool_maxsize,
            pool_maxsize=self._pool_maxsize,
        )
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        if proxy:
            session.proxies = {"http": proxy, "https": proxy}
        return session

    def _use_proxy_for(self, url: str | None) -> bool:
        """Decide whether a URL should go through the proxy.

        With an empty allow-list the proxy covers every request (legacy behaviour). When
        `proxy_hosts` is configured only those hosts are tunnelled, so domestic sites such as
        the official blogs keep going out directly and stay fast.
        """
        if not self.proxy:
            return False
        if not self._proxy_hosts:
            return True
        if not url:
            return False
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return False
        return any(host == h or host.endswith("." + h) for h in self._proxy_hosts)

    def _get_session(self, url: str | None = None) -> requests.Session:
        with self._lock:
            ver = self._proxy_version
            proxy = self.proxy
        use_proxy = self._use_proxy_for(url)
        slot = "proxied_session" if use_proxy else "direct_session"
        session = getattr(self._local, slot, None)
        session_ver = getattr(self._local, slot + "_ver", -1)
        if session is None or session_ver != ver:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
            session = self._build_session(proxy if use_proxy else "")
            setattr(self._local, slot, session)
            setattr(self._local, slot + "_ver", ver)
        return session

    def update_proxy(self, proxy: str, proxy_hosts: list[str] | None = None) -> None:
        proxy = (proxy or "").strip()
        with self._lock:
            changed = proxy != self.proxy
            if proxy_hosts is not None:
                hosts = [h.strip().lower() for h in proxy_hosts if str(h).strip()]
                if hosts != self._proxy_hosts:
                    self._proxy_hosts = hosts
                    changed = True
            if changed:
                self.proxy = proxy
                self._proxy_version += 1

    def _fetch_cached(
        self,
        url: str,
        *,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        max_bytes: int | None = None,
        default_category: str = "html",
        cache_category: str | None = None,
        cache_ttl: float | None = None,
        bypass_cache: bool = False,
        is_text: bool = False,
    ) -> tuple[bytes, str, bool]:
        """
        Core GET helper with DiskCache lookup, single-flight coalescing,
        HTTP 304 conditional validation, polite host throttling, and stale-on-error fallback.
        Returns (payload_bytes, content_type, from_cache).
        """
        cache = self.cache
        auto_cat, auto_ttl = self.resolve_cache_policy(url, default_category=default_category)
        category = cache_category or auto_cat
        ttl = auto_ttl if cache_ttl is None else float(cache_ttl)
        use_cache = bool(cache is not None and cache.enabled and ttl > 0)
        cache_key = f"GET:{url}"

        # Fast path: fresh cache hit without waiting on any lock
        if use_cache and not bypass_cache:
            assert cache is not None
            hit = cache.get(cache_key)
            if hit is not None:
                if max_bytes is None or len(hit.data) <= max_bytes:
                    return hit.data, hit.content_type, True

        def _do_upstream() -> tuple[bytes, str, bool]:
            stale = cache.peek(cache_key) if (use_cache and cache is not None) else None
            cond_headers: dict[str, str] = {}
            if stale is not None and stale.data:
                if stale.etag:
                    cond_headers["If-None-Match"] = stale.etag
                if stale.last_modified:
                    cond_headers["If-Modified-Since"] = stale.last_modified

            try:
                self._throttle_host(url)
                resp = self._request(
                    "GET",
                    url,
                    referer=referer,
                    timeout=timeout,
                    allow_redirects=allow_redirects,
                    stream=(max_bytes is not None and not is_text),
                    extra_headers=cond_headers or None,
                    accept_304=bool(stale is not None and stale.data),
                )
            except Exception as exc:
                if (
                    use_cache
                    and cache is not None
                    and stale is not None
                    and stale.data
                    and bool(self._policy_val("stale_on_error"))
                    and (max_bytes is None or len(stale.data) <= max_bytes)
                ):
                    logger.warning("Upstream failed for %s (%s); serving stale cache", url, exc)
                    cache.record_stale_fallback(cache_key, len(stale.data))
                    return stale.data, stale.content_type, True
                raise

            # HTTP 304 Not Modified -> reuse local cached payload!
            if resp.status_code == 304 and stale is not None and stale.data:
                try:
                    resp.close()
                except Exception:
                    pass
                if use_cache and cache is not None:
                    cache.touch_revalidated(
                        cache_key,
                        ttl_seconds=ttl,
                        etag=resp.headers.get("ETag", ""),
                        last_modified=resp.headers.get("Last-Modified", ""),
                    )
                return stale.data, stale.content_type, True

            content_type = resp.headers.get("Content-Type", "")
            etag = resp.headers.get("ETag", "")
            last_modified = resp.headers.get("Last-Modified", "")

            if is_text:
                resp.encoding = resp.encoding or "utf-8"
                if resp.encoding.lower() in ("iso-8859-1", "latin-1"):
                    resp.encoding = "utf-8"
                data = resp.text.encode("utf-8")
                if not content_type:
                    content_type = "text/html; charset=utf-8"
            elif max_bytes is not None:
                chunks: list[bytes] = []
                total = 0
                try:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"Response exceeded max size ({max_bytes} bytes)")
                        chunks.append(chunk)
                finally:
                    resp.close()
                data = b"".join(chunks)
            else:
                data = resp.content

            if use_cache and cache is not None:
                cache.record_miss()
                should_store = True
                if category == "image":
                    ct_clean = content_type.split(";")[0].strip().lower()
                    if len(data) < 12 or ct_clean.startswith(("text/", "application/json", "application/xml")):
                        should_store = False
                if should_store:
                    cache.put(
                        cache_key,
                        url,
                        data,
                        category=category,
                        ttl_seconds=ttl,
                        content_type=content_type,
                        etag=etag,
                        last_modified=last_modified,
                        status_code=resp.status_code,
                    )
            return data, content_type, False

        if use_cache and cache is not None:
            with cache.singleflight(cache_key):
                if not bypass_cache:
                    hit = cache.get(cache_key)
                    if hit is not None and (max_bytes is None or len(hit.data) <= max_bytes):
                        return hit.data, hit.content_type, True
                return _do_upstream()

        return _do_upstream()

    def get_text(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        *,
        cache_category: str | None = None,
        cache_ttl: float | None = None,
        bypass_cache: bool = False,
    ) -> str:
        data, _, _ = self._fetch_cached(
            url,
            referer=referer,
            timeout=timeout,
            default_category="html",
            cache_category=cache_category,
            cache_ttl=cache_ttl,
            bypass_cache=bypass_cache,
            is_text=True,
        )
        return data.decode("utf-8", errors="replace")

    def get_text_with_meta(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        *,
        cache_category: str | None = None,
        cache_ttl: float | None = None,
        bypass_cache: bool = False,
    ) -> tuple[str, bool]:
        """Same as get_text(), also returning whether the payload was served from local cache."""
        data, _, from_cache = self._fetch_cached(
            url,
            referer=referer,
            timeout=timeout,
            default_category="html",
            cache_category=cache_category,
            cache_ttl=cache_ttl,
            bypass_cache=bypass_cache,
            is_text=True,
        )
        return data.decode("utf-8", errors="replace"), from_cache

    def get_bytes(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        max_bytes: int | None = None,
        *,
        cache_category: str = "image",
        cache_ttl: float | None = None,
        bypass_cache: bool = False,
    ) -> tuple[bytes, str]:
        data, content_type, _ = self._fetch_cached(
            url,
            referer=referer,
            timeout=timeout,
            allow_redirects=allow_redirects,
            max_bytes=max_bytes,
            default_category=cache_category,
            cache_category=cache_category,
            cache_ttl=cache_ttl,
            bypass_cache=bypass_cache,
            is_text=False,
        )
        return data, content_type

    def get_bytes_with_meta(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        max_bytes: int | None = None,
        *,
        cache_category: str = "image",
        cache_ttl: float | None = None,
        bypass_cache: bool = False,
    ) -> tuple[bytes, str, bool]:
        """Same as get_bytes(), also returning whether the payload was served from local cache."""
        return self._fetch_cached(
            url,
            referer=referer,
            timeout=timeout,
            allow_redirects=allow_redirects,
            max_bytes=max_bytes,
            default_category=cache_category,
            cache_category=cache_category,
            cache_ttl=cache_ttl,
            bypass_cache=bypass_cache,
            is_text=False,
        )

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 12.0,
    ) -> requests.Response:
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        return self._get_session(url).post(url, json=payload, headers=req_headers, timeout=timeout)

    def _request(
        self,
        method: str,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        stream: bool = False,
        extra_headers: dict[str, str] | None = None,
        accept_304: bool = False,
    ) -> requests.Response:
        req_timeout = timeout or self.timeout
        headers: dict[str, str] = {}
        if extra_headers:
            headers.update(extra_headers)
        if referer:
            headers["Referer"] = referer

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self._get_session(url).request(
                    method,
                    url,
                    headers=headers or None,
                    timeout=req_timeout,
                    allow_redirects=allow_redirects,
                    stream=stream,
                )
                if accept_304 and resp.status_code == 304:
                    return resp
                if resp.status_code == 429 and attempt < self.max_retries:
                    retry_after = resp.headers.get("Retry-After", "")
                    wait_s = min(float(retry_after), 15.0) if retry_after.isdigit() else min(2.5 * attempt, 10.0)
                    logger.warning("HTTP 429 from %s; waiting %.1fs before retry", url, wait_s)
                    try:
                        resp.close()
                    except Exception:
                        pass
                    time.sleep(wait_s)
                    continue
                if resp.status_code in (400, 401, 403, 404, 410):
                    resp.raise_for_status()
                resp.raise_for_status()
                return resp
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code in (400, 401, 403, 404, 410):
                    raise
                last_err = exc
                if attempt < self.max_retries:
                    backoff = min(1.0 * (2 ** (attempt - 1)), 5.0)
                    logger.warning(
                        "HTTP %s %s failed (attempt %d/%d): %s; retrying in %.1fs",
                        method,
                        url,
                        attempt,
                        self.max_retries,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = min(1.0 * (2 ** (attempt - 1)), 5.0)
                    logger.warning(
                        "HTTP %s %s failed (attempt %d/%d): %s; retrying in %.1fs",
                        method,
                        url,
                        attempt,
                        self.max_retries,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
        assert last_err is not None
        raise last_err
