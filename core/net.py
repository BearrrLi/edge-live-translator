"""System-proxy helpers for Windows VPN / proxy users."""

from __future__ import annotations

import os
import urllib.request
from urllib.parse import urlsplit


_PROXY_ENV_KEYS = (
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
)
_LOCAL_NO_PROXY = "localhost,127.0.0.1,::1"


def _display_proxy(url: str) -> str:
    try:
        raw = url if "://" in url else "http://" + url
        parts = urlsplit(raw)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return f"{parts.scheme}://{host}"
    except Exception:
        return "(system proxy)"


def apply_system_proxy() -> str | None:
    """Copy a Windows system/registry proxy into environment variables.

    httpx/httpx2/OpenAI read *_PROXY env vars (not WinINET directly).  A VPN
    client normally enables the per-user system proxy (ProxyEnable +
    ProxyServer) or uses TUN mode.  The former is read by
    urllib.request.getproxies(); we copy it to env before the clients are
    constructed.  Existing explicit env proxies are respected untouched.
    Returns a credential-free display string for logging, or None.
    """
    if any(os.environ.get(key) for key in _PROXY_ENV_KEYS):
        return None
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return None
    http = (proxies.get("http") or "").strip()
    https = (proxies.get("https") or "").strip()
    if not http and not https:
        return None
    if not https:
        https = http
    if not http:
        http = https
    for key in ("HTTP_PROXY", "http_proxy"):
        os.environ.setdefault(key, http)
    for key in ("HTTPS_PROXY", "https_proxy"):
        os.environ.setdefault(key, https)
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    parts = [item.strip() for item in no_proxy.split(",") if item.strip()]
    for item in _LOCAL_NO_PROXY.split(","):
        if item not in parts:
            parts.append(item)
    merged = ",".join(parts)
    os.environ.setdefault("NO_PROXY", merged)
    os.environ.setdefault("no_proxy", merged)
    return _display_proxy(https)
