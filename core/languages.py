"""Language metadata shared by the desktop and browser backends.

The old code compared literal strings such as "中文" in several places and
carried separate hard-coded language whitelists.  That made adding a target
language error-prone: every branch had to be found and changed.  The helpers
here are the single place for those decisions.
"""

from __future__ import annotations

from dataclasses import dataclass

# Source languages the UI offers for per-utterance detection.
SOURCE_LANGUAGE_ORDER = ("zh", "en", "ja", "ko")
SOURCE_LANGUAGE_LABELS = {"zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语"}
LANGUAGE_CHOICES = (
    ("auto", "自动"),
    ("ja", "日语"),
    ("en", "英语"),
    ("zh", "中文"),
    ("ko", "韩语"),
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
