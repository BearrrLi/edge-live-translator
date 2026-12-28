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
    import overlay
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov._collapsed = True
    ov._animating = False
    ov._level_target = 0.0
    ov._level_updated_at = 0.0
    ov.set_level(0.0)
    assert ov._level_target == 0.0
    # dB ceiling -22: 0.04 stays mid-range, 0.07 is high, 0.08 reaches the top.
    ov.set_level(0.04)
    mid = ov._level_target
    assert 0.55 < mid < 0.72
    ov.set_level(0.07)
    high = ov._level_target
    assert 0.88 < high < 1.0
    ov.set_level(0.08)
    louder = ov._level_target
    assert louder == 1.0
    assert louder > high > mid
    # At that target the white dot really reaches its maximum diameter.
    ov.scale = 1.25
    ov._level_value = louder
    assert abs(ov._ball_dot_radius() - overlay.BALL_VOLUME_MAX * 1.25) < 1e-6
    ov.set_level(0.20)
    assert ov._level_target == 1.0
    ov.set_level(0.0)
    assert ov._level_target == 0.0

def test_loud_speech_reaches_full_ball_dot_with_softened_spring():
    import overlay
    ov = object.__new__(overlay.SubtitleOverlay)
    ov.scale = 1.25
    ov._collapsed = True
    ov._animating = False
    ov._level_value = 0.0
    ov._level_target = 0.0
    ov._level_velocity = 0.0
    ov._level_updated_at = 0.0
    # RMS 0.08 is full scale now; 18 frames (0.3s) of a loud syllable should
    # visibly reach the ball's maximum dot instead of stalling short.
    ov.set_level(0.08)
    assert ov._level_target == 1.0
    for _ in range(18):
        ov._level_value = ov._advance_level()
    assert ov._level_value >= 0.99
    assert ov._ball_dot_radius() >= overlay.BALL_VOLUME_MAX * 1.25 * 0.995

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


def test_ball_volume_dynamics_use_a_smooth_spring_and_ignore_expanded_state():
    import overlay
    ov = object.__new__(overlay.SubtitleOverlay)
    ov.scale = 1.25
    ov._collapsed = True
    ov._animating = False
    ov._level_value = 0.0
    ov._level_target = 0.0
    ov._level_velocity = 0.0
    ov._level_updated_at = 0.0
    # Softened spring (omega=25, zeta=0.95): first 60fps frame is ~17% of
    # the target, and ~14 frames later it has smoothly reached ~98%.
    ov._level_target = 0.6
    first = ov._advance_level()
    assert 0.08 < first < 0.20
    ov._level_value = first
    for _ in range(13):
        ov._level_value = ov._advance_level()
    assert ov._level_value >= 0.55
    assert ov._level_value <= 0.62  # essentially no overshoot
    # Spring release is also continuous (not a one-frame snap).
    ov._level_value = 0.6
    ov._level_velocity = 0.0
    ov._level_target = 0.0
    first_rel = ov._advance_level()
    assert 0.30 < first_rel < 0.58
    ov._level_value = first_rel
    for _ in range(18):
        ov._level_value = ov._advance_level()
    assert ov._level_value <= 0.05
    # While the translation box is expanded, volume-ball work is skipped.
    ov._collapsed = False
    ov._animating = False
    ov._level_target = 0.33
    ov.set_level(0.10)
    assert ov._level_target == 0.33


def test_anim_loop_is_scheduled_only_when_collapsing_or_collapsed():
    import overlay
    calls = []
    class FakeRoot:
        def after(self, ms, fn):
            calls.append((ms, fn))
            return "after-id"
    ov = object.__new__(overlay.SubtitleOverlay)
    ov.root = FakeRoot()
    ov._anim_after = None
    ov._collapsed = False
    ov._animating = False
    ov._ensure_anim_loop()
    assert calls == []  # expanded: no 16ms volume/animation loop at all
    ov._collapsed = True
    ov._ensure_anim_loop()
    assert len(calls) == 1 and calls[0][0] == overlay.ANIM_FRAME_MS
    ov._ensure_anim_loop()
    assert len(calls) == 1  # no duplicate timers


