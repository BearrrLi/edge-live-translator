"""Browser Translator now uses core validation/retry and accepts snapshot context."""
from __future__ import annotations
import asyncio
import types

import server


def make_translator(*replies):
    config = types.SimpleNamespace(
        target_language="简体中文",
        translator="deepseek",
        deepseek_model="dummy",
        qwen_model="dummy",
        api_key="sk-test-not-a-real-key",
        api_base="https://api.deepseek.com",
        qwen_base_url="http://127.0.0.1:11434/v1",
        scene_prompt="",
    )
    translator = server.Translator(config)
    seen = []
    async def fake_complete(client, model, messages):
        seen.append(messages)
        i = len(seen) - 1
        return replies[i] if i < len(replies) else ""
    translator._complete = fake_complete
    return translator, seen


def test_invalid_first_answer_triggers_shared_retry_and_snapshot_is_not_mutated():
    translator, seen = make_translator("こんにちは世界", "你好世界")
    snapshot = [("a", "甲"), ("b", "乙")]
    result = asyncio.run(translator.translate("こんにちは世界", "deepseek", snapshot))
    assert result == "你好世界"
    assert len(seen) == 2
    assert "把下面这句话翻译成简体中文" in seen[1][-1]["content"]
    assert snapshot == [("a", "甲"), ("b", "乙")], "snapshot is owned by the caller"


def test_still_invalid_after_retry_returns_none_and_keeps_source():
    translator, seen = make_translator("no Chinese here", "still no Chinese")
    assert asyncio.run(translator.translate("こんにちは", "deepseek", [])) is None
    assert len(seen) == 2


def test_server_translation_is_simplified_via_shared_opencc():
    translator, seen = make_translator("繁體中文測試")
    result = asyncio.run(translator.translate("テスト", "deepseek", []))
    assert result == "繁体中文测试"
    assert len(seen) == 1


def test_chinese_source_passthrough_is_simplified():
    translator, seen = make_translator()
    assert asyncio.run(translator.translate("繁體中文", "deepseek", [])) == "繁体中文"
    assert seen == []


def test_browser_hy_mt_uses_one_official_user_prompt():
    translator, seen = make_translator('你好')
    translator.config.translator = 'qwen'
    translator.config.qwen_model = 'hy-mt1.5-1.8b'
    result = asyncio.run(translator.translate('こんにちは', 'qwen', []))
    assert result == '你好'
    assert len(seen) == 1 and len(seen[0]) == 1
    assert seen[0][0]['role'] == 'user'
    assert '将以下文本翻译为简体中文' in seen[0][0]['content']


def test_server_complete_disables_deepseek_thinking_only_for_deepseek():
    from types import SimpleNamespace
    translator = object.__new__(server.Translator)
    calls = []
    class Completions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='你好'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    assert asyncio.run(translator._complete(client, 'deepseek-flash', [])) == '你好'
    assert calls[-1]['extra_body'] == {'thinking': {'type': 'disabled'}}
    assert asyncio.run(translator._complete(client, 'hy-mt1.5-1.8b', [])) == '你好'
    assert calls[-1]['extra_body'] is None


def test_browser_chinese_only_source_skips_translation_without_han_letters():
    translator, seen = make_translator('你好')
    assert asyncio.run(translator.translate('12345', 'deepseek', [], source_language='zh')) == '12345'
    assert seen == []
    # Auto / multiple selected sources must not be treated as Chinese-only.
    assert asyncio.run(translator.translate('12345', 'deepseek', [], source_language=None)) == '你好'
    assert len(seen) == 1
