"""Tests for system proxy → env conversion (no network)."""
from __future__ import annotations

import urllib.request

from core import net


_KEYS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")


def _clear(monkeypatch):
    for k in _KEYS:
        monkeypatch.delenv(k, raising=False)


def test_existing_env_proxy_is_respected(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://127.0.0.1:7890"})
    assert net.apply_system_proxy() is None
    assert net.os.environ["HTTPS_PROXY"] == "http://127.0.0.1:9999"


def test_windows_like_proxy_is_copied_to_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
    display = net.apply_system_proxy()
    assert display == "http://127.0.0.1:7890"
    assert net.os.environ["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert net.os.environ["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert "localhost" in net.os.environ["NO_PROXY"]
    assert "127.0.0.1" in net.os.environ["NO_PROXY"]


def test_no_proxy_means_no_change(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    assert net.apply_system_proxy() is None
    assert "HTTPS_PROXY" not in net.os.environ


def test_display_hides_credentials():
    assert net._display_proxy("http://user:secret@127.0.0.1:7890") == "http://127.0.0.1:7890"
