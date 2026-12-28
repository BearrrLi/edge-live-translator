"""Same-language direct passthrough / model proofreading + expanded language list."""
from __future__ import annotations

import types

import main as desktop_main
import telemetry

from core.languages import (
    LANGUAGE_CHOICES,
    SOURCE_LANGUAGE_CHARS,
    SOURCE_LANGUAGE_ORDER,
    is_same_language,
)
from core.text import is_valid_proofread


def make_config(**overrides):
    cfg = types.SimpleNamespace(
        target_language="简体中文",
        translator="deepseek",
        api_key="sk-test-not-real",
        api_base="https://api.deepseek.com",
        qwen_base_url="http://127.0.0.1:11434/v1",
        qwen_model="dummy",
        deepseek_model="dummy",
        scene_prompt="场景",
        languages=["zh"],
        same_language_mode="direct",
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_source_language_list_is_expanded_with_single_char_buttons():
    for code in ("zh", "en", "ja", "ko", "fr", "de", "es", "ru", "it", "pt", "ar", "th", "vi"):
        assert code in SOURCE_LANGUAGE_ORDER
    assert len(SOURCE_LANGUAGE_ORDER) >= 20
    assert LANGUAGE_CHOICES[0] == ("auto", "自")
    assert all(len(label) == 1 for _code, label in LANGUAGE_CHOICES)
    assert len({label for _code, label in LANGUAGE_CHOICES}) == len(LANGUAGE_CHOICES)
    assert all(SOURCE_LANGUAGE_CHARS[code] == label for code, label in LANGUAGE_CHOICES[1:])
    # normalize_source_languages keeps the canonical order.
    from core.languages import normalize_source_languages
    assert normalize_source_languages(["fr", "zh", "de"]) == ["zh", "fr", "de"]


def test_is_same_language_covers_targets_we_offer():
    assert is_same_language("zh", "简体中文") and is_same_language("zh", "繁體中文")
    assert is_same_language("en", "English")
    assert is_same_language("ja", "日本語") and is_same_language("ko", "한국어")
    assert not is_same_language("fr", "English")
    assert not is_same_language(None, "简体中文")


def test_is_valid_proofread_allows_unchanged_text_and_rejects_bad_output():
    assert is_valid_proofread("你好世界", "你好世界", "简体中文") is True
    assert is_valid_proofread("你好，世界。", "你好世界", "简体中文") is True
    assert is_valid_proofread("hello", "hello", "English") is True
    assert is_valid_proofread("", "你好", "简体中文") is False
    assert is_valid_proofread("こんにちは", "你好", "简体中文") is False
    assert is_valid_proofread("目标语言是中文，无需翻译", "你好", "简体中文") is False
    assert is_valid_proofread("你" * 300, "你", "简体中文") is False


def test_direct_mode_skips_model_for_same_language(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_main, "METRICS", telemetry.Telemetry("t", log_path=str(tmp_path / "m.jsonl")))
    tr = desktop_main.SyncTranslator(make_config(same_language_mode="direct"))
    calls = []
    tr._complete = lambda *a, **k: calls.append(1) or "不应调用"
    assert tr.translate("你好，世界", context=[], source_language="zh") == "你好，世界"
    tr2 = desktop_main.SyncTranslator(make_config(target_language="English", languages=["en"]))
    tr2._complete = lambda *a, **k: calls.append(2) or "changed"
    assert tr2.translate("Hello world", context=[], source_language="en") == "Hello world"
    assert calls == []


def test_proofread_mode_sends_proofread_prompt_and_accepts_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_main, "METRICS", telemetry.Telemetry("t", log_path=str(tmp_path / "m.jsonl")))
    tr = desktop_main.SyncTranslator(make_config(same_language_mode="proofread"))
    seen = []
    def fake_complete(client, model, messages, on_partial):
        seen.append(messages)
        return "你好，世界。"
    tr._complete = fake_complete
    assert tr.translate("你好世界", context=[], source_language="zh") == "你好，世界。"
    assert len(seen) == 1
    assert "proofreader" in seen[0][0]["content"] and seen[0][0]["role"] == "system"
    # Unchanged proofread output is valid and should not be retried.
    seen.clear()
    tr._complete = lambda client, model, messages, on_partial: seen.append(messages) or "你好世界"
    assert tr.translate("你好世界", context=[], source_language="zh") == "你好世界"
    assert len(seen) == 1


def test_proofread_mode_applies_to_english_same_language(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_main, "METRICS", telemetry.Telemetry("t", log_path=str(tmp_path / "m.jsonl")))
    cfg = make_config(target_language="English", languages=["en"], same_language_mode="proofread")
    tr = desktop_main.SyncTranslator(cfg)
    tr._complete = lambda *a, **k: "Hello, world."
    assert tr.translate("hello world", context=[], source_language="en") == "Hello, world."


