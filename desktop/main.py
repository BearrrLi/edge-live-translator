"""Standalone live translator for Windows.

System audio -> faster-whisper -> DeepSeek/Qwen translation -> floating overlay.
Run it with the project virtual environment:

    ..\\.venv\\Scripts\\python.exe main.py

or double-click start_desktop.bat.
"""

from __future__ import annotations

import sys

# comtypes (pulled in by the capture modules below) initialises COM with
# sys.coinit_flags the first time it is imported, while soundcard (imported
# even earlier, through `capture`) initialises the thread as MTA. Keep the
# whole process on MTA or comtypes would crash with RPC_E_CHANGED_MODE.
sys.coinit_flags = 0

import ctypes
import itertools
import json
import os
import queue
import threading
import time
import wave
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

# Make the overlay crisp on HiDPI screens. Must run before Tk is created.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

SAMPLE_RATE = 16000

# Previous (source, translation) pairs kept for terminology consistency. Every
# pair adds two messages to each request, so this directly trades prompt tokens
# and time-to-first-token against context: 3 is enough to pin names and terms.
CONTEXT_PAIRS = 3

# Real-time translation has to keep up with speech. Cap the number of pending
# translation jobs (queued + running); when exceeded the oldest pending line is
# dropped rather than letting every following subtitle show later and later.
MAX_PENDING_TRANSLATIONS = 4
# One short backoff before retrying a failed API call.
TRANSLATION_RETRY_DELAY_S = 0.5

# Minimum spacing between streaming translation updates pushed to the overlay.
# Tk redraws the whole canvas on every push, so token-by-token updates would
# repaint tens of times a second for no visible benefit.
PARTIAL_INTERVAL_S = 0.08
# "Realtime" subtitle mode: re-decode the in-progress speech every 0.8s and
# show a blue draft. Default is "sentence" (wait for the whole VAD segment).
PREVIEW_INTERVAL_S = 0.8
# Keep the volume-ball input alive across the short gaps between syllables /
# VAD scans; without speech it is fed 0 so ambient music cannot grow the dot.
SPEECH_LEVEL_HOLD_S = 0.30
# Sequence numbers are allocated in blocks of this size per VAD utterance so
# one utterance can split into several child subtitle lines (seq + 0..N-1)
# without colliding with the next utterance's seq.
SEQ_STRIDE = 100

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, "server"))

import server as backend  # noqa: E402  (Config, prompts, VAD helpers, CUDA setup)
import telemetry as obs  # noqa: E402  (bounded JSONL log + latency/success metrics)
from core.config import (  # noqa: E402
    CONFIG_PATH,
    deepseek_extra_body,
    read_json_file,
    save_api_key,
    migrate_legacy_api_key,
    write_json_atomic,
)

METRICS = obs.Telemetry("desktop")

import ollama_ctl  # noqa: E402
from capture import LoopbackCapture, list_capture_devices  # noqa: E402
from overlay import (  # noqa: E402
    FRAME_STYLES,
    SAME_LANGUAGE_MODES,
    SUBTITLE_UPDATE_MODES,
    SubtitleOverlay,
)
from process_capture import ProcessCapture, list_audio_apps, resolve_app_pid  # noqa: E402
from ws_capture import WsCapture  # noqa: E402

SETTINGS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "settings.json"
)

# Prefixes used inside the audio-source option strings.
APP_PREFIX = "app:"
EXT_PREFIX = "ext:"

# Live handle on the running capture thread, so the panel can switch devices.
_CAPTURE: dict = {"current": None, "spawn": None}
# Live ordered translation context (defined inside start_pipeline), used to clear
# history when the user switches the target language.
_RUNTIME_CONTEXT: dict = {"ordered_context": None}


def source_label(option: str) -> str:
    """Human-readable label for an audio-source option value."""
    if not option:
        return "系统默认扬声器"
    if option.startswith(APP_PREFIX):
        return "应用：" + option[len(APP_PREFIX):]
    if option.startswith(EXT_PREFIX):
        return "Edge 标签页（浏览器扩展）"
    return option


def build_audio_sources() -> list:
    """Options for the audio-source picker: extension, devices, apps."""
    sources = [EXT_PREFIX + "tab"]
    try:
        sources.extend(list_capture_devices())
    except Exception:
        pass
    try:
        sources.extend(APP_PREFIX + name for name in list_audio_apps())
    except Exception:
        pass
    return sources