def test_same_chunk_subtitles_are_space_joined_and_chunks_keep_new_rows():
    from overlay import _compose_subtitle_text
    entries = [
        {"seq": 101, "text": "第一句", "pending": False, "chunk": 100},
        {"seq": 102, "text": "第二句", "pending": True, "chunk": 100},
        {"seq": 201, "text": "下一段", "pending": False, "chunk": 200},
    ]
    assert _compose_subtitle_text(entries) == "第一句 第二句 …\n下一段"
    # push_line carries chunk through pending -> translated upserts.
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.lines = []
    ov.draft = None
    ov._last_final_seq = None
    ov._finalized_seqs = set()
    ov._draw_text = lambda: None
    ov.push_line("第一句", seq=101, pending=True, chunk=100)
    ov.push_line("第二句", seq=102, pending=True, chunk=100)
    ov.push_line("第一句译文", seq=101, pending=False, chunk=100)
    assert [e["chunk"] for e in ov.lines] == [100, 100]
    assert ov.lines[0]["text"] == "第一句译文" and ov.lines[0]["pending"] is False
    assert _compose_subtitle_text(ov.lines) == "第一句译文 第二句 …"


class _WrappingCanvas:
    """Minimal stand-in for tk.Canvas that wraps text by pixel width."""

    def __init__(self, *, line_height=33, char_width=10):
        self.line_height = line_height
        self.char_width = char_width
        self.items = {}
        self._next = 0

    def delete(self, item):
        if item == "all":
            self.items.clear()
        else:
            self.items.pop(item, None)

    def create_text(self, x, y, **options):
        self._next += 1
        self.items[self._next] = dict(options, x=x, y=y)
        return self._next

    def bbox(self, item):
        it = self.items[item]
        chars_per_line = max(1, int(it["width"]) // self.char_width)
        lines = sum(
            max(1, (len(part) + chars_per_line - 1) // chars_per_line)
            for part in it["text"].split("\n")
        )
        return (
            it["x"] - it["width"] // 2,
            it["y"] - lines * self.line_height,
            it["x"] + it["width"] // 2,
            it["y"],
        )


def test_resize_uses_measured_subtitle_height_not_an_entry_count():
    """Regression: after a corner resize the box showed only a few of the newest
    rows with a large blank above them.

    At 125% DPI a 16pt Tk font has a 33px linespace (the old line_height guess
    was 23), and several entries from the same VAD chunk share one paragraph.
    Both made the entry count far too small.  The fitting must measure the
    rendered text height so the newest rows fill the box again.
    """
    from overlay import SubtitleOverlay

    ov = object.__new__(SubtitleOverlay)
    ov.scale = 1.25
    ov.font_size = 13
    ov._refresh_font_metrics()
    ov.width = 1613
    ov.height = 374
    ov.pad = 20
    ov.top_bar = 35
    ov.radius = 20
    ov.frame_style = "rounded"
    ov.text_color = "#ffffff"
    ov.status = "正在启动…"
    ov._anim_collapse = 0.0
    ov._collapsed = False
    ov._last_draw_sig = None
    ov.draft = None
    ov.text_canvas = _WrappingCanvas(line_height=33, char_width=10)
    ov.lines = [
        {"seq": i, "text": f"第{i:02d}句字幕", "pending": False, "chunk": i // 4}
        for i in range(60)
    ]

    ov._draw_text()
    item = ov.text_canvas.items[ov._text_item]
    paragraphs = item["text"].split("\n")
    # (354 bottom - 35 top bar) // 33 = 9 display rows must be filled.
    assert len(paragraphs) == 9
    assert "第24句字幕" in item["text"]  # oldest visible entry fills the box again
    assert "第23句字幕" not in item["text"]
    bbox = ov.text_canvas.bbox(ov._text_item)
    assert bbox[1] >= ov.top_bar
    assert bbox[1] - ov.top_bar < 33  # less than one spare row, not a large blank

    # Shrinking the box again must drop rows rather than keep the cached text.
    ov.height = 250
    ov._last_draw_sig = None
    ov._draw_text()
    item = ov.text_canvas.items[ov._text_item]
    assert len(item["text"].split("\n")) == 5
    bbox = ov.text_canvas.bbox(ov._text_item)
    assert bbox[1] >= ov.top_bar and bbox[1] - ov.top_bar < 33
