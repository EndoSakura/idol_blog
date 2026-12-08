"""Fast, zero-dependency disk-cached thumbnail generator (Windows GDI+ with graceful fallback)."""
from __future__ import annotations

import hashlib
import logging
import sys
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MIN_RESIZE_BYTES = 55 * 1024  # Skip images already under 55 KB
_DEFAULT_MAX_WIDTH = 480
_DEFAULT_QUALITY = 80


class _GdiPlusResizer:
    """Thread-safe Windows GDI+ image resizer using ctypes (no Pillow required)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = False
        self._failed = False
        self._token: Any = None
        self._gdiplus: Any = None
        self._shlwapi: Any = None
        self._jpeg_clsid: Any = None
        self._quality_guid: Any = None
        self._EncoderParameters: Any = None
        self._STATSTG: Any = None
        self._ctypes: Any = None

    def _init(self) -> bool:
        if self._ready:
            return True
        if self._failed or sys.platform != "win32":
            return False
        with self._lock:
            if self._ready:
                return True
            if self._failed:
                return False
            try:
                import ctypes
                from ctypes import wintypes

                gdiplus = ctypes.windll.gdiplus
                shlwapi = ctypes.windll.shlwapi

                class GdiplusStartupInput(ctypes.Structure):
                    _fields_ = [
                        ("GdiplusVersion", ctypes.c_uint32),
                        ("DebugEventCallback", ctypes.c_void_p),
                        ("SuppressBackgroundCodecs", wintypes.BOOL),
                        ("SuppressExternalCodecs", wintypes.BOOL),
                    ]

                class GUID(ctypes.Structure):
                    _fields_ = [
                        ("Data1", ctypes.c_uint32),
                        ("Data2", ctypes.c_uint16),
                        ("Data3", ctypes.c_uint16),
                        ("Data4", ctypes.c_ubyte * 8),
                    ]

                class EncoderParameter(ctypes.Structure):
                    _fields_ = [
                        ("Guid", GUID),
                        ("NumberOfValues", ctypes.c_uint32),
                        ("Type", ctypes.c_uint32),
                        ("Value", ctypes.c_void_p),
                    ]

                class EncoderParameters(ctypes.Structure):
                    _fields_ = [
                        ("Count", ctypes.c_uint32),
                        ("Parameter", EncoderParameter * 1),
                    ]

                class STATSTG(ctypes.Structure):
                    _fields_ = [
                        ("pwcsName", ctypes.c_void_p),
                        ("type", ctypes.c_uint32),
                        ("cbSize", ctypes.c_uint64),
                        ("mtime", ctypes.c_uint64),
                        ("ctime", ctypes.c_uint64),
                        ("atime", ctypes.c_uint64),
                        ("grfMode", ctypes.c_uint32),
                        ("grfLocksSupported", ctypes.c_uint32),
                        ("clsid", GUID),
                        ("grfStateBits", ctypes.c_uint32),
                        ("reserved", ctypes.c_uint32),
                    ]

                shlwapi.SHCreateMemStream.restype = ctypes.c_void_p
                shlwapi.SHCreateMemStream.argtypes = [ctypes.c_void_p, ctypes.c_uint]
                gdiplus.GdiplusStartup.argtypes = [
                    ctypes.POINTER(ctypes.c_void_p),
                    ctypes.POINTER(GdiplusStartupInput),
                    ctypes.c_void_p,
                ]
                gdiplus.GdipLoadImageFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
                gdiplus.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
                gdiplus.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
                gdiplus.GdipCreateBitmapFromScan0.argtypes = [
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                ]
                gdiplus.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
                gdiplus.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
                gdiplus.GdipDrawImageRectI.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                ]
                gdiplus.GdipSaveImageToStream.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.POINTER(GUID),
                    ctypes.c_void_p,
                ]
                gdiplus.GdipDeleteGraphics.argtypes = [ctypes.c_void_p]
                gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]

                token = ctypes.c_void_p()
                si = GdiplusStartupInput(1, None, False, False)
                if gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None) != 0:
                    self._failed = True
                    return False

                self._token = token
                self._gdiplus = gdiplus
                self._shlwapi = shlwapi
                self._ctypes = ctypes
                self._jpeg_clsid = GUID(
                    0x557CF401, 0x1A04, 0x11D3, (ctypes.c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E)
                )
                self._quality_guid = GUID(
                    0x1D5BE4B5, 0xFA4A, 0x452D, (ctypes.c_ubyte * 8)(0x9C, 0xDD, 0x5D, 0xB3, 0x51, 0x05, 0xE7, 0xEB)
                )
                self._EncoderParameters = EncoderParameters
                self._STATSTG = STATSTG
                self._ready = True
                return True
            except Exception as exc:
                logger.debug("GDI+ init unavailable: %s", exc)
                self._failed = True
                return False

    @staticmethod
    def _release_stream(ctypes_mod: Any, stream: Any) -> None:
        if not stream:
            return
        try:
            vt = ctypes_mod.cast(stream, ctypes_mod.POINTER(ctypes_mod.POINTER(ctypes_mod.c_void_p))).contents
            rel_fn = ctypes_mod.WINFUNCTYPE(ctypes_mod.c_uint32, ctypes_mod.c_void_p)(vt[2])
            rel_fn(stream)
        except Exception:
            pass

    def resize_jpeg(self, raw: bytes, max_width: int = _DEFAULT_MAX_WIDTH, quality: int = _DEFAULT_QUALITY) -> bytes | None:
        if not self._init():
            return None
        ctypes = self._ctypes
        gdiplus = self._gdiplus
        shlwapi = self._shlwapi

        in_stream = None
        out_stream = None
        img = ctypes.c_void_p()
        thumb = ctypes.c_void_p()
        gfx = ctypes.c_void_p()
        try:
            buf = ctypes.create_string_buffer(raw)
            in_stream = shlwapi.SHCreateMemStream(buf, len(raw))
            if not in_stream:
                return None
            if gdiplus.GdipLoadImageFromStream(in_stream, ctypes.byref(img)) != 0 or not img.value:
                return None
            w, h = ctypes.c_uint(), ctypes.c_uint()
            gdiplus.GdipGetImageWidth(img, ctypes.byref(w))
            gdiplus.GdipGetImageHeight(img, ctypes.byref(h))
            if w.value <= max_width or w.value == 0 or h.value == 0:
                return None

            nw = max_width
            nh = max(1, int(round(h.value * (nw / w.value))))
            if gdiplus.GdipCreateBitmapFromScan0(nw, nh, 0, 0x26200A, None, ctypes.byref(thumb)) != 0 or not thumb.value:
                return None
            if gdiplus.GdipGetImageGraphicsContext(thumb, ctypes.byref(gfx)) != 0 or not gfx.value:
                return None
            gdiplus.GdipSetInterpolationMode(gfx, 7)  # HighQualityBicubic
            gdiplus.GdipDrawImageRectI(gfx, img, 0, 0, nw, nh)

            out_stream = shlwapi.SHCreateMemStream(None, 0)
            if not out_stream:
                return None
            q = ctypes.c_ulong(max(40, min(95, quality)))
            ep = self._EncoderParameters()
            ep.Count = 1
            ep.Parameter[0].Guid = self._quality_guid
            ep.Parameter[0].NumberOfValues = 1
            ep.Parameter[0].Type = 4
            ep.Parameter[0].Value = ctypes.addressof(q)
            if gdiplus.GdipSaveImageToStream(thumb, out_stream, ctypes.byref(self._jpeg_clsid), ctypes.byref(ep)) != 0:
                return None

            vt = ctypes.cast(out_stream, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            stat_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(self._STATSTG), ctypes.c_uint32)(vt[12])
            seek_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int64, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint64))(vt[5])
            read_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))(vt[3])

            stat = self._STATSTG()
            if stat_fn(out_stream, ctypes.byref(stat), 1) != 0 or stat.cbSize <= 0 or stat.cbSize >= len(raw):
                return None
            seek_fn(out_stream, 0, 0, None)
            out_buf = ctypes.create_string_buffer(stat.cbSize)
            read_cnt = ctypes.c_uint32()
            read_fn(out_stream, out_buf, stat.cbSize, ctypes.byref(read_cnt))
            res = out_buf.raw[: read_cnt.value]
            return res if res and len(res) < len(raw) else None
        except Exception as exc:
            logger.debug("GDI+ thumbnail resize failed: %s", exc)
            return None
        finally:
            if gfx.value:
                gdiplus.GdipDeleteGraphics(gfx)
            if thumb.value:
                gdiplus.GdipDisposeImage(thumb)
            if img.value:
                gdiplus.GdipDisposeImage(img)
            self._release_stream(ctypes, out_stream)
            self._release_stream(ctypes, in_stream)


_RESIZER = _GdiPlusResizer()


class ThumbnailCache:
    """Disk-backed thumbnail cache with single-flight coalescing."""

    def __init__(self, cache_dir: Path) -> None:
        self.dir = cache_dir / "thumbs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._inflight_lock = threading.Lock()
        self._inflight: dict[str, threading.Event] = {}

    def get_or_create_for_file(
        self,
        src_path: Path,
        max_width: int = _DEFAULT_MAX_WIDTH,
        quality: int = _DEFAULT_QUALITY,
    ) -> tuple[bytes, str] | None:
        try:
            st = src_path.stat()
        except OSError:
            return None
        if st.st_size < _MIN_RESIZE_BYTES:
            return None
        key_src = f"file:{src_path.resolve()}:{st.st_mtime_ns}:{st.st_size}:{max_width}:{quality}"
        return self._get_or_create(key_src, lambda: src_path.read_bytes(), max_width, quality)

    def get_or_create_for_bytes(
        self,
        cache_id: str,
        data: bytes,
        max_width: int = _DEFAULT_MAX_WIDTH,
        quality: int = _DEFAULT_QUALITY,
    ) -> tuple[bytes, str] | None:
        if len(data) < _MIN_RESIZE_BYTES:
            return None
        key_src = f"bytes:{cache_id}:{len(data)}:{max_width}:{quality}"
        return self._get_or_create(key_src, lambda: data, max_width, quality)

    def _get_or_create(
        self,
        key_src: str,
        loader: Any,
        max_width: int,
        quality: int,
    ) -> tuple[bytes, str] | None:
        digest = hashlib.sha1(key_src.encode("utf-8", errors="ignore")).hexdigest()
        thumb_path = self.dir / f"{digest}.jpg"
        miss_marker = self.dir / f"{digest}.skip"

        if thumb_path.exists():
            try:
                return thumb_path.read_bytes(), "image/jpeg"
            except OSError:
                pass
        if miss_marker.exists():
            return None

        with self._inflight_lock:
            ev = self._inflight.get(digest)
            is_owner = ev is None
            if is_owner:
                ev = threading.Event()
                self._inflight[digest] = ev

        if not is_owner:
            ev.wait(timeout=10.0)
            if thumb_path.exists():
                try:
                    return thumb_path.read_bytes(), "image/jpeg"
                except OSError:
                    pass
            return None

        try:
            raw = loader()
            if not raw or len(raw) < _MIN_RESIZE_BYTES:
                return None
            # Skip GIF animations / SVG / WebP (let browser decode native WebP/GIF)
            if raw[:6] in (b"GIF87a", b"GIF89a") or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
                miss_marker.touch(exist_ok=True)
                return None
            resized = _RESIZER.resize_jpeg(raw, max_width=max_width, quality=quality)
            if not resized:
                miss_marker.touch(exist_ok=True)
                return None
            tmp = self.dir / f".{digest}.{threading.get_ident()}.tmp"
            tmp.write_bytes(resized)
            tmp.replace(thumb_path)
            return resized, "image/jpeg"
        except Exception as exc:
            logger.debug("Thumbnail generation failed: %s", exc)
            return None
        finally:
            with self._inflight_lock:
                self._inflight.pop(digest, None)
            ev.set()
