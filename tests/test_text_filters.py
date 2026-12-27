"""Pure-function tests for the shared text filters (core.text)."""
from __future__ import annotations
import pytest

from core.text import (
    RepeatGuard,
    find_runaway_repetition,
    is_valid_translation,
    localize_output,
    looks_like_chinese,
    looks_like_hallucination,
    looks_like_meta_reply,
    to_simplified,
    trim_runaway_repetition,
)


@pytest.mark.parametrize("text", [
    "",
    "   ",
    "。。。",
    "你你",
    "ご視聴ありがとうございました",
    "感谢大家的观看！",
    "Thank you for watching",
    "For more information visit example.com",
    "fema.org",
    "字幕由志愿者制作",
])
def test_hallucination_phrases_are_rejected(text):
    assert looks_like_hallucination(text) is True


@pytest.mark.parametrize("text", ["今天天气不错", "这是一条正常字幕", "Hello world", "日本語の普通の文"])
def test_normal_sentences_pass(text):
    assert looks_like_hallucination(text) is False


def test_runaway_repetition_is_found_and_trimmed():
    bad = "正常开场。" + "チェック・ワン" * 30
    assert find_runaway_repetition(bad) is not None
    assert trim_runaway_repetition(bad) == "正常开场"
    assert trim_runaway_repetition("普通的一句话，没有复读") == "普通的一句话，没有复读"
    assert find_runaway_repetition("short") is None
    assert trim_runaway_repetition("あ" * 20) == ""


def test_repeat_guard_blocks_short_repeats_only():
    guard = RepeatGuard(window_s=30, max_len=8)
    assert guard.should_drop("谢谢") is False
    assert guard.should_drop("谢谢") is True
    long_line = "这是一句比较长的正常翻译，不会被短句守卫影响"
    assert guard.should_drop(long_line) is False
    assert guard.should_drop(long_line) is False


@pytest.mark.parametrize("translation,source,target,expected", [
    ("你好世界", "こんにちは世界", "简体中文", True),
    ("こんにちは世界", "こんにちは世界", "简体中文", False),
    ("こんにちは世界", "anything", "简体中文", False),
    ("12345", "anything", "简体中文", False),
    ("", "anything", "简体中文", False),
    ("这是一条正常译文", "", "简体中文", True),
    ("Hello", "こんにちは", "English", True),
    ("Dobrý den", "こんにちは", "cs", True),
])
def test_translation_validity(translation, source, target, expected):
    assert is_valid_translation(translation, source, target) is expected


def test_meta_reply_is_not_a_translation():
    assert looks_like_meta_reply("目标语言是中文，无需翻译") is True
    assert is_valid_translation("请提供原文看看", "some text", "简体中文") is False


def test_chinese_source_detection():
    assert looks_like_chinese("这是一个中文句子") is True
    assert looks_like_chinese("これは日本語です") is False
    assert looks_like_chinese("12345") is False


def test_simplified_conversion_is_shared():
    assert to_simplified("繁體中文測試") == "繁体中文测试"
    assert localize_output("繁體中文測試", "简体中文") == "繁体中文测试"
    assert localize_output("繁體中文測試", "繁體中文") == "繁體中文測試"
    assert localize_output("繁體中文測試", "English") == "繁體中文測試"
