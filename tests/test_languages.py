"""Language abstraction + smoothing tests."""
from __future__ import annotations
import numpy as np

from core.language import LanguageTracker, detect_allowed_language
from core.languages import (
    get_target_language,
    is_chinese_target,
    normalize_source_languages,
    should_simplify,
)


class FakeModel:
    def __init__(self, probs):
        self.probs = probs
        self.calls = 0

    def detect_language(self, _audio):
        self.calls += 1
        best = max(self.probs, key=self.probs.get)
        return best, self.probs[best], list(self.probs.items())


def test_source_language_normalization_and_whitelist():
    assert normalize_source_languages(["ja", "zh", "oops", "ja"]) == ["zh", "ja"]
    assert normalize_source_languages(None) == []
    assert normalize_source_languages(["auto"]) == []


def test_target_language_profiles():
    zh = get_target_language("简体中文")
    assert (zh.code, zh.is_chinese, zh.simplified) == ("zh-Hans", True, True)
    assert get_target_language("zh-Hans").label == "简体中文"
    assert get_target_language("繁體中文").simplified is False
    assert get_target_language("English").code == "en"
    assert is_chinese_target("繁體中文") is True
    assert should_simplify("English") is False


def test_language_tracker_inherits_short_clips_and_needs_confidence():
    tracker = LanguageTracker(min_detect_s=1.0, margin=0.20, confirm_hits=2)
    full = np.zeros(16000, dtype=np.float32)
    short = np.zeros(8000, dtype=np.float32)
    model = FakeModel({"ja": 0.8, "en": 0.1})
    assert tracker.choose(model, full, ["ja", "en"]) == "ja"
    # A short clip never pays for detection and inherits the current language.
    calls_before = model.calls
    model.probs = {"en": 0.9, "ja": 0.05}
    assert tracker.choose(model, short, ["ja", "en"]) == "ja"
    assert model.calls == calls_before
    # Full-length detection with a decisive margin switches immediately.
    assert tracker.choose(model, full, ["ja", "en"]) == "en"
    # A weak challenger must win two consecutive full-length detections.
    model.probs = {"ja": 0.35, "en": 0.32}
    assert tracker.choose(model, full, ["ja", "en"]) == "en"  # first weak win
    assert tracker.choose(model, full, ["ja", "en"]) == "ja"  # second confirms


def test_detect_allowed_language_returns_none_below_threshold():
    model = FakeModel({"ja": 0.9, "en": 0.05})
    audio = np.zeros(16000, dtype=np.float32)
    assert detect_allowed_language(model, audio, ["ja", "en"]) == "ja"
    model.probs = {"fr": 0.95, "ja": 0.005}
    assert detect_allowed_language(model, audio, ["ja", "en"]) is None
    # Detection failure should fall back to the first allowed language.
    class Broken:
        def detect_language(self, _audio):
            raise RuntimeError("boom")
    assert detect_allowed_language(Broken(), audio, ["ja", "en"]) == "ja"


def test_overlay_target_language_setter_uses_target_profiles():
    from overlay import SubtitleOverlay
    ov = object.__new__(SubtitleOverlay)
    ov.target_language = '简体中文'
    ov._panel = None
    changes = []
    ov.on_settings_change = lambda key, value: changes.append((key, value))
    ov.set_target_language('zh-Hant')
    assert ov.target_language == '繁體中文'
    assert changes[-1] == ('target_language', '繁體中文')
    ov.set_target_language('zh-Hant')  # already selected: no callback
    assert len(changes) == 1
    ov.set_target_language('unknown-target')  # ignored
    assert ov.target_language == '繁體中文'
    ov.set_target_language('ko')
    assert ov.target_language == '한국어'


def test_chinese_only_source_requires_explicit_chinese_only_selection():
    from core.languages import is_chinese_only_source
    assert is_chinese_only_source(['zh']) is True
    assert is_chinese_only_source('zh') is True
    assert is_chinese_only_source(['zh', 'ja']) is False
    assert is_chinese_only_source([]) is False
    assert is_chinese_only_source(None) is False


def test_language_tracker_short_skip_breaks_challenger_streak():
    tracker = LanguageTracker(min_detect_s=1.0, margin=0.20, confirm_hits=2)
    full = np.zeros(16000, dtype=np.float32)
    short = np.zeros(8000, dtype=np.float32)
    model = FakeModel({'ja': 0.8, 'en': 0.1})
    assert tracker.choose(model, full, ['ja', 'en']) == 'ja'
    model.probs = {'ja': 0.40, 'en': 0.42}
    assert tracker.choose(model, full, ['ja', 'en']) == 'ja'  # weak challenger hit 1
    assert tracker.challenger == 'en' and tracker.challenger_hits == 1
    # A short clip inherits the current language without detection; it must
    # break the confirmation streak rather than leave the hit pending.
    assert tracker.choose(model, short, ['ja', 'en']) == 'ja'
    assert tracker.challenger is None and tracker.challenger_hits == 0
    assert tracker.choose(model, full, ['ja', 'en']) == 'ja'  # hit 1 again, not switch
    assert tracker.choose(model, full, ['ja', 'en']) == 'en'  # second consecutive hit