def log(message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    try:
        print(f"[{stamp}] {message}", flush=True)
    except Exception:
        pass


def lower_gpu_scheduling_priority() -> None:
    """Give the ASR process the lowest Windows GPU scheduling class.

    D3DKMTSetProcessSchedulingPriorityClass is a WDDM scheduling *class* for
    this process (separate from CPU priority, no admin rights, resets on exit).
    The original fix used BELOW_NORMAL(1), which removed dropped frames for a
    1080p movie.  On a 4K AV1/30fps Bilibili video BELOW_NORMAL still showed
    occasional long frames (p95 42.8ms, max 181ms, 4x >70ms in an 8s sample),
    while IDLE(0) was smooth in the same controlled test (p95 37.5ms, max
    48.5ms, 0x >70ms) with ASR still ~0.6-1.0s.  So IDLE is the default now;
    if a driver rejects it we fall back to BELOW_NORMAL, then to NORMAL.
    Best-effort only: unsupported systems keep running normally.
    """
    if os.name != "nt":
        return
    try:
        gdi = ctypes.WinDLL("gdi32")
        getf = gdi.D3DKMTGetProcessSchedulingPriorityClass
        getf.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        getf.restype = ctypes.c_long
        setf = gdi.D3DKMTSetProcessSchedulingPriorityClass
        setf.argtypes = [ctypes.c_void_p, ctypes.c_int]
        setf.restype = ctypes.c_long
        before = ctypes.c_int(-1)
        getf(ctypes.c_void_p(-1), ctypes.byref(before))
        rc_idle = setf(ctypes.c_void_p(-1), 0)  # D3DKMT_SCHEDULINGPRIORITYCLASS_IDLE
        after = ctypes.c_int(-1)
        getf(ctypes.c_void_p(-1), ctypes.byref(after))
        if rc_idle == 0:
            log(f"GPU 调度优先级：{before.value} → {after.value}（ASR 最低 IDLE，让出视频/合成）")
            return
        # IDLE rejected by this driver: fall back to BELOW_NORMAL(1).
        rc_low = setf(ctypes.c_void_p(-1), 1)  # BELOW_NORMAL
        after2 = ctypes.c_int(-1)
        getf(ctypes.c_void_p(-1), ctypes.byref(after2))
        if rc_low == 0:
            log(
                f"GPU 调度优先级：{before.value} → {after2.value}"
                f"（IDLE 被拒 NTSTATUS={rc_idle}，回退 BELOW_NORMAL）"
            )
            return
        log(
            f"设置 GPU 调度优先级失败（IDLE NTSTATUS={rc_idle}，"
            f"BELOW_NORMAL NTSTATUS={rc_low}），沿用当前优先级"
        )
    except Exception as exc:
        log(f"GPU 调度优先级不可用（{exc}），沿用默认优先级")

def load_settings() -> dict:
    return read_json_file(SETTINGS_PATH)


def save_settings(data: dict) -> None:
    try:
        write_json_atomic(SETTINGS_PATH, data)
    except Exception as exc:
        log(f"保存 settings.json 失败: {exc}")


def update_config_file(key: str, value) -> None:
    """Persist one non-secret setting atomically into config.json."""
    try:
        data = read_json_file(CONFIG_PATH)
        data[key] = value
        write_json_atomic(CONFIG_PATH, data)
    except Exception as exc:
        log(f"写入 config.json 失败: {exc}")


def engine_display_name(engine_name: str, local_model: str = "") -> str:
    """User-facing translation-engine name.

    The internal key for the local engine is still ``qwen`` for settings/config
    compatibility, but the configured local model is HY-MT1.5-1.8B (Tencent
    Hunyuan MT).  Logs must not print the stale key as if it were Qwen.
    """
    name = str(engine_name or "").strip().lower()
    if name == "qwen":
        model = str(local_model or "").strip()
        low = model.lower()
        if low.startswith(("hy-mt", "hunyuan")):
            label = model.upper() if low == "hy-mt1.5-1.8b" else model
            return f"本地模型（混元 {label}）"
        return f"本地模型（{model}）" if model else "本地模型"
    if name == "deepseek":
        return "DeepSeek"
    return name or "DeepSeek"


class SyncTranslator:
    """Blocking DeepSeek / local Hunyuan translator (legacy engine key: qwen)."""

    def __init__(self, config) -> None:
        from openai import OpenAI

        self.config = config
        self.context: deque = deque(maxlen=CONTEXT_PAIRS)
        self.engines: dict = {}
        if config.api_key:
            self.engines["deepseek"] = (
                OpenAI(
                    api_key=config.api_key,
                    base_url=config.api_base,
                    timeout=25.0,
                    max_retries=1,
                ),
                config.deepseek_model,
                "DeepSeek",
            )
        self.engines["qwen"] = (
            OpenAI(
                api_key="local",
                base_url=config.qwen_base_url,
                timeout=120.0,
                max_retries=1,
            ),
            config.qwen_model,
            "本地模型",
        )

    def set_api_key(self, api_key: str) -> None:
        """Apply a newly entered DeepSeek key without restarting the app."""
        api_key = (api_key or "").strip()
        self.config.api_key = api_key
        if api_key:
            from openai import OpenAI

            self.engines["deepseek"] = (
                OpenAI(
                    api_key=api_key,
                    base_url=self.config.api_base,
                    timeout=25.0,
                    max_retries=1,
                ),
                self.config.deepseek_model,
                "DeepSeek",
            )
        else:
            self.engines.pop("deepseek", None)

    def _chosen(self, engine: str | None = None):
        name = (engine or self.config.translator or "deepseek").strip().lower()
        if name in ("deepseek", "qwen"):
            return self.engines.get(name)
        return next(iter(self.engines.values()), None)

    def _complete(self, client, model: str, messages: list, on_partial) -> str:
        """Run one chat completion, optionally streaming partial text out.

        The retry attempt does not stream: it only runs after the first answer
        was rejected, so streaming it would flash text we are about to discard.
        """
        extra_body = deepseek_extra_body(model)
        if on_partial is None:
            response = client.chat.completions.create(
                model=model, messages=messages, temperature=0.0, max_tokens=300,
                extra_body=extra_body,
            )
            return (response.choices[0].message.content or "").strip()

        stream = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.0,
            max_tokens=300,
            stream=True,
            extra_body=extra_body,
        )
        parts: list = []
        for chunk in stream:
            choices = getattr(chunk, "choices", None)
            if not choices:
                continue
            piece = getattr(choices[0].delta, "content", None)
            if not piece:
                continue
            parts.append(piece)
            try:
                on_partial("".join(parts).strip())
            except Exception:
                pass
        return "".join(parts).strip()

    def translate(self, text: str, on_partial=None, context=None, engine=None, source_language=None) -> str | None:
        """Translate one utterance; retry once and use an ordered context if given.

        context is a snapshot of completed (source, translation) pairs built by
        the caller in utterance order. Without it the legacy shared deque is
        used. The caller owns committing new pairs when a snapshot is passed.

        When the recognised source language equals the target language, the
        `same_language_mode` setting decides between direct passthrough
        (default) and same-language model proofreading.
        """
        target_language = self.config.target_language
        same_language = is_same_language(source_language, target_language) or (
            is_chinese_target(target_language)
            and (
                backend.looks_like_chinese(text)
                or is_chinese_only_source(getattr(self.config, "languages", None))
            )
        )
        mode = getattr(self.config, "same_language_mode", "direct")
        proofread = same_language and mode == "proofread"
        if same_language and not proofread:
            # Already in the target language: show as-is without calling an LLM/API.
            return localize_output(text, target_language)
        chosen = self._chosen(engine)
        if not chosen:
            return None
        client, model, label = chosen
        ctx = self.context if context is None else context
        verb = "校对" if proofread else "翻译"
        # Translation-specialised local models (HY-MT / TranslateGemma) have
        # their own prompt recipe: one plain user message, no system prompt,
        # no scene guidance. General LLMs keep the shared system prompt path.
        native_template = uses_native_translation_template(model)
        system = "" if native_template else backend.build_system_prompt(
            target_language,
            getattr(self.config, "scene_prompt", ""),
        )

        def build_messages(include_context: bool, retry: bool = False):
            if proofread:
                user_prompt = proofread_user_prompt(target_language, text)
                if native_template:
                    return [{"role": "user", "content": user_prompt}]
                return [
                    {"role": "system", "content": build_proofread_system_prompt(target_language)},
                    {"role": "user", "content": user_prompt},
                ]
            if native_template:
                return [
                    {
                        "role": "user",
                        "content": build_native_translation_prompt(
                            target_language, text, ctx if include_context else None
                        ),
                    }
                ]
            messages = [{"role": "system", "content": system}]
            if include_context:
                for source, target in ctx:
                    messages.append({"role": "user", "content": source})
                    messages.append({"role": "assistant", "content": target})
            user_content = retry_user_prompt(target_language, text) if retry else text
            messages.append({"role": "user", "content": user_content})
            return messages

        def is_valid(candidate):
            if proofread:
                return _is_valid_proofread(candidate, text, target_language)
            return _is_valid_translation(candidate, text, target_language)

        for attempt in range(2):
            used_retry = attempt > 0
            try:
                started = time.monotonic()
                translation = self._complete(client, model, build_messages(True), on_partial)
                if not is_valid(translation):
                    # Retry with a plain, explicit single-turn instruction; small
                    # local models sometimes just echo the source instead.
                    used_retry = True
                    translation = self._complete(client, model, build_messages(False, retry=True), None)
                elapsed = time.monotonic() - started
                if not is_valid(translation):
                    snippet = (translation or "").strip()[:60]
                    log(f"{label} 未产出有效{verb}（得到：{snippet or '空'}），本条跳过")
                    return None
                log(f"{label} {verb} {elapsed:.2f}s: {translation}")
                if context is None:
                    self.context.append((text, translation))
                if used_retry:
                    METRICS.count("translation_retry_ok")
                return translation
            except Exception as exc:
                if attempt == 0:
                    log(f"{label} {verb}调用异常，{TRANSLATION_RETRY_DELAY_S:.1f}s 后重试: {exc}")
                    time.sleep(TRANSLATION_RETRY_DELAY_S)
                    continue
                log(f"{verb}失败: {exc}")
        return None

    def translate_with_fallback(self, text: str, on_partial=None, context=None, source_language=None) -> str | None:
        """Primary engine first; if DeepSeek fails and Ollama is already up, use Qwen."""
        primary = (self.config.translator or "deepseek").strip().lower()
        result = self.translate(text, on_partial, context, engine=primary, source_language=source_language)
        if result is not None:
            return result
        if primary != "deepseek":
            return None
        if not ollama_ctl.is_running():
            return None
        log("DeepSeek 未产出译文，降级到本地翻译模型再试…")
        result = self.translate(text, None, context, engine="qwen", source_language=source_language)
        if result is not None:
            METRICS.count("fallback_qwen_ok")
            log("已降级为本地翻译模型")
        return result


