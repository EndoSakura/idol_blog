"""Network utilities: detect local LAN IPv4 addresses and generate inline SVG QR codes."""
from __future__ import annotations

import io
import socket


def get_lan_ips() -> list[str]:
    """Return usable private LAN IPv4 addresses for phone access on the same Wi-Fi."""
    candidates: list[str] = []

    # 1. Primary outbound interface detection (most reliable for active Wi-Fi/Ethernet)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        sock.connect(("223.5.5.5", 80))
        primary = sock.getsockname()[0]
        sock.close()
        if primary and not primary.startswith("127."):
            candidates.append(primary)
    except Exception:
        pass

    # 2. All local hostname IPv4 addresses
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in candidates:
                candidates.append(ip)
    except Exception:
        pass

    # Prioritize common home/office LAN ranges (192.168.*, 10.*, 172.16-31.*)
    def _rank(ip: str) -> tuple[int, str]:
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if ip.startswith("172."):
            return (2, ip)
        return (3, ip)

    if len(candidates) > 1:
        first = candidates[0]
        rest = sorted(candidates[1:], key=_rank)
        return [first, *rest]
    return candidates


def build_access_urls(host: str, port: int) -> dict:
    local_url = f"http://127.0.0.1:{port}"
    lan_ips = get_lan_ips() if host in ("0.0.0.0", "::", "") else ([host] if host != "127.0.0.1" else [])
    lan_urls = [f"http://{ip}:{port}" for ip in lan_ips]
    return {
        "local_url": local_url,
        "lan_urls": lan_urls,
        "primary_lan_url": lan_urls[0] if lan_urls else local_url,
    }


def make_qr_svg(text: str) -> str:
    """Generate a crisp inline SVG QR code (uses pyqrcode if installed)."""
    try:
        import pyqrcode  # type: ignore

        qr = pyqrcode.create(text, error="M")
        buf = io.BytesIO()
        qr.svg(buf, scale=5, background="#ffffff", module_color="#111827", quiet_zone=2, xmldecl=False)
        return buf.getvalue().decode("utf-8")
    except Exception:
        return ""
