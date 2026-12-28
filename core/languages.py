"""Language metadata shared by the desktop and browser backends.

The old code compared literal strings such as "中文" in several places and
carried separate hard-coded language whitelists.  That made adding a target
language error-prone: every branch had to be found and changed.  The helpers
here are the single place for those decisions.
"""

from __future__ import annotations

from dataclasses import dataclass

# Source languages the UI offers for per-utterance detection.
SOURCE_LANGUAGE_ORDER = (
    "zh", "en", "ja", "ko", "yue", "fr", "de", "es", "ru", "it",
    "pt", "ar", "th", "vi", "id", "tr", "nl", "pl", "uk", "hi",
)
SOURCE_LANGUAGE_LABELS = {
    "zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语", "yue": "粤语",
    "fr": "法语", "de": "德语", "es": "西班牙语", "ru": "俄语", "it": "意大利语",
    "pt": "葡萄牙语", "ar": "阿拉伯语", "th": "泰语", "vi": "越南语", "id": "印尼语",
    "tr": "土耳其语", "nl": "荷兰语", "pl": "波兰语", "uk": "乌克兰语", "hi": "印地语",
}
# One-character button labels for the compact source-language grid.
SOURCE_LANGUAGE_CHARS = {
    "zh": "中", "en": "英", "ja": "日", "ko": "韩", "yue": "粤",
    "fr": "法", "de": "德", "es": "西", "ru": "俄", "it": "意",
    "pt": "葡", "ar": "阿", "th": "泰", "vi": "越", "id": "尼",
    "tr": "土", "nl": "荷", "pl": "波", "uk": "乌", "hi": "印",
}
LANGUAGE_CHOICES = (("auto", "自"),) + tuple(
    (code, SOURCE_LANGUAGE_CHARS[code]) for code in SOURCE_LANGUAGE_ORDER
)
SUPPORTED_SOURCE_LANGUAGES = frozenset(SOURCE_LANGUAGE_ORDER)


def normalize_source_languages(codes) -> list[str]:
    """Filter unknown language codes and return them in canonical order."""
    if not codes:
        return []
    if isinstance(codes, str):
        codes = [codes]
    wanted = {str(code) for code in codes}
    return [code for code in SOURCE_LANGUAGE_ORDER if code in wanted]


def is_supported_source_language(code) -> bool:
    return str(code) in SUPPORTED_SOURCE_LANGUAGES


def is_same_language(source_language, target_language) -> bool:
    """True when the recognised source language equals the translation target."""
    if not source_language:
        return False
    source = str(source_language).strip().lower()
    profile = get_target_language(target_language)
    target_code = {"zh-Hans": "zh", "zh-Hant": "zh"}.get(profile.code, profile.code)
    return source == target_code


def is_chinese_only_source(languages) -> bool:
    """True only when the user explicitly selected Chinese as the sole source.

    Unlike an empty list (auto) this is a deliberate Chinese-only setting: all
    recognised text should be passed through when the target is also Chinese,
    even if the model returned numbers/punctuation or another script.
    """
    return normalize_source_languages(languages) == ["zh"]


@dataclass(frozen=True)
class TargetLanguage:
    """A translation target, independent of how its label is spelled."""

    code: str
    label: str
    is_chinese: bool = False
    simplified: bool = False


TARGET_LANGUAGE_PROFILES = {
    "zh-Hans": TargetLanguage("zh-Hans", "简体中文", is_chinese=True, simplified=True),
    "zh-Hant": TargetLanguage("zh-Hant", "繁體中文", is_chinese=True, simplified=False),
    "en": TargetLanguage("en", "English"),
    "ja": TargetLanguage("ja", "日本語"),
    "ko": TargetLanguage("ko", "한국어"),
}

# Accept both stable codes and the human-readable values already present in
# existing config.json files.
_TARGET_ALIASES = {
    "zh-hans": "zh-Hans",
    "zh_hans": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh": "zh-Hans",
    "简体中文": "zh-Hans",
    "简体": "zh-Hans",
    "中文": "zh-Hans",
    "zh-hant": "zh-Hant",
    "zh_hant": "zh-Hant",
    "zh-tw": "zh-Hant",
    "繁体中文": "zh-Hant",
    "繁體中文": "zh-Hant",
    "繁体": "zh-Hant",
    "英文": "en",
    "英语": "en",
    "english": "en",
    "en": "en",
    "jp": "ja",
    "日本語": "ja",
    "日文": "ja",
    "日语": "ja",
    "ja": "ja",
    "kr": "ko",
    "韩语": "ko",
    "韩文": "ko",
    "한국어": "ko",
    "ko": "ko",
}


def get_target_language(value) -> TargetLanguage:
    """Resolve a configured target label/code to a profile (never raises)."""
    raw = str(value or "简体中文").strip()
    key = _TARGET_ALIASES.get(raw.lower(), raw)
    profile = TARGET_LANGUAGE_PROFILES.get(key)
    if profile is not None:
        return profile
    # Unknown custom target: keep the literal prompt name.  Only Chinese-looking
    # values count as Chinese; this avoids the old "中文" in target language
    # substring special-cases returning true for an arbitrary name.
    is_chinese = raw.endswith("中文") or raw in ("中文", "简体", "繁体", "繁體")
    simplified = is_chinese and "繁" not in raw and "traditional" not in raw.lower()
    return TargetLanguage(raw, raw, is_chinese=is_chinese, simplified=simplified)


def is_chinese_target(value) -> bool:
    return get_target_language(value).is_chinese


def should_simplify(value) -> bool:
    return get_target_language(value).simplified