def load_model(config):
    backend._ensure_cuda_dll_path()
    import ctranslate2
    from faster_whisper import WhisperModel

    device = config.device
    compute_type = config.compute_type
    if device == "auto":
        if ctranslate2.get_cuda_device_count() > 0 and backend._cuda_dlls_present():
            device = "cuda"
            compute_type = compute_type or "float16"
        else:
            device = "cpu"
            compute_type = compute_type or "int8"
    else:
        compute_type = compute_type or "default"
    log(f"加载语音模型 {config.model} (device={device}, compute_type={compute_type})")
    # 优先读本地快照：联网检查在断网环境下会阻塞约 24 秒。
    return backend.load_whisper_model(
        config.model,
        device=device,
        compute_type=compute_type,
        download_root=config.download_root,
    )


# Shared text/validity/language helpers live in core/ (also used by server.py).
from core.language import LanguageTracker, detect_allowed_language  # noqa: E402
from core.languages import (  # noqa: E402
    SOURCE_LANGUAGE_ORDER,
    SUPPORTED_SOURCE_LANGUAGES,
    get_target_language,
    is_chinese_only_source,
    is_chinese_target,
    is_same_language,
    normalize_source_languages,
    should_simplify,
)
from core.prompts import (  # noqa: E402
    build_native_translation_prompt,
    build_proofread_system_prompt,
    proofread_user_prompt,
    retry_user_prompt,
    uses_native_translation_template,
)
from core.preview import PreviewLanguageGate, evaluate_draft  # noqa: E402
from core.net import apply_system_proxy  # noqa: E402
from core.text import (  # noqa: E402
    RepeatGuard,
    find_runaway_repetition as _find_runaway_repetition,
    is_valid_proofread as _is_valid_proofread,
    is_valid_translation as _is_valid_translation,
    localize_output,
    looks_like_hallucination as _looks_like_hallucination,
    to_simplified as _to_simplified,
    trim_runaway_repetition as _trim_runaway_repetition,
)

# Looping decodes are also saved here as 16 kHz mono WAV, so the exact input can
# be replayed offline against candidate decoder settings.
DEBUG_SEGMENT_DIR = os.path.join(PROJECT_ROOT, "debug_segments")