def test_overlay_same_language_mode_and_new_language_setter():
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.same_language_mode = "direct"
    ov._panel = None
    ov.languages = []
    ov.on_settings_change = lambda key, value: changes.append((key, value))
    changes = []
    ov.set_same_language_mode("proofread")
    assert ov.same_language_mode == "proofread"
    assert changes[-1] == ("same_language_mode", "proofread")
    ov.set_same_language_mode("proofread")  # no duplicate callback
    assert len(changes) == 1
    ov.toggle_language("fr")
    assert ov.languages == ["fr"]
    ov.toggle_language("zh")
    assert ov.languages == ["zh", "fr"]
    ov.toggle_language("auto")
    assert ov.languages == []
    ov.toggle_language("zz")
    assert ov.languages == []


def test_overlay_level_mapping_makes_ball_grow_with_audio_and_fall_on_silence():
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov._level_target = 0.0
    ov._level_updated_at = 0.0
    ov.set_level(0.0)
    assert ov._level_target == 0.0
    ov.set_level(0.04)
    mid = ov._level_target
    assert 0.45 < mid < 0.8
    ov.set_level(0.20)
    assert ov._level_target == 1.0
    assert ov._level_target > mid > 0.0


def test_overlay_effective_radius_morphs_to_circle_when_collapsing():
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.width = 80
    ov.height = 80
    ov.radius = 20
    ov.frame_style = "rounded"
    ov._anim_collapse = 0.0
    assert ov._effective_radius() == 20
    ov._anim_collapse = 0.5
    assert ov._effective_radius() == 30
    ov._anim_collapse = 1.0
    assert ov._effective_radius() == 40  # circle: min(w, h) // 2
    ov.frame_style = "borderless"
    ov._anim_collapse = 0.0
    assert ov._effective_radius() == 0


def test_ball_dot_is_hidden_without_volume_and_grows_with_level():
    import overlay
    ov = object.__new__(overlay.SubtitleOverlay)
    ov.scale = 1.25
    ov._level_value = 0.0
    assert ov._ball_dot_radius() == 0.0  # no volume -> no centre dot
    ov._level_value = overlay.BALL_VOLUME_DOT_MIN_LEVEL * 0.5
    assert ov._ball_dot_radius() == 0.0
    ov._level_value = 0.5
    mid = ov._ball_dot_radius()
    ov._level_value = 1.0
    high = ov._ball_dot_radius()
    assert 0.0 < mid < high
    assert high <= overlay.BALL_VOLUME_MAX * ov.scale + 1e-6
    # New ball is about one third smaller than the original 64-unit one.
    assert overlay.BALL_DIAMETER <= 44


def test_expanded_geometry_is_centred_on_dragged_ball():
    from types import SimpleNamespace
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.scale = 1.25
    ov.min_width = 350
    ov.min_height = 100
    ov._expanded_geom = (485, 968, 1695, 249)
    ov.root = SimpleNamespace(winfo_screenwidth=lambda: 2560, winfo_screenheight=lambda: 1440)
    ov.width = ov.height = 54
    ov.x, ov.y = 973, 573  # ball centre 1000, 600
    g = ov._expanded_geometry_for_ball()
    assert g[2:] == (1695, 249)
    assert g[0] + g[2] // 2 == 1000
    assert g[1] + g[3] // 2 == 600
    # Dragged to a screen edge: the expanded box stays on screen.
    ov.x, ov.y = 0, 0
    g = ov._expanded_geometry_for_ball()
    assert g[0] == 0 and g[1] == 0
    assert g[2:] == (1695, 249)


def test_ball_volume_dynamics_are_more_sensitive():
    import overlay
    ov = object.__new__(overlay.SubtitleOverlay)
    ov.scale = 1.25
    ov._level_value = 0.0
    ov._level_target = 0.0
    ov._level_updated_at = 0.0
    # Ordinary speech now sweeps most of the dot instead of sitting mid-range.
    ov.set_level(0.04)
    assert ov._level_target >= 0.70
    # Attack reacts within the first 60fps frame (old factor was 0.45).
    ov._level_value = 0.0
    first = ov._advance_level()
    assert first >= 0.60
    # Release falls much faster too, while still smooth (old factor 0.12).
    ov._level_value = 1.0
    ov._level_target = 0.0
    assert ov._advance_level() <= 0.70
    # Three quick frames at most of the way to target: visibly responsive.
    ov._level_value = 0.0
    ov._level_target = 0.8
    for _ in range(3):
        ov._level_value = ov._advance_level()
    assert ov._level_value >= 0.79
    # The dot range itself was widened a little for more visible travel.
    ov._level_value = 0.80
    assert ov._ball_dot_radius() > 12.0
