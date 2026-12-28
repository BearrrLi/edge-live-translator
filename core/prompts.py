"""Translation prompts and scene presets shared by both backends."""

from __future__ import annotations

from .languages import get_target_language

SYSTEM_PROMPT = (
    "You are a live-subtitle translator. Translate the text to {target}. "
    "If the text is already in {target}, output it unchanged. "
    "Never explain, never comment, and never mention languages in the output. "
    "Use the previous lines as context: keep pronouns, names, numbers and "
    "terminology consistent, and carry over implied subjects when helpful. "
    "Be natural, concise and faithful to the original tone. "
    "Return only the translation with no explanations, notes or quotes."
)

SIMPLIFIED_CHINESE_NOTE = (
    " Always use Simplified Chinese (简体中文), never Traditional Chinese (繁體中文)."
)

# Built-in translation scenes for the desktop settings window. Each scene's
# prompt is appended to SYSTEM_PROMPT; the desktop UI lets the user edit it and
# stores the edits in desktop/settings.json.
TRANSLATION_SCENES = {
    "general": {
        "label": "通用",
        "prompt": "这是通用直播对话翻译。保持口语自然、忠实原意，按上下文准确把握语气。",
    },
    "politics": {
        "label": "时政",
        "prompt": (
            "这是时政新闻直播。准确翻译政治、外交、政策、机构与头衔，使用大陆规范译名；"
            "不改变说话者立场，不添加评论或推测。"
        ),
    },
    "vtuber": {
        "label": "虚拟主播",
        "prompt": (
            "这是虚拟主播（VTuber）直播。保留口语、语气词和角色称呼，翻译要贴近中文直播语境；"
            "昵称、粉丝名等专有称呼可保留原文或按常见译法。"
        ),
    },
    "game": {
        "label": "游戏",
        "prompt": (
            "这是游戏直播。准确翻译游戏名、角色、技能、道具与玩法术语，优先使用玩家熟悉的译法；"
            "不确定的专有名词可保留原文。"
        ),
    },
}


def build_system_prompt(target_language: str, scene_prompt: str = "") -> str:
    """Compose the translation system prompt shared by both backends."""
    profile = get_target_language(target_language)
    text = SYSTEM_PROMPT.format(target=profile.label)
    if profile.simplified:
        text += SIMPLIFIED_CHINESE_NOTE
    scene_prompt = (scene_prompt or "").strip()
    if scene_prompt:
        text += "\n\n场景要求（Scene guidance）：\n" + scene_prompt
    return text


def retry_user_prompt(target_language: str, text: str) -> str:
    """The explicit single-turn retry wording, shared by both engines."""
    profile = get_target_language(target_language)
    return (
        f"把下面这句话翻译成{profile.label}。"
        "直接输出译文，不要输出原文，不要解释：\n" + text
    )


# Models whose official usage says to send a plain one-turn translation prompt
# instead of our long system prompt + scene guidance. Model names are the
# Ollama names stored in qwen_model (kept for historical config compatibility).
_NATIVE_TEMPLATE_MODEL_HINTS = ("hy-mt", "hunyuan-mt", "translategemma")


def uses_native_translation_template(model_name: str) -> bool:
    """True for translation-specific local models with their own prompt recipe."""
    name = str(model_name or "").lower()
    return any(hint in name for hint in _NATIVE_TEMPLATE_MODEL_HINTS)


def build_native_translation_prompt(target_language: str, source_text: str,
                                    context_pairs=None) -> str:
    """Official plain-prompt template for HY-MT / TranslateGemma-style models.

    HY-MT1.5 does not use a default system prompt. Its model card documents a
    short Chinese instruction for zh<->xx and a short English one for other
    directions, plus an optional context template. We keep it as one user
    message; no long system prompt or scene guidance.
    """
    profile = get_target_language(target_language)
    target = profile.label
    pieces = []
    if context_pairs:
        for source, translation in context_pairs:
            pieces.append(str(source).strip())
            pieces.append(str(translation).strip())
    context_text = "\n".join(p for p in pieces if p)
    if context_text:
        return (
            context_text + "\n"
            "参考上面的信息，把下面的文本翻译成" + target +
            "，注意不需要翻译上文，也不要额外解释：\n" + source_text
        )
    if profile.is_chinese:
        return (
            "将以下文本翻译为" + target +
            "，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source_text
        )
    return (
        "Translate the following segment into " + target +
        ", without additional explanation.\n\n" + source_text
    )

# ---------------------------------------------------------------------------
# Same-language proofreading ("同语校对")
# ---------------------------------------------------------------------------
# When the source and target language are the same, the default is to show the
# ASR text directly (直出).  The optional proofread mode asks the model to fix
# only obvious recognition errors / punctuation without translating.
PROOFREAD_SYSTEM_PROMPT = (
    "You are a careful subtitle proofreader. The transcript is already in {target}. "
    "Correct only obvious speech-recognition mistakes: wrong or missing characters/words, "
    "homophone errors, duplicated words, punctuation and clause breaks. "
    "Keep the original language, meaning, names, numbers and tone; do not translate, "
    "summarize, explain, add or remove content. "
    "Return only the corrected text with no notes, quotes or commentary."
)


def build_proofread_system_prompt(target_language: str) -> str:
    """System prompt for same-language proofreading."""
    profile = get_target_language(target_language)
    text = PROOFREAD_SYSTEM_PROMPT.format(target=profile.label)
    if profile.simplified:
        text += SIMPLIFIED_CHINESE_NOTE
    return text


def proofread_user_prompt(target_language: str, source_text: str) -> str:
    """User message for same-language proofreading (also used for retry)."""
    profile = get_target_language(target_language)
    return (
        "请校对下面这段" + profile.label + "语音识别字幕："
        "只修正明显的错字、漏字、重复、标点和断句，保持原语言、原意和语气；"
        "不要翻译，不要解释，不要补充内容。直接输出校对后的文本：\n" + source_text
    )