def _save_debug_segment(audio: np.ndarray, tag: str) -> None:
    """Write the exact segment handed to the decoder so it can be replayed."""
    try:
        os.makedirs(DEBUG_SEGMENT_DIR, exist_ok=True)
        name = "%s_%s_%.2fs.wav" % (
            time.strftime("%H%M%S"),
            tag,
            audio.size / float(SAMPLE_RATE),
        )
        path = os.path.join(DEBUG_SEGMENT_DIR, name)
        pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
        with wave.open(path, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(SAMPLE_RATE)
            handle.writeframes(pcm.tobytes())
        log(f"已保存复读片段（{audio.size / SAMPLE_RATE:.2f}s）：{path}")
    except Exception as exc:
        log(f"保存复读片段失败：{exc}")


_repeat_guard = RepeatGuard()
_lang_tracker = LanguageTracker(log_fn=log)


def _detect_allowed_language(model, audio: np.ndarray, allowed):
    return detect_allowed_language(model, audio, allowed, log_fn=log)


def transcribe_segments(model, audio: np.ndarray, config, tracker=None) -> list[dict]:
    """Decode one VAD utterance and keep whisper's natural sub-segment pieces.

    faster-whisper already splits a chunk into short sentence/clause segments
    (using its own timestamp tokens).  A movie commentary that cuts out most
    pauses often reaches us as one 8 s VAD chunk; joining all its segments
    into one string made that a single 8 s subtitle.  We keep each piece and
    its relative timing instead so the ASR worker can emit several short
    subtitle lines.  `raw` keeps the original segment.text (leading spaces
    for English) so transcribe() can rebuild the same plain transcript.
    """
    allowed = list(getattr(config, "languages", None) or [])
    language = config.language
    if allowed:
        if tracker is not None:
            language = tracker.choose(model, audio, allowed)
        else:
            language = _detect_allowed_language(model, audio, allowed)
        if language is None:
            return []
    segments, _ = model.transcribe(
        audio,
        language=language,
        beam_size=config.beam_size,
        vad_filter=False,
        condition_on_previous_text=False,
        # faster-whisper defaults temperature to [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
        # and re-decodes the whole segment at each step when the result fails
        # the compression-ratio or logprob check. On live audio that fires
        # often: a 6 s segment measured 1.13 s with the fallback chain versus
        # 0.27 s pinned at 0.0, for identical output.
        #
        # An earlier revision claimed the hallucination and repeat filters made
        # that chain redundant. That was wrong: a captured segment decoded to
        # 255 characters of one repeated phrase once the chain was pinned off.
        # The two knobs below are what actually suppress it, and they are
        # cheaper than the chain (0.29 s versus 1.18 s on that segment).
        temperature=0.0,
        no_repeat_ngram_size=backend.NO_REPEAT_NGRAM,
        repetition_penalty=backend.REPETITION_PENALTY,
        no_speech_threshold=config.no_speech_threshold,
        initial_prompt=config.initial_prompt,
        log_progress=False,
    )
    parts = []
    for segment in segments:
        piece = (segment.text or "").strip()
        if not piece:
            continue
        no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
        if no_speech > 0.6:
            log(f"忽略低置信语音段（no_speech={no_speech:.2f}）：{piece}")
            continue
        parts.append(
            {
                "text": piece,
                "raw": segment.text or "",
                "start": float(getattr(segment, "start", 0.0) or 0.0),
                "end": float(getattr(segment, "end", 0.0) or 0.0),
                "language": language,
            }
        )
    return parts


def transcribe(model, audio: np.ndarray, config, tracker=None) -> str:
    """Plain-text transcript (kept for tools); original spacing preserved."""
    parts = transcribe_segments(model, audio, config, tracker)
    return "".join(part["raw"] for part in parts).strip()


def _decode_preview_prefix(model, audio, language, config) -> tuple[str, float | None, float | None]:
    """Decode one in-progress prefix with the same ASR settings as final."""
    segments, _ = model.transcribe(
        audio,
        language=language,
        beam_size=config.beam_size,
        vad_filter=False,
        condition_on_previous_text=False,
        temperature=0.0,
        no_repeat_ngram_size=backend.NO_REPEAT_NGRAM,
        repetition_penalty=backend.REPETITION_PENALTY,
        no_speech_threshold=config.no_speech_threshold,
        initial_prompt=config.initial_prompt,
        log_progress=False,
    )
    kept = []
    for segment in segments:
        piece = (segment.text or "").strip()
        if not piece:
            continue
        no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
        if no_speech > 0.6:
            continue
        kept.append(segment)
    raw_text = "".join((segment.text or "") for segment in kept).strip()
    if not kept:
        return "", None, None
    avg_logprob = min(float(getattr(s, "avg_logprob", 0.0) or 0.0) for s in kept)
    no_speech_prob = max(float(getattr(s, "no_speech_prob", 0.0) or 0.0) for s in kept)
    return raw_text, avg_logprob, no_speech_prob


# A segment longer than this gets its energy envelope logged. That makes a
# repetition loop traceable to what the decoder was actually handed: the same
# character repeated after a long stretch of near-silence points at the VAD
# merging silence into the segment, while a flat sustained envelope means the
# speaker really was holding a sound and the loop is Whisper's own doing.
LONG_SEGMENT_S = 4.0
ENERGY_WINDOW_S = 0.5


def _energy_envelope(audio: np.ndarray) -> str:
    """Per-window RMS, so a long segment can be read at a glance."""
    window = max(1, int(SAMPLE_RATE * ENERGY_WINDOW_S))
    levels = []
    for start in range(0, len(audio), window):
        chunk = audio[start : start + window]
        levels.append(float(np.sqrt(np.mean(chunk ** 2))) if chunk.size else 0.0)
    return " ".join("%.4f" % value for value in levels)


def _vad_scan_interval(buffer_samples: int) -> float:
    """Seconds of new audio to gather before re-running the VAD.

    Silero was re-run over the whole buffer on every 100 ms block, which is
    quadratic in utterance length: measured 13.6 ms per call on a 10 s buffer,
    i.e. ~14% of a core burned continuously (~40% at the 30 s cap). While the
    utterance in progress is short the scan is cheap, so it still runs every
    block and latency is unchanged; longer buffers are scanned less often,
    which bounds the cost. The VAD sees the same audio either way, so the
    segmentation itself does not change.
    """
    seconds = buffer_samples / float(SAMPLE_RATE)
    if seconds < 4.0:
        return 0.0
    if seconds < 8.0:
        return 0.15
    return 0.25


def start_pipeline(model, translator, config, ui_push, blocks=None) -> None:
    audio_blocks: queue.Queue = blocks if blocks is not None else queue.Queue()
    segments: queue.Queue = queue.Queue()
    # Real-time drafts need only the newest in-progress prefix; drop old ones.
    previews: queue.Queue = queue.Queue(maxsize=1)
    model_lock = threading.Lock()
    seq_counter = itertools.count(1)

    capture = None
    if blocks is None:
        def spawn_capture(name: str = ""):
            name = name or ""
            if name.startswith(APP_PREFIX):
                spec = name[len(APP_PREFIX):]
                pid = resolve_app_pid(spec)
                worker = ProcessCapture(pid=pid, samplerate=SAMPLE_RATE, app_name=spec)
            elif name.startswith(EXT_PREFIX):
                worker = WsCapture(samplerate=SAMPLE_RATE)
            else:
                worker = LoopbackCapture(samplerate=SAMPLE_RATE, device_name=name)
            worker.start(audio_blocks.put)
            return worker

        requested = getattr(config, "audio_device", "") or ""
        try:
            capture = spawn_capture(requested)
        except Exception as exc:
            log(f"音频来源不可用（{requested}）：{exc}")
            ui_push("status", "音频来源不可用，已改用系统默认声音")
            capture = spawn_capture("")
        _CAPTURE["spawn"] = spawn_capture
        _CAPTURE["current"] = capture

    def vad_worker() -> None:
        buffer = np.empty(0, dtype=np.float32)
        max_samples = SAMPLE_RATE * 30
        pending_samples = 0
        level_sum = 0.0
        level_peak = 0.0
        level_blocks = 0
        last_level_report = time.monotonic()
        pending_seq = None
        pending_next_preview_s = PREVIEW_INTERVAL_S
        speech_until = 0.0
        while True:
            block = audio_blocks.get()
            # Rebuild the VAD settings each round so panel changes apply live.
            vad_options = backend.VadOptions(
                threshold=config.vad_threshold,
                min_speech_duration_ms=backend.VAD_OPTIONS.min_speech_duration_ms,
                max_speech_duration_s=config.vad_max_speech_s,
                min_silence_duration_ms=config.vad_min_silence_ms,
                speech_pad_ms=backend.VAD_OPTIONS.speech_pad_ms,
            )
            min_silence_samples = int(SAMPLE_RATE * config.vad_min_silence_ms / 1000)
            speech_pad_samples = int(SAMPLE_RATE * backend.VAD_OPTIONS.speech_pad_ms / 1000)
            ongoing_margin = min_silence_samples - speech_pad_samples
            # Report the input level every few seconds: this tells apart "no
            # audio is being captured" from "audio arrives but VAD filters it".
            block_rms = None
            if block.size:
                block_rms = float(np.sqrt(np.mean(block ** 2)))
                level_sum += block_rms
                level_peak = max(level_peak, float(np.max(np.abs(block))))
                level_blocks += 1
            now = time.monotonic()
            # Volume ball: only expose loudness while the VAD hears speech.
            # Ambient music / sound effects without speech must not grow the dot.
            if block_rms is not None:
                ui_push("level", block_rms if now <= speech_until else 0.0)
            if now - last_level_report >= 5.0:
                average = level_sum / level_blocks if level_blocks else 0.0
                log(f"输入电平：平均 RMS {average:.4f}，峰值 {level_peak:.4f}")
                level_sum = 0.0
                level_peak = 0.0
                level_blocks = 0
                last_level_report = now
            # Gentle auto-gain: quietly boost soft playback so the VAD can see
            # it, without touching already-loud material.
            if block.size:
                rms = float(np.sqrt(np.mean(block ** 2)))
                if rms > 1e-5:
                    gain = min(0.05 / rms, 6.0)
                    if gain > 1.2:
                        block = np.clip(block * gain, -1.0, 1.0).astype(np.float32)
            buffer = np.concatenate([buffer, block])
            if len(buffer) > max_samples:
                buffer = buffer[-max_samples:]
            pending_samples += block.size
            if pending_samples < int(SAMPLE_RATE * _vad_scan_interval(len(buffer))):
                continue
            pending_samples = 0
            try:
                found = backend.get_speech_timestamps(
                    buffer, vad_options, sampling_rate=SAMPLE_RATE
                )
            except Exception:
                found = []
            detected_at = time.monotonic()
            if found:
                # Hold the dot across short pauses/syllable gaps; the next VAD
                # scan is at most ~250 ms away.  The current block is pushed
                # immediately so the ball starts without waiting for the next one.
                speech_until = detected_at + SPEECH_LEVEL_HOLD_S
                if block_rms is not None:
                    ui_push("level", block_rms)
            emitted = 0
            ongoing = None
            for segment in found:
                start, end = int(segment["start"]), int(segment["end"])
                if end <= emitted:
                    continue
                if end > len(buffer) - ongoing_margin:
                    if end > start:
                        ongoing = (start, end)
                    continue
                # A preview allocates the seq for the in-progress utterance; its
                # final is always the next emitted segment, so reuse that seq.
                if pending_seq is not None:
                    seq = pending_seq
                else:
                    seq = next(seq_counter) * SEQ_STRIDE
                pending_seq = None
                piece = np.array(buffer[start:end], dtype=np.float32)
                if piece.size >= SAMPLE_RATE * LONG_SEGMENT_S:
                    # Diagnostic only, and the values are post auto-gain; that
                    # gain is capped at 6x and applied per 100 ms block, so the
                    # shape still separates silence from speech.
                    log(
                        "长片段 %.2fs 能量分布（每 %.1fs，增益后）：%s"
                        % (
                            piece.size / SAMPLE_RATE,
                            ENERGY_WINDOW_S,
                            _energy_envelope(piece),
                        )
                    )
                # The audio end was captured some samples before now. Approximate
                # the wall-clock capture time of that last sample so the latency
                # from spoken audio to the subtitle can be measured.
                audio_end_at = detected_at - max(0.0, (len(buffer) - end) / float(SAMPLE_RATE))
                segments.put((piece, audio_end_at, detected_at, seq))
                emitted = end
            if ongoing is not None:
                start, end = ongoing
                # Same in-progress utterance: keep its seq even if VAD nudges
                # the detected start boundary as more audio arrives. Only a new
                # utterance (pending is cleared by its final) gets a new seq.
                if pending_seq is None:
                    pending_seq = next(seq_counter) * SEQ_STRIDE
                    pending_next_preview_s = PREVIEW_INTERVAL_S
                duration_s = (end - start) / float(SAMPLE_RATE)
                if (
                    getattr(config, "subtitle_update_mode", "sentence") == "realtime"
                    and duration_s >= pending_next_preview_s
                ):
                    prefix = np.array(buffer[start:end], dtype=np.float32).copy()
                    if prefix.size:
                        try:
                            previews.put_nowait((pending_seq, prefix))
                        except queue.Full:
                            try:
                                previews.get_nowait()
                            except queue.Empty:
                                pass
                            try:
                                previews.put_nowait((pending_seq, prefix))
                            except queue.Full:
                                pass
                    pending_next_preview_s = (int(duration_s / PREVIEW_INTERVAL_S) + 1) * PREVIEW_INTERVAL_S
                    if pending_next_preview_s <= duration_s + 1e-6:
                        pending_next_preview_s = duration_s + PREVIEW_INTERVAL_S
            if emitted > 0:
                buffer = buffer[emitted:]

    def asr_worker() -> None:
        executor = ThreadPoolExecutor(max_workers=2)
        pending_lock = threading.RLock()
        pending_jobs: "OrderedDict[int, dict]" = OrderedDict()
        ordered_context = backend.OrderedTranslationContext()
        _RUNTIME_CONTEXT["ordered_context"] = ordered_context

        def report_metrics() -> None:
            METRICS.report(log)

        def drop_stale(job: dict) -> None:
            job["stale"] = True
            future = job.get("future")
            if future is not None:
                future.cancel()
            METRICS.count("backlog_dropped")
            METRICS.event("subtitle_dropped", seq=job["seq"], reason="backlog")
            ui_push("drop", job["seq"])
            log(
                f"翻译积压（上限 {MAX_PENDING_TRANSLATIONS} 个语音块），"
                f"丢弃较早的 seq={job['seq']}"
            )

        def drop_old_chunks_locked() -> None:
            """Keep at most MAX_PENDING_TRANSLATIONS VAD chunks pending.

            One chunk can now produce several subtitle lines; dropping by
            child count would lose the first lines of the chunk being added.
            Drop the oldest whole chunk instead so a chunk is never torn.
            """
            while True:
                chunk_ids = []
                for pending in pending_jobs.values():
                    chunk_id = pending.get("chunk_seq")
                    if chunk_id not in chunk_ids:
                        chunk_ids.append(chunk_id)
                if len(chunk_ids) < MAX_PENDING_TRANSLATIONS:
                    return
                oldest = chunk_ids[0]
                keys = [key for key, job in pending_jobs.items() if job.get("chunk_seq") == oldest]
                for key in keys:
                    old_job = pending_jobs.pop(key)
                    drop_stale(old_job)

        def on_partial_for(job: dict, last_partial: list):
            def on_partial(partial):
                if job.get("stale"):
                    return
                now = time.monotonic()
                if now - last_partial[0] < PARTIAL_INTERVAL_S:
                    return
                last_partial[0] = now
                if job.get("first_partial") is None:
                    job["first_partial"] = now - job["audio_end_at"]
                    METRICS.add_latency("first_partial", job["first_partial"])
                ui_push(
                    "line",
                    {
                        "seq": job["seq"],
                        "text": _trim_runaway_repetition(partial),
                        "pending": True,
                        "chunk": job.get("chunk_seq"),
                    },
                )
            return on_partial

        def on_done_for(job: dict):
            def on_done(future, _job=job):
                try:
                    translation = future.result()
                except Exception as exc:
                    log(f"翻译线程异常: {exc}")
                    translation = None
                with pending_lock:
                    if _job.get("stale"):
                        return
                    pending_jobs.pop(_job["seq"], None)
                _seq = _job["seq"]
                _text = _job["text"]
                now = time.monotonic()
                total_s = now - _job["audio_end_at"]
                translate_s = now - _job["asr_done"]
                display = None
                reason = None
                if not translation:
                    reason = "empty"
                else:
                    display = localize_output(translation, config.target_language)
                    if _looks_like_hallucination(display):
                        reason = "hallucination"
                        display = None
                    else:
                        # Source was trimmed already, but a loop can also be born
                        # in the translation itself.
                        display = _trim_runaway_repetition(display)
                        if not display:
                            reason = "repetition"
                        elif _repeat_guard.should_drop(display):
                            reason = "repeated_short"
                            display = None
                if display:
                    ordered_context.add(_seq, _text, display)
                    METRICS.count("translation_ok")
                    METRICS.add_latency("translation", translate_s)
                    METRICS.add_latency("total", total_s)
                    METRICS.event(
                        "subtitle",
                        seq=_seq,
                        ok=True,
                        asr_s=round(_job["asr_s"], 3),
                        translate_s=round(translate_s, 3),
                        total_s=round(total_s, 3),
                        first_partial_s=(
                            round(_job["first_partial"], 3)
                            if _job.get("first_partial") is not None
                            else None
                        ),
                    )
                    ui_push("line", {"seq": _seq, "text": display, "pending": False, "chunk": _job.get("chunk_seq")})
                else:
                    # Keep the raw transcript instead of removing the line. A
                    # transient API failure should not erase what was said.
                    METRICS.count("translation_failed")
                    METRICS.add_latency("translation", translate_s)
                    METRICS.add_latency("total", total_s)
                    METRICS.event(
                        "subtitle",
                        seq=_seq,
                        ok=False,
                        reason=reason,
                        asr_s=round(_job["asr_s"], 3),
                        translate_s=round(translate_s, 3),
                        total_s=round(total_s, 3),
                    )
                    log(f"翻译未产出有效译文（{reason}），保留原文显示")
                    ui_push(
                        "line",
                        {"seq": _seq, "text": _text + "（翻译失败）", "pending": False, "chunk": _job.get("chunk_seq")},
                    )
                report_metrics()
            return on_done

        def submit_translation(job: dict) -> None:
            last_partial = [0.0]
            fut = executor.submit(
                translator.translate_with_fallback,
                job["text"],
                on_partial_for(job, last_partial),
                ordered_context.snapshot(job["seq"]),
                source_language=job.get("source_language"),
            )
            job["future"] = fut
            fut.add_done_callback(on_done_for(job))

        while True:
            audio, audio_end_at, vad_at, seq = segments.get()
            asr_started = time.monotonic()
            METRICS.count("asr_total")
            METRICS.add_latency("speech_end_to_vad", vad_at - audio_end_at)
            METRICS.add_latency("asr_queue", asr_started - vad_at)
            try:
                with model_lock:
                    raw_segments = transcribe_segments(model, audio, config, _lang_tracker)
            except Exception as exc:
                METRICS.count("asr_failed")
                log(f"识别失败: {exc}")
                continue
            asr_done = time.monotonic()
            METRICS.add_latency("asr", asr_done - asr_started)
            raw_segments = [s for s in raw_segments if s.get("text")]
            joined_text = "".join(s["text"] for s in raw_segments).strip()
            if not joined_text:
                METRICS.count("asr_failed")
                continue
            if _looks_like_hallucination(joined_text):
                METRICS.count("asr_failed")
                log(f"忽略疑似幻听字幕：{joined_text}")
                continue
            if _find_runaway_repetition(joined_text) is not None:
                # Keep the audio so this exact decode can be replayed offline.
                _save_debug_segment(audio, "repeat")
            # A loop can leave a normal opening behind the flood, so trim rather
            # than drop outright; an all-loop line trims to "".
            trimmed_joined = _trim_runaway_repetition(joined_text)
            if not trimmed_joined:
                METRICS.count("asr_failed")
                log("整段为复读幻觉，已丢弃")
                continue
            if trimmed_joined != joined_text:
                # Rare decoder loop: fall back to the old single trimmed line.
                fallback_lang = raw_segments[0].get("language") if raw_segments else None
                parts = [{"text": trimmed_joined, "start": 0.0, "end": len(audio) / SAMPLE_RATE, "language": fallback_lang}]
            else:
                parts = [
                    {"text": s["text"].strip(), "start": s["start"], "end": s["end"], "language": s.get("language")}
                    for s in raw_segments
                    if s["text"].strip()
                ]
            if not parts:
                METRICS.count("asr_failed")
                continue
            METRICS.count("asr_ok")
            duration_s = len(audio) / SAMPLE_RATE
            log(
                f"识别 {duration_s:.2f}s（{len(parts)} 条）: "
                + " | ".join(p["text"] for p in parts)
            )

            # Each Whisper sentence segment becomes its own subtitle line, with
            # child seqs seq+0..seq+N-1 (VAD allocates base seqs by SEQ_STRIDE).
            # Raw text for all parts is shown immediately; each part then gets
            # its own translation job, exactly like a single-line utterance did.
            now = time.monotonic()
            for i, part in enumerate(parts):
                part["seq"] = seq + i
                ui_push("line", {"seq": part["seq"], "text": part["text"], "pending": True, "chunk": seq})
            METRICS.add_latency("first_text", now - audio_end_at)

            jobs = []
            with pending_lock:
                drop_old_chunks_locked()
                for part in parts:
                    job = {
                        "seq": part["seq"],
                        "chunk_seq": seq,
                        "text": part["text"],
                        "source_language": part.get("language"),
                        "audio_end_at": audio_end_at,
                        "asr_done": asr_done,
                        "asr_s": asr_done - asr_started,
                        "first_partial": None,
                        "stale": False,
                        "future": None,
                    }
                    pending_jobs[job["seq"]] = job
                    jobs.append(job)
                    METRICS.count("translation_total")
            for job in jobs:
                submit_translation(job)

    def preview_worker() -> None:
        # Per-utterance preview state: language gate + last raw/accepted text for
        # the same draft filter rules measured in the offline prototype.
        states: dict[int, dict] = {}
        while True:
            seq, prefix = previews.get()
            if getattr(config, "subtitle_update_mode", "sentence") != "realtime":
                continue
            state = states.get(seq)
            if state is None:
                state = {
                    "gate": PreviewLanguageGate(2),
                    "prev_raw": None,
                    "prev_accepted": None,
                }
                states[seq] = state
                if len(states) > 48:
                    for old_seq in list(states)[: len(states) - 48]:
                        states.pop(old_seq, None)
            try:
                allowed = list(getattr(config, "languages", None) or [])
                with model_lock:
                    if allowed:
                        detected = detect_allowed_language(model, prefix, allowed, log_fn=log)
                        language = state["gate"].update(detected)
                    else:
                        language = config.language
                    if language is None:
                        continue
                    raw_text, avg_logprob, no_speech_prob = _decode_preview_prefix(
                        model, prefix, language, config
                    )
                ev = evaluate_draft(
                    raw_text,
                    avg_logprob=avg_logprob,
                    no_speech_prob=no_speech_prob,
                    previous_raw_norm=state["prev_raw"],
                    previous_accepted_norm=state["prev_accepted"],
                )
                if ev.raw_updated:
                    state["prev_raw"] = ev.normalized
                if ev.accepted:
                    state["prev_accepted"] = ev.normalized
                    if getattr(config, "subtitle_update_mode", "sentence") == "realtime":
                        ui_push("draft", {"seq": seq, "text": ev.text})
            except Exception as exc:
                log(f"实时草稿解码失败：{exc}")

    def watchdog() -> None:
        while True:
            time.sleep(3)
            if capture is None:
                return
            if capture.error is not None:
                ui_push("status", f"音频捕获失败：{capture.error}")
                log(f"音频捕获失败: {capture.error}")
                return

    threading.Thread(target=vad_worker, name="vad", daemon=True).start()
    threading.Thread(target=asr_worker, name="asr", daemon=True).start()
    threading.Thread(target=preview_worker, name="preview", daemon=True).start()
    threading.Thread(target=watchdog, name="watchdog", daemon=True).start()
    if capture is not None:
        log(f"开始聆听（音频来源：{capture.device_name or '系统默认扬声器'}）")


def main() -> None:
    lower_gpu_scheduling_priority()
    proxy = apply_system_proxy()
    if proxy:
        log(f"检测到系统代理：{proxy}（网络请求将走它）")
    # One-time migration: move a legacy deepseek_api_key out of config.json.
    migrate_legacy_api_key()
    config = backend.Config()
    settings = load_settings()
    ollama_ctl.set_explicit_path(settings.get("ollama_exe"))
    engine = str(settings.get("engine") or config.translator or "deepseek").lower()
    if engine not in ("deepseek", "qwen"):
        engine = "deepseek"
    font_size = int(settings.get("font_size") or 16)
    legacy_opacity = float(settings.get("opacity") or 0.92)
    bg_opacity = float(settings.get("bg_opacity", legacy_opacity))
    line_opacity = float(settings.get("line_opacity", 1.0))
    text_opacity = float(settings.get("text_opacity", 1.0))
    raw_text_color = settings.get("text_color", "#ffffff")
    if isinstance(raw_text_color, (int, float)):  # older settings stored a grey level
        level = max(0, min(255, int(raw_text_color)))
        text_color = "#%02x%02x%02x" % (level, level, level)
    else:
        text_color = str(raw_text_color)
    raw_languages = settings.get("languages")
    if isinstance(raw_languages, list):
        languages = normalize_source_languages(raw_languages)
    else:
        legacy = str(settings.get("language") or "auto")
        languages = [legacy] if legacy in SUPPORTED_SOURCE_LANGUAGES else []
    config.languages = languages
    config.language = None
    raw_scene = str(settings.get("scene") or "general")
    scene = raw_scene if raw_scene in backend.TRANSLATION_SCENES else "general"
    saved_scene_prompts = settings.get("scene_prompts")
    scene_prompts = {}
    for scene_id, spec in backend.TRANSLATION_SCENES.items():
        saved = (
            saved_scene_prompts.get(scene_id)
            if isinstance(saved_scene_prompts, dict)
            else None
        )
        scene_prompts[scene_id] = saved if isinstance(saved, str) else spec["prompt"]
    config.scene = scene
    config.scene_prompt = scene_prompts[scene]
    frame_style = str(settings.get("frame_style") or "rounded")
    if frame_style not in FRAME_STYLES:
        frame_style = "rounded"
    subtitle_update_mode = str(settings.get("subtitle_update_mode") or "sentence")
    if subtitle_update_mode not in SUBTITLE_UPDATE_MODES:
        subtitle_update_mode = "sentence"
    config.subtitle_update_mode = subtitle_update_mode
    same_language_mode = str(settings.get("same_language_mode") or "direct").strip().lower()
    if same_language_mode not in SAME_LANGUAGE_MODES:
        same_language_mode = "direct"
    config.same_language_mode = same_language_mode
    audio_devices = build_audio_sources()
    audio_device = str(settings.get("audio_device") or "")
    config.audio_device = audio_device
    win_geometry = settings.get("win_geometry")
    config.translator = engine
    log(f"翻译引擎：{engine_display_name(engine, config.qwen_model)}")

    ui_queue: queue.Queue = queue.Queue()

    def ui_push(kind: str, payload) -> None:
        ui_queue.put((kind, payload))

    def sync_ollama(engine_name: str) -> None:
        try:
            if engine_name == "qwen":
                if not ollama_ctl.is_running():
                    ui_push("status", "正在启动本地翻译服务（Ollama）…")
                    ok, message = ollama_ctl.start()
                    log(f"Ollama start: {ok} ({message})")
                    if ok:
                        ui_push("status", "本地翻译已就绪。正在聆听系统声音…")
                    else:
                        ui_push("status", f"启动 Ollama 失败：{message}")
            else:
                ok, message = ollama_ctl.stop()
                log(f"Ollama stop: {ok} ({message})")
        except Exception as exc:
            log(f"Ollama 控制失败: {exc}")

    translator_ref: dict = {"translator": None}

    def on_settings_change(key: str, value) -> None:
        if key == "api_key":
            # The key is a secret: it goes to secrets.json, never config/settings/logs.
            new_key = str(value or "").strip()
            try:
                save_api_key(new_key)
            except Exception as exc:
                log(f"保存 API Key 到 secrets.json 失败: {exc}")
                ui_push("status", "保存 API Key 失败，请查看日志")
                return
            config.api_key = new_key
            translator = translator_ref.get("translator")
            if translator is not None:
                try:
                    translator.set_api_key(new_key)
                except Exception as exc:
                    log(f"更新 DeepSeek API Key 失败: {exc}")
                    ui_push("status", "API Key 已写入 secrets.json，但立即生效失败，请重启")
                    return
            log("DeepSeek API Key 已更新" if new_key else "DeepSeek API Key 已清空")
            ui_push(
                "status",
                "DeepSeek API Key 已保存并立即生效"
                if new_key
                else "DeepSeek API Key 已清空",
            )
            return
        settings[key] = value
        save_settings(settings)
        if key == "engine":
            config.translator = str(value)
            log(f"翻译引擎切换为 {engine_display_name(str(value), config.qwen_model)}")
            threading.Thread(
                target=sync_ollama, args=(str(value),), daemon=True
            ).start()
        elif key == "font_size":
            log(f"字体大小调整为 {value}")
        elif key == "languages":
            codes = normalize_source_languages(value)
            config.languages = codes
            config.language = None
            # The shortlist changed, so any remembered language is stale.
            _lang_tracker.reset()
            update_config_file(
                "whisper_language", codes[0] if len(codes) == 1 else ""
            )
            log(f"识别语言：{'、'.join(codes) if codes else '自动（全部语言）'}")
        elif key == "vad_threshold":
            config.vad_threshold = float(value)
            update_config_file("vad_threshold", float(value))
            log(f"切句灵敏度调整为 {value}")
        elif key == "min_silence_ms":
            config.vad_min_silence_ms = int(value)
            update_config_file("vad_min_silence_ms", int(value))
            log(f"静音切句时长调整为 {value} ms")
        elif key == "max_speech_s":
            config.vad_max_speech_s = float(value)
            update_config_file("vad_max_speech_s", float(value))
            log(f"最长句子调整为 {value} 秒")
        elif key == "beam_size":
            config.beam_size = int(value)
            update_config_file("whisper_beam_size", int(value))
            log(f"束搜索宽度调整为 {value}")
        elif key == "no_speech_threshold":
            config.no_speech_threshold = float(value)
            update_config_file("whisper_no_speech_threshold", float(value))
            log(f"无语音阈值调整为 {value}")
        elif key == "frame_style":
            log(f"翻译框样式切换为 {value}")
        elif key == "subtitle_update_mode":
            mode = str(value) if str(value) in SUBTITLE_UPDATE_MODES else "sentence"
            config.subtitle_update_mode = mode
            log(f"字幕更新方式切换为 {'实时更新（0.8s 前缀草稿）' if mode == 'realtime' else '整句更新'}")
        elif key == "same_language_mode":
            mode = str(value) if str(value) in SAME_LANGUAGE_MODES else "direct"
            config.same_language_mode = mode
            update_config_file("same_language_mode", mode)
            log(f"同语言处理切换为 {'同语模型校对' if mode == 'proofread' else '同语直出'}")
        elif key == "scene":
            config.scene = str(value)
            config.scene_prompt = str(overlay.scene_prompts.get(value, ""))
            log(f"翻译场景切换为 {value}")
        elif key == "scene_prompts":
            config.scene_prompt = str(
                (value or {}).get(getattr(config, "scene", "general"), "")
            )
            log("翻译场景提示词已更新")
        elif key == "target_language":
            config.target_language = str(value)
            update_config_file("target_language", str(value))
            # Do not feed the new target a context of translations in the old
            # language: start fresh after a target-language switch.
            ctx = _RUNTIME_CONTEXT.get("ordered_context")
            if ctx is not None:
                ctx.clear()
            translator = translator_ref.get("translator")
            if translator is not None:
                translator.context.clear()
            log(f"翻译目标语言切换为 {value}")
        elif key == "audio_device":
            name = str(value or "")
            config.audio_device = name
            spawn = _CAPTURE.get("spawn")
            old = _CAPTURE.get("current")
            if spawn:
                try:
                    new_worker = spawn(name)
                except Exception as exc:
                    log(f"切换音频来源失败: {exc}")
                    ui_push("status", f"切换音频来源失败：{exc}")
                    return
                if old is not None:
                    old.stop()
                _CAPTURE["current"] = new_worker
                log(f"音频来源切换为 {source_label(name)}")

    def refresh_audio_sources() -> None:
        try:
            overlay.set_audio_devices(build_audio_sources(), config.audio_device)
        except Exception as exc:
            log(f"刷新音频来源列表失败: {exc}")

    overlay = SubtitleOverlay(
        engine=engine,
        font_size=font_size,
        bg_opacity=bg_opacity,
        line_opacity=line_opacity,
        text_opacity=text_opacity,
        text_color=text_color,
        languages=languages,
        vad_threshold=config.vad_threshold,
        min_silence_ms=config.vad_min_silence_ms,
        max_speech_s=config.vad_max_speech_s,
        audio_device=audio_device,
        audio_devices=audio_devices,
        on_settings_change=on_settings_change,
        on_refresh_sources=refresh_audio_sources,
        win_geometry=win_geometry,
        frame_style=frame_style,
        beam_size=config.beam_size,
        no_speech_threshold=config.no_speech_threshold,
        api_key=config.api_key,
        scene=scene,
        scene_prompts=scene_prompts,
        scene_defs=backend.TRANSLATION_SCENES,
        target_language=config.target_language,
        local_model=config.qwen_model,
        subtitle_update_mode=subtitle_update_mode,
        same_language_mode=same_language_mode,
    )

    def poll_ui() -> None:
        try:
            while True:
                kind, payload = ui_queue.get_nowait()
                if kind == "line":
                    if isinstance(payload, dict):
                        overlay.push_line(
                            payload.get("text", ""),
                            seq=payload.get("seq"),
                            pending=bool(payload.get("pending")),
                            chunk=payload.get("chunk"),
                        )
                    else:
                        overlay.push_line(payload)
                elif kind == "draft":
                    if (isinstance(payload, dict)
                            and overlay.subtitle_update_mode == "realtime"):
                        overlay.set_draft(payload.get("text", ""), seq=payload.get("seq"))
                elif kind == "drop":
                    overlay.drop_line(payload)
                elif kind == "status":
                    overlay.set_status(payload)
                elif kind == "level":
                    overlay.set_level(payload)
        except queue.Empty:
            pass
        overlay.root.after(120, poll_ui)

    overlay.root.after(120, poll_ui)
    METRICS.event(
        "session_start",
        model=config.model,
        translator=engine,
        languages=list(config.languages),
        subtitle_update_mode=subtitle_update_mode,
    )

    def bootstrap() -> None:
        try:
            if config.translator == "qwen":
                ui_push("status", "正在启动本地翻译服务（Ollama）…")
                ok, message = ollama_ctl.start()
                log(f"Ollama start: {ok} ({message})")
                if not ok:
                    ui_push("status", f"启动 Ollama 失败：{message}")
            ui_push("status", "正在加载语音模型…")
            model = load_model(config)
            translator = SyncTranslator(config)
            translator_ref["translator"] = translator
            ui_push(
                "status",
                f"模型就绪（{config.model}）。正在聆听系统声音…",
            )
            start_pipeline(model, translator, config, ui_push)
        except Exception as exc:
            log(f"启动失败: {exc}")
            ui_push("status", f"启动失败：{exc}")

    threading.Thread(target=bootstrap, name="bootstrap", daemon=True).start()
    try:
        overlay.run()
    finally:
        # Persist one last latency/success summary before exiting.
        METRICS.report(log, force=True)
        # Shut down the local translation service if this app started it.
        ollama_ctl.stop_if_started_here()
        log("程序已退出")


if __name__ == "__main__":
    main()
