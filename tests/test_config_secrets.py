"""Atomic writes, API-key separation and legacy migration tests."""
from __future__ import annotations
import json

import core.config as cfg


def test_atomic_write_is_valid_and_cleans_temp_files(tmp_path):
    path = tmp_path / "x.json"
    cfg.write_json_atomic(path, {"你好": "世界"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"你好": "世界"}
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_keeps_old_file_if_replace_fails(tmp_path, monkeypatch):
    path = tmp_path / "x.json"
    cfg.write_json_atomic(path, {"a": 1})
    def broken_replace(*args, **kwargs):
        raise OSError("simulated replace failure")
    monkeypatch.setattr(cfg.os, "replace", broken_replace)
    try:
        cfg.write_json_atomic(path, {"a": 2})
    except OSError:
        pass
    else:
        raise AssertionError("expected the simulated failure")
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    assert list(tmp_path.iterdir()) == [path], "temp file should be cleaned up"


def test_api_key_precedence_env_over_secret_over_legacy(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets.json"
    monkeypatch.setattr(cfg, "SECRETS_PATH", str(secrets))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert cfg.load_api_key({"deepseek_api_key": "sk-legacy"}) == "sk-legacy"
    cfg.write_json_atomic(secrets, {"deepseek_api_key": "sk-secret"})
    assert cfg.load_api_key({"deepseek_api_key": "sk-legacy"}) == "sk-secret"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    assert cfg.load_api_key({"deepseek_api_key": "sk-legacy"}) == "sk-env"


def test_migrate_legacy_api_key_moves_secret_and_scrubs_config(tmp_path, monkeypatch):
    conf = tmp_path / "config.json"
    secrets = tmp_path / "secrets.json"
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(conf))
    monkeypatch.setattr(cfg, "SECRETS_PATH", str(secrets))
    cfg.write_json_atomic(conf, {"whisper_model": "tiny", "deepseek_api_key": "sk-legacy"})
    assert cfg.migrate_legacy_api_key() is True
    conf_data = json.loads(conf.read_text(encoding="utf-8"))
    sec_data = json.loads(secrets.read_text(encoding="utf-8"))
    assert "deepseek_api_key" not in conf_data
    assert conf_data["whisper_model"] == "tiny"
    assert sec_data["deepseek_api_key"] == "sk-legacy"
    assert cfg.migrate_legacy_api_key() is False


def test_save_api_key_goes_to_secrets_only(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets.json"
    conf = tmp_path / "config.json"
    monkeypatch.setattr(cfg, "SECRETS_PATH", str(secrets))
    monkeypatch.setattr(cfg, "CONFIG_PATH", str(conf))
    cfg.save_api_key("  sk-dedicated  ")
    assert json.loads(secrets.read_text(encoding="utf-8"))["deepseek_api_key"] == "sk-dedicated"
    assert not conf.exists()
