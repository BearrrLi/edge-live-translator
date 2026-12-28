"""Text filters shared by the desktop and browser backends.

This module is the single source of truth for hallucination filtering,
decoder-loop trimming, Chinese target checks, simplified conversion and
translation validity.  Both engines previously carried their own copies (or
only one of them had a check at all).
"""

from __future__ import annotations

import re
import time
from collections import deque

from .languages import get_target_language, is_chinese_target, should_simplify

# ---------------------------------------------------------------------------
# Simplified Chinese conversion
# ---------------------------------------------------------------------------
_OPENCC_CONVERTER = None


def to_simplified(text: str) -> str:
    """Convert Chinese to Simplified form with OpenCC (lazy, fail-open)."""
    global _OPENCC_CONVERTER
    if not text:
        return text
    if _OPENCC_CONVERTER is None:
        try:
            from opencc import OpenCC

            _OPENCC_CONVERTER = OpenCC("t2s").convert
        except Exception:
            _OPENCC_CONVERTER = False
    if _OPENCC_CONVERTER is False:
        return text
    try:
        return _OPENCC_CONVERTER(text)
    except Exception:
        return text


def localize_output(text: str, target_language: str) -> str:
    """Apply the target language's output convention (currently t2s for zh-Hans)."""
    return to_simplified(text) if should_simplify(target_language) else text


# ---------------------------------------------------------------------------
# Language / meta-reply checks
# ---------------------------------------------------------------------------
def looks_like_chinese(text: str) -> bool:
    """True when the text is mostly Chinese characters (kana means Japanese)."""
    han = 0
    letters = 0
    for ch in text:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF:  # hiragana / katakana -> Japanese
            return False
        if 0x4E00 <= code <= 0x9FFF:
            han += 1
            letters += 1
        elif ch.isalpha():
            letters += 1
    if letters == 0:
        return False
    return han / letters >= 0.8


_META_MARKERS = (
    "目标语言",
    "已经是中文",
    "已是中文",
    "无需翻译",
    "不需要翻译",
    "请提供原文",
    "提供原文",
)


def looks_like_meta_reply(text: str) -> bool:
    """True when the model answered *about* the request instead of translating."""
    return any(marker in text for marker in _META_MARKERS)


_KANA_HANGUL_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af]")
_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")


def is_valid_translation(translation: str, source: str, target_language: str) -> bool:
    """Reject outputs that are empty, echo the source, or miss Chinese output."""
    text = (translation or "").strip()
    if not text:
        return False
    if text == (source or "").strip():
        return False
    if looks_like_meta_reply(text):
        return False
    if is_chinese_target(target_language):
        if _KANA_HANGUL_RE.search(text):
            return False
        if not _HANZI_RE.search(text):
            return False
    return True


# ---------------------------------------------------------------------------
# Whisper hallucination filter
# ---------------------------------------------------------------------------
# Whisper tends to hallucinate boilerplate "video closing" lines on silent or
# noisy stretches (for Japanese sources it loves
# "ご視聴ありがとうございました"). Drop those before they reach the translator or
# the subtitle window.
_HALLUCINATION_RE = re.compile(
    "|".join(
        (
            r"ご視聴ありがとう",
            r"ご視聴いただき",
            r"視聴ありがとうござい",
            r"(感谢|谢谢)大家的?(观看|收看)",
            r"(感谢|谢谢)您?(的)?(观看|收看)",
            r"字幕(由|志愿|组)",
            r"明镜与点点",
            r"fema\.(org|gov)",
            r"了解更多信息.{0,30}(访问|浏览|登录|登陆|前往)",
            r"了解更多信息.{0,16}www\.",
            r"for\s+more\s+information.{0,40}visit",
            r"ご覧いただき",
            r"thank\s+you.{0,24}for\s+watching",
            r"thanks?.{0,24}for\s+watching",
            r"thank\s+you.{0,24}for\s+viewing",
            r"subtitles?\s+by",
            r"amara\.org",
        )
    ),
    re.IGNORECASE,
)
_HALLUCINATION_PUNCT_RE = re.compile(r"[\s.。，,…・♪～~\-_,!！?？…]+")
_ONLY_YOU_RE = re.compile(r"^[你妳]{1,8}$")


def looks_like_hallucination(text: str) -> bool:
    if not text:
        return True
    stripped = text.strip()
    if not stripped:
        return True
    if _HALLUCINATION_PUNCT_RE.fullmatch(stripped):
        return True
    if _ONLY_YOU_RE.fullmatch(stripped):
        return True
    return bool(_HALLUCINATION_RE.search(stripped))


# ---------------------------------------------------------------------------
# Decoder repetition-loop detection
# ---------------------------------------------------------------------------
# Whisper's decoder runs away when the input is a held vowel or a repeated
# syllable: a captured 2.32 s segment decoded to 255 characters of
# "チェック・ワン" repeated thirty times.  The detection below is structural
# rather than a phrase list, so it catches the shape in any language.
_REPEAT_UNIT_RE = re.compile(r"(.{1,8}?)\1{5,}")
# A repeated run shorter than this is plausibly real speech.
REPEAT_MIN_SPAN = 12


def find_runaway_repetition(text: str) -> tuple | None:
    """Return the (start, end) of a runaway repetition, or None."""
    if not text or len(text) < REPEAT_MIN_SPAN:
        return None
    for match in _REPEAT_UNIT_RE.finditer(text):
        if match.end() - match.start() >= REPEAT_MIN_SPAN:
            return match.start(), match.end()
    return None


def trim_runaway_repetition(text: str) -> str:
    """Cut a repetition loop off, keeping normal text that precedes it."""
    span = find_runaway_repetition(text)
    if span is None:
        return text
    return text[: span[0]].rstrip(" \t\r\n，,、。.!！?？…・~～ー-")


def is_valid_proofread(output: str, source: str, target_language: str) -> bool:
    """Validate same-language proofreading output (equality is allowed)."""
    text = (output or "").strip()
    src = (source or "").strip()
    if not text:
        return False
    if looks_like_meta_reply(text):
        return False
    if len(text) > max(len(src) * 3, 120):
        return False  # runaway expansion, not a proofread
    if is_chinese_target(target_language):
        if _KANA_HANGUL_RE.search(text):
            return False
        if _HANZI_RE.search(src) and not _HANZI_RE.search(text):
            return False
    return True


class RepeatGuard:
    """Drops short subtitle lines that repeat within a short window."""

    def __init__(self, window_s: float = 30.0, max_len: int = 8) -> None:
        self.window_s = float(window_s)
        self.max_len = int(max_len)
        self._recent: deque = deque()

    def should_drop(self, text: str) -> bool:
        norm = "".join(text.split())
        if not norm or len(norm) > self.max_len:
            return False
        now = time.monotonic()
        while self._recent and now - self._recent[0][0] > self.window_s:
            self._recent.popleft()
        drop = any(prev == norm for _, prev in self._recent)
        self._recent.append((now, norm))
        return drop
