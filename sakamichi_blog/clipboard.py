"""Cross-platform clipboard helper for copying multiple local image files at once.

- Windows: native CF_HDROP (matches Ctrl+C in Explorer; Ctrl+V in QQ / WeChat / TIM pastes ALL images).
- macOS: AppleScript POSIX file clipboard support.
- Linux / other: graceful hint to use ZIP download or folder open.
"""
from __future__ import annotations

import ctypes
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

CF_HDROP = 15
GHND = 0x0042  # GMEM_MOVEABLE | GMEM_ZEROINIT


def _build_dropfiles_bytes(paths: list[str]) -> bytes:
    """Build a Win32 DROPFILES struct (fWide=1) followed by double-NUL-terminated UTF-16LE paths."""
    # typedef struct _DROPFILES { DWORD pFiles; POINT pt; BOOL fNC; BOOL fWide; } DROPFILES; (20 bytes)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    body = ("\0".join(paths) + "\0\0").encode("utf-16le")
    return header + body


def _copy_files_macos(resolved: list[str]) -> tuple[bool, str, list[str]]:
    if not shutil.which("osascript"):
        return False, "当前 macOS 环境缺少 osascript，请改用「打包 ZIP」或打开文件夹发送", resolved
    # AppleScript sets clipboard to POSIX file (or list of POSIX files)
    def _as_escape(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    items = [f'(POSIX file "{_as_escape(p)}")' for p in resolved]
    expr = items[0] if len(items) == 1 else "{" + ", ".join(items) + "}"
    script = f"set the clipboard to {expr}"
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=8)
        if proc.returncode == 0:
            return True, f"已复制 {len(resolved)} 张原图到剪贴板，去 QQ / 微信按 Command+V 即可发送", resolved
        return False, f"macOS 剪贴板写入失败: {(proc.stderr or '').strip()}", resolved
    except Exception as exc:
        return False, f"macOS 剪贴板写入失败: {exc}", resolved


def copy_files_to_clipboard(paths: Iterable[Path | str]) -> tuple[bool, str, list[str]]:
    """
    Place one or more existing local files onto the system clipboard.

    Returns (ok, message, copied_paths).
    """
    resolved: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        p = Path(raw).resolve()
        if not p.exists() or not p.is_file():
            continue
        s = str(p)
        key = s.lower()
        if key not in seen:
            seen.add(key)
            resolved.append(s)

    if not resolved:
        return False, "没有可复制的本地图片文件", []

    if sys.platform == "darwin":
        return _copy_files_macos(resolved)

    if sys.platform != "win32":
        return False, "系统多图文件剪贴板复制目前支持 Windows 与 macOS（Linux 端请使用分享或打包 ZIP）", resolved

    payload = _build_dropfiles_bytes(resolved)

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int

    opened = False
    for _ in range(6):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.03)
    if not opened:
        return False, "系统剪贴板正被其他程序占用，请稍后重试", resolved

    h_mem = None
    transferred = False
    try:
        if not user32.EmptyClipboard():
            return False, "清空系统剪贴板失败", resolved

        h_mem = kernel32.GlobalAlloc(GHND, len(payload))
        if not h_mem:
            return False, "分配剪贴板内存失败", resolved

        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            return False, "锁定剪贴板内存失败", resolved
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(h_mem)

        if not user32.SetClipboardData(CF_HDROP, h_mem):
            return False, "写入剪贴板数据失败", resolved
        # Ownership of h_mem transfers to the OS once SetClipboardData succeeds
        transferred = True
        return True, f"已复制 {len(resolved)} 张原图到剪贴板，去 QQ 按 Ctrl+V 即可一次发送", resolved
    finally:
        if h_mem and not transferred:
            kernel32.GlobalFree(h_mem)
        user32.CloseClipboard()
