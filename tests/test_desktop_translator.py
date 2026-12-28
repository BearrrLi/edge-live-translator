"""Desktop SyncTranslator uses the shared validation/retry path."""
from __future__ import annotations
import types
from pathlib import Path

import main, telemetry


def make_config():
    return types.SimpleNamespace(
        target_language="简体中文",
        translator="deepseek",
        api_key="sk-test-not-real",
        api_base="https://api.deepseek.com",
        qwen_base_url="http://127.0.0.1:11434/v1",
        qwen_model="dummy",
        deepseek_model="dummy",
        scene_prompt="场景提示",
    )


def test_desktop_translator_retry_and_snapshot_context(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "METRICS", telemetry.Telemetry("t", log_path=str(tmp_path / "m.jsonl")))
    monkeypatch.setattr(main, "TRANSLATION_RETRY_DELAY_S", 0)
    tr = main.SyncTranslator(make_config())
    seen = []
    def fake_complete(client, model, messages, on_partial):
        seen.append(messages)
        if len(seen) == 1:
            return "こんにちは"  # invalid: source echoed/kana in Chinese output
        return "你好"
    tr._complete = fake_complete
    snapshot = [("a", "甲")]
    result = tr.translate("こんにちは", context=snapshot)
    assert result == "你好"
    assert len(seen) == 2
    assert "把下面这句话翻译成简体中文" in seen[1][-1]["content"]
    assert snapshot == [("a", "甲")]
    assert main.METRICS._counters.get("translation_retry_ok") == 1


def test_desktop_translator_simplifies_only_simplified_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "METRICS", telemetry.Telemetry("t", log_path=str(tmp_path / "m.jsonl")))
    tr = main.SyncTranslator(make_config())
    tr._complete = lambda *args: "繁體中文測試"
    assert tr.translate("テスト", context=[]) == "繁體中文測試"  # raw; localize happens at display
    assert main.localize_output("繁體中文測試", "简体中文") == "繁体中文测试"


def test_desktop_hy_mt_uses_one_official_user_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'METRICS', telemetry.Telemetry('t', log_path=str(tmp_path / 'm.jsonl')))
    cfg = make_config()
    cfg.translator = 'qwen'
    cfg.qwen_model = 'hy-mt1.5-1.8b'
    tr = main.SyncTranslator(cfg)
    seen = []
    def fake_complete(client, model, messages, on_partial):
        seen.append(messages)
        return '你好'
    tr._complete = fake_complete
    assert tr.translate('こんにちは', context=[]) == '你好'
    assert len(seen) == 1 and len(seen[0]) == 1
    assert seen[0][0]['role'] == 'user'
    assert '将以下文本翻译为简体中文' in seen[0][0]['content']
    assert 'You are a live-subtitle translator' not in seen[0][0]['content']
    assert '场景要求' not in seen[0][0]['content']


def test_desktop_complete_disables_deepseek_thinking_only_for_deepseek():
    from types import SimpleNamespace
    tr = object.__new__(main.SyncTranslator)
    calls = []
    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='你好'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    assert tr._complete(client, 'deepseek-flash', [], None) == '你好'
    assert calls[-1]['extra_body'] == {'thinking': {'type': 'disabled'}}
    assert tr._complete(client, 'hy-mt1.5-1.8b', [], None) == '你好'
    assert calls[-1]['extra_body'] is None


def test_desktop_complete_stream_also_disables_deepseek_thinking():
    from types import SimpleNamespace
    tr = object.__new__(main.SyncTranslator)
    calls = []
    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='你'))])])
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    got = []
    assert tr._complete(client, 'deepseek-flash', [], got.append) == '你'
    assert got == ['你']
    assert calls[-1]['stream'] is True
    assert calls[-1]['extra_body'] == {'thinking': {'type': 'disabled'}}


def test_desktop_chinese_only_source_skips_translation_without_han_letters(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'METRICS', telemetry.Telemetry('t', log_path=str(tmp_path / 'm.jsonl')))
    cfg = make_config()
    cfg.languages = ['zh']
    tr = main.SyncTranslator(cfg)
    called = []
    def fake_complete(client, model, messages, on_partial):
        called.append(messages)
        return '你好'
    tr._complete = fake_complete
    assert tr.translate('12345', context=[]) == '12345'
    assert called == [], 'Chinese-only source must not call the translation engine'
    # With multiple source languages it is not Chinese-only, so 12345 still goes to translation.
    cfg.languages = ['zh', 'ja']
    assert tr.translate('12345', context=[]) == '你好'
    assert len(called) == 1

def test_engine_display_name_shows_hunyuan_not_stale_qwen_key():
    local = main.engine_display_name("qwen", "hy-mt1.5-1.8b")
    assert local == "本地模型（混元 HY-MT1.5-1.8B）"
    assert "qwen" not in local.lower()
    assert main.engine_display_name("qwen", "qwen2.5:3b") == "本地模型（qwen2.5:3b）"
    assert main.engine_display_name("deepseek", "hy-mt1.5-1.8b") == "DeepSeek"
    assert main.engine_display_name("", "hy-mt1.5-1.8b") == "DeepSeek"