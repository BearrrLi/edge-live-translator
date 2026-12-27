"""Prompt/scene tests and a regression guard for the single shared core."""
from __future__ import annotations
import core.text as core_text
from core.prompts import (
    TRANSLATION_SCENES,
    build_system_prompt,
    retry_user_prompt,
)


def test_scene_presets_exist():
    assert set(TRANSLATION_SCENES) == {"general", "politics", "vtuber", "game"}
    assert all(spec["label"] and spec["prompt"] for spec in TRANSLATION_SCENES.values())


def test_build_prompt_appends_scene_and_target_notes():
    p = build_system_prompt("简体中文", TRANSLATION_SCENES["game"]["prompt"])
    assert "简体中文" in p
    assert "Simplified Chinese" in p
    assert "场景要求" in p and "游戏直播" in p
    hant = build_system_prompt("繁體中文")
    assert "Simplified Chinese" not in hant
    assert "繁體中文" in hant
    english = build_system_prompt("English")
    assert "Simplified Chinese" not in english
    assert "English" in english


def test_retry_prompt_uses_resolved_target_label():
    msg = retry_user_prompt("zh-Hans", "こんにちは")
    assert "简体中文" in msg and "こんにちは" in msg
    assert "直接输出译文" in msg


def test_both_backends_reuse_the_same_text_functions():
    import main, server
    assert main._is_valid_translation is core_text.is_valid_translation
    assert main._looks_like_hallucination is core_text.looks_like_hallucination
    assert main._find_runaway_repetition is core_text.find_runaway_repetition
    assert server.to_simplified is core_text.to_simplified
    assert server.is_valid_translation is core_text.is_valid_translation
    assert server.looks_like_hallucination is core_text.looks_like_hallucination


def test_native_translation_template_detection_and_prompt():
    from core.prompts import (
        build_native_translation_prompt,
        uses_native_translation_template,
    )
    assert uses_native_translation_template('hy-mt1.5-1.8b') is True
    assert uses_native_translation_template('qwen2.5:3b') is False
    prompt = build_native_translation_prompt('简体中文', 'こんにちは')
    assert prompt.startswith('将以下文本翻译为简体中文')
    assert prompt.endswith('こんにちは')
    assert 'You are a live-subtitle translator' not in prompt
    withctx = build_native_translation_prompt('简体中文', '次の文', [('前の文', '上一句')])
    assert '前の文' in withctx and '上一句' in withctx and withctx.endswith('次の文')
    assert '参考上面的信息' in withctx


def test_specialised_local_model_locks_scene_prompt_controls():
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.engine = 'qwen'
    ov.local_model = 'hy-mt1.5-1.8b'
    ov.scene = 'general'
    ov.scene_prompts = {'general': '旧提示词', 'game': '游戏提示词'}
    ov.on_settings_change = lambda *_a: None
    ov._panel = None
    assert ov.uses_model_prompt_template() is True
    ov.set_scene('game')
    ov.set_scene_prompt('新提示词')
    assert ov.scene == 'general'
    assert ov.scene_prompts['general'] == '旧提示词'
    # The same overlay is editable again when a general local model is selected.
    ov.local_model = 'qwen2.5:3b'
    assert ov.uses_model_prompt_template() is False
    ov.set_scene('game')
    assert ov.scene == 'game'
    ov.set_scene_prompt('新提示词')
    assert ov.scene_prompts['game'] == '新提示词'

