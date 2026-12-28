"""Local real-time ASR + DeepSeek translation server for the Edge live translator.

The Edge extension captures the active tab's audio and streams 16 kHz mono
Int16 PCM to this server over a WebSocket. This server:
  1. buffers the audio,
  2. segments speech with Silero VAD (bundled inside faster-whisper),
  3. transcribes each segment with faster-whisper (local),
  4. translates the text with the DeepSeek API,
  5. sends both the transcript and the translation back over the WebSocket.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
import wave
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import av
import ctranslate2
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps
from openai import AsyncOpenAI
from websockets.asyncio.server import serve

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import telemetry

log = logging.getLogger("live-translator")
METRICS = telemetry.Telemetry("server")

SAMPLE_RATE = 16000

# Decoder-loop suppression. A held vowel or a repeated syllable drives Whisper
# into emitting the same characters over and over. Both knobs are off by
# default; enabling them fixed a captured looping segment (255 chars -> 11,
# 1.18 s -> 0.29 s) and left six separate normal-speech segments
# byte-identical, so the false-positive cost measured nil. ngram=4 rather than
# 3 because it needs four repeated tokens to fire, which leaves ordinary
# repeated phrasing intact.
NO_REPEAT_NGRAM = 4
REPETITION_PENALTY = 1.1

# Previous (source, translation) pairs kept for terminology consistency. Each
# pair adds two messages to every request, so this trades prompt tokens and
# time-to-first-token against context.
CONTEXT_PAIRS = 3

# Keep at most this many pending translation tasks per WebSocket session.
# Older pending sentences are cancelled instead of letting latency grow forever.
MAX_PENDING_TRANSLATIONS = 4


def _ensure_cuda_dll_path() -> None:
    """Expose pip-installed cuBLAS/cuDNN DLLs to ctranslate2 on Windows."""
    if os.name != "nt":
        return
    nvidia_root = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
    search_dirs = [
        os.path.join(nvidia_root, "cublas", "bin"),
        os.path.join(nvidia_root, "cudnn", "bin"),
    ]
    path_entries = [p.lower() for p in os.environ.get("PATH", "").split(os.pathsep)]
    for directory in search_dirs:
        if not os.path.isdir(directory):
            continue
        try:
            os.add_dll_directory(directory)
        except Exception:
            pass
        if directory.lower() not in path_entries:
            os.environ["PATH"] = directory + os.pathsep + os.environ.get("PATH", "")


def load_whisper_model(name, device, compute_type, download_root):
    """Load a faster-whisper model, preferring the local snapshot.

    huggingface_hub checks the Hub for a newer revision on every load unless it
    is told not to. With no network that check blocks for ~24 s before falling
    back to the local snapshot (measured: 23.2 s vs 2.0 s with
    local_files_only=True), which made the desktop app look like it had become
    much slower to start. Try the cache first and only reach the network when
    the model genuinely is not downloaded yet.
    """
    try:
        return WhisperModel(
            name,
            device=device,
            compute_type=compute_type,
            download_root=download_root,
            local_files_only=True,
        )
    except Exception as exc:
        log.warning(
            "Local snapshot for '%s' not found (%s); downloading from the Hub.",
            name,
            type(exc).__name__,
        )
        return WhisperModel(
            name,
            device=device,
            compute_type=compute_type,
            download_root=download_root,
        )


def _cuda_dlls_present() -> bool:
    nvidia_root = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
    return os.path.exists(
        os.path.join(nvidia_root, "cublas", "bin", "cublas64_12.dll")
    ) and os.path.exists(os.path.join(nvidia_root, "cudnn", "bin", "cudnn64_9.dll"))

# VAD parameters for live audio (16 kHz mono).
VAD_OPTIONS = VadOptions(
    threshold=0.5,
    min_speech_duration_ms=250,
    max_speech_duration_s=12.0,
    min_silence_duration_ms=600,
    speech_pad_ms=120,
)

# Keep at most this much audio in the rolling buffer (must be comfortably
# longer than max_speech_duration_s so a long utterance is never lost).
MAX_BUFFER_SECONDS = 20

# Shared prompt/filter/config logic lives in core/ (single source of truth).
from core.config import Config, deepseek_extra_body, migrate_legacy_api_key  # noqa: E402
from core.languages import (  # noqa: E402
    SOURCE_LANGUAGE_ORDER,
    SUPPORTED_SOURCE_LANGUAGES,
    get_target_language,
    is_chinese_only_source,
    is_same_language,
    is_chinese_target,
    normalize_source_languages,
    should_simplify,
)
from core.net import apply_system_proxy  # noqa: E402
from core.prompts import (  # noqa: E402
    SIMPLIFIED_CHINESE_NOTE,
    SYSTEM_PROMPT,
    TRANSLATION_SCENES,
    build_native_translation_prompt,
    build_proofread_system_prompt,
    proofread_user_prompt,
    build_system_prompt,
    retry_user_prompt,
    uses_native_translation_template,
)
from core.text import (  # noqa: E402
    RepeatGuard,
    find_runaway_repetition,
    is_valid_proofread,
    is_valid_translation,
    localize_output,
    looks_like_chinese,
    looks_like_hallucination,
    looks_like_meta_reply,
    to_simplified,
    trim_runaway_repetition,
)

# Backward-compatible private aliases used by the desktop main and tools.
_looks_chinese = looks_like_chinese
_looks_like_meta_reply = looks_like_meta_reply
_find_runaway_repetition = find_runaway_repetition
_trim_runaway_repetition = trim_runaway_repetition


class OrderedTranslationContext:
    """Completed (source, translation) pairs keyed by utterance seq.

    Snapshots for a request are sorted by seq, so concurrent translations that
    finish out of order can no longer put a later sentence before an earlier
    one in the next prompt.
    """

    def __init__(self, max_pairs: int = CONTEXT_PAIRS, keep: int = 64) -> None:
        self.max_pairs = int(max_pairs)
        self.keep = int(keep)
        self._entries: dict[int, tuple[str, str]] = {}
        self._lock = threading.Lock()

    def snapshot(self, before_seq: int) -> list[tuple[str, str]]:
        with self._lock:
            ordered = [
                pair
                for seq, pair in sorted(self._entries.items())
                if seq < before_seq
            ]
        return ordered[-self.max_pairs:]

    def add(self, seq: int, source: str, translation: str) -> None:
        with self._lock:
            self._entries[seq] = (source, translation)
            if len(self._entries) > self.keep:
                for old in sorted(self._entries)[: len(self._entries) - self.keep]:
                    self._entries.pop(old, None)

    def clear(self) -> None:
        """Drop history, e.g. after switching the target language."""
        with self._lock:
            self._entries.clear()


class Translator:
    """Translates text via DeepSeek or a local Qwen endpoint (Ollama)."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.deepseek_client: AsyncOpenAI | None = None
        self.qwen_client: AsyncOpenAI | None = None
        self.context = deque(maxlen=CONTEXT_PAIRS)
        if config.api_key:
            self.deepseek_client = AsyncOpenAI(
                api_key=config.api_key,
                base_url=config.api_base,
                timeout=25.0,
                max_retries=1,
            )
        self.qwen_client = AsyncOpenAI(
            api_key="local",
            base_url=config.qwen_base_url,
            timeout=120.0,
            max_retries=1,
        )

    def _engine(self, requested: str | None) -> tuple[AsyncOpenAI | None, str, str]:
        engine = (requested or self.config.translator or "deepseek").strip().lower()
        if engine == "qwen":
            return self.qwen_client, self.config.qwen_model, "本地模型"
        return self.deepseek_client, self.config.deepseek_model, "DeepSeek"

    async def _complete(
        self, client: AsyncOpenAI, model: str, messages: list[dict]
    ) -> str:
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.0,
            max_tokens=300,
            extra_body=deepseek_extra_body(model),
        )
        content = response.choices[0].message.content
        return (content or "").strip()

    async def translate(
        self,
        text: str,
        engine: str | None = None,
        context: deque | None = None,
        source_language: str | None = None,
    ) -> str | None:
        target_language = self.config.target_language
        same_language = is_same_language(source_language, target_language) or (
            is_chinese_target(target_language)
            and (looks_like_chinese(text) or is_chinese_only_source(source_language))
        )
        mode = getattr(self.config, "same_language_mode", "direct")
        proofread = same_language and mode == "proofread"
        if same_language and not proofread:
            # Source is already the target language: pass it through without a
            # translation request (existing behaviour, now also en/ja/ko).
            log.info("translate: source already in %s, passthrough", target_language)
            return localize_output(text, target_language)
        client, model, label = self._engine(engine)
        if client is None:
            return None
        # When a caller passes a snapshot, it owns committing the new pair (the
        # ordered context in SubtitleWorker).  Only the legacy no-context path
        # mutates this shared deque, which would otherwise be a list snapshot.
        ctx = context if context is not None else self.context
        native_template = uses_native_translation_template(model)
        verb = "proofread" if proofread else "translate"

        def valid(candidate):
            if proofread:
                return is_valid_proofread(candidate, text, target_language)
            return is_valid_translation(candidate, text, target_language)

        try:
            started = time.monotonic()
            if proofread:
                user_prompt = proofread_user_prompt(target_language, text)
                if native_template:
                    messages = [{"role": "user", "content": user_prompt}]
                else:
                    messages = [
                        {"role": "system", "content": build_proofread_system_prompt(target_language)},
                        {"role": "user", "content": user_prompt},
                    ]
                translation = await self._complete(client, model, messages)
                if not valid(translation):
                    translation = await self._complete(client, model, messages)
            elif native_template:
                translation = await self._complete(
                    client, model,
                    [{"role": "user", "content": build_native_translation_prompt(target_language, text, ctx)}],
                )
                if not valid(translation):
                    translation = await self._complete(
                        client, model,
                        [{"role": "user", "content": build_native_translation_prompt(target_language, text)}],
                    )
            else:
                system = build_system_prompt(
                    target_language,
                    getattr(self.config, "scene_prompt", ""),
                )
                base_messages = [{"role": "system", "content": system}]
                for source, target in ctx:
                    base_messages.append({"role": "user", "content": source})
                    base_messages.append({"role": "assistant", "content": target})
                translation = await self._complete(
                    client, model, base_messages + [{"role": "user", "content": text}]
                )
                if not valid(translation):
                    retry_messages = [
                        {"role": "system", "content": system},
                        {"role": "user", "content": retry_user_prompt(target_language, text)},
                    ]
                    translation = await self._complete(client, model, retry_messages)
            elapsed = time.monotonic() - started
            if not valid(translation):
                snippet = (translation or "").strip()[:60]
                log.warning("%s produced no valid %s (got %r); keeping transcript", label, verb, snippet)
                return None
            translation = localize_output(translation, target_language)
            log.info("%s %s %.2fs for %d chars", label, verb, elapsed, len(text))
            if context is None and translation != text.strip():
                ctx.append((text, translation))
            return translation
        except Exception as exc:  # keep the live stream alive on API errors
            log.warning("%s %s failed: %s", label, verb, exc)
        return None

class SubtitleWorker:
    """Serializes transcription + translation for one WebSocket connection."""

    def __init__(
        self,
        ws,
        model: WhisperModel,
        translator: Translator,
        config: Config,
        session: dict,
    ) -> None:
        self.ws = ws
        self.model = model
        self.translator = translator
        self.config = config
        self.session = session
        self.ordered_context = OrderedTranslationContext()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.seq = 0
        self._translate_sem = asyncio.Semaphore(3)
        self._tasks: "OrderedDict[int, asyncio.Task]" = OrderedDict()

    async def send(self, text: str, translation: str | None, seq: int) -> None:
        try:
            await self.ws.send(
                json.dumps(
                    {
                        "type": "subtitle",
                        "seq": seq,
                        "text": text,
                        "translation": translation,
                    },
                    ensure_ascii=False,
                )
            )
        except Exception:
            pass

    async def send_notice(self, text: str) -> None:
        try:
            await self.ws.send(
                json.dumps({"type": "subtitle-notice", "text": text}, ensure_ascii=False)
            )
        except Exception:
            pass

    def _transcribe_sync(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(
            audio,
            language=self.session.get("language"),
            beam_size=self.config.beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            # See desktop/main.py: the default temperature list escalates
            # 0.0 -> 1.0 and re-decodes the segment at every step that fails the
            # compression-ratio or logprob check, which on live audio costs
            # several times the single greedy pass for the same text.
            temperature=0.0,
            # Both are off by default in faster-whisper and both suppress the
            # decoder loop a held vowel triggers; see NO_REPEAT_NGRAM above.
            no_repeat_ngram_size=NO_REPEAT_NGRAM,
            repetition_penalty=REPETITION_PENALTY,
            no_speech_threshold=self.config.no_speech_threshold,
            initial_prompt=self.config.initial_prompt,
            log_progress=False,
        )
        return _trim_runaway_repetition(
            "".join(segment.text for segment in segments).strip()
        )

    async def _transcribe(self, audio: np.ndarray) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_transcribe_executor, self._transcribe_sync, audio)

    def _forget_task(self, seq: int, task) -> None:
        if self._tasks.get(seq) is task:
            self._tasks.pop(seq, None)

    async def run(self) -> None:
        while True:
            audio, audio_end_at, vad_at = await self.queue.get()
            asr_started = time.monotonic()
            METRICS.count("asr_total")
            METRICS.add_latency("speech_end_to_vad", vad_at - audio_end_at)
            METRICS.add_latency("asr_queue", asr_started - vad_at)
            try:
                text = await self._transcribe(audio)
            except Exception as exc:  # never let one bad segment kill the worker
                METRICS.count("asr_failed")
                log.error("Transcription failed for a %.2fs segment: %s", len(audio) / SAMPLE_RATE, exc)
                continue
            asr_done = time.monotonic()
            asr_elapsed = asr_done - asr_started
            METRICS.add_latency("asr", asr_elapsed)
            log.info(
                "ASR %.2fs audio -> %.2fs -> %r",
                len(audio) / SAMPLE_RATE,
                asr_elapsed,
                text,
            )
            if not text:
                METRICS.count("asr_failed")
                continue
            METRICS.count("asr_ok")
            METRICS.add_latency("first_text", time.monotonic() - audio_end_at)
            # Show the raw transcript immediately, then the translation.
            self.seq += 1
            seq = self.seq
            await self.send(text, None, seq)
            # Bound the translation backlog. Cancel the oldest pending task so
            # the newest subtitles do not wait behind an ever-growing queue.
            while len(self._tasks) >= MAX_PENDING_TRANSLATIONS:
                old_seq, old_task = self._tasks.popitem(last=False)
                if old_task.done():
                    continue
                old_task.cancel()
                METRICS.count("backlog_dropped")
                METRICS.event("subtitle_dropped", seq=old_seq, reason="backlog")
                log.warning(
                    "Translation backlog > %d; dropped older seq=%d",
                    MAX_PENDING_TRANSLATIONS,
                    old_seq,
                )
                await self.send_notice("翻译请求积压，已跳过较早字幕的翻译。")
            METRICS.count("translation_total")
            task = asyncio.create_task(
                self._translate_and_send(text, seq, audio_end_at, asr_done, asr_elapsed)
            )
            self._tasks[seq] = task
            task.add_done_callback(lambda done, _seq=seq: self._forget_task(_seq, done))

    async def _translate_and_send(
        self,
        text: str,
        seq: int,
        audio_end_at: float,
        asr_done: float,
        asr_s: float,
    ) -> None:
        try:
            async with self._translate_sem:
                translation = await self.translator.translate(
                    text,
                    self.session.get("translator"),
                    self.ordered_context.snapshot(seq),
                    source_language=self.session.get("language"),
                )
            if translation:
                # Same guard as the transcript: a loop in the source can make
                # the model repeat itself too.
                translation = _trim_runaway_repetition(translation) or None
            now = time.monotonic()
            translate_s = now - asr_done
            total_s = now - audio_end_at
            METRICS.add_latency("translation", translate_s)
            METRICS.add_latency("total", total_s)
            if translation:
                self.ordered_context.add(seq, text, translation)
                METRICS.count("translation_ok")
                METRICS.event(
                    "subtitle",
                    seq=seq,
                    ok=True,
                    asr_s=round(asr_s, 3),
                    translate_s=round(translate_s, 3),
                    total_s=round(total_s, 3),
                )
                log.info("translation: %s", translation)
            else:
                METRICS.count("translation_failed")
                METRICS.event(
                    "subtitle",
                    seq=seq,
                    ok=False,
                    reason="empty_or_invalid",
                    asr_s=round(asr_s, 3),
                    translate_s=round(translate_s, 3),
                    total_s=round(total_s, 3),
                )
            await self.send(text, translation, seq)
            METRICS.report(log.info)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            METRICS.count("translation_failed")
            METRICS.event("subtitle", seq=seq, ok=False, reason="error")
            log.warning("Translation task failed: %s", exc)
            await self.send(text, None, seq)


# A single worker thread keeps Whisper inference serialized and thread-safe.
_transcribe_executor = ThreadPoolExecutor(max_workers=1)


# NOTE: ASR input used to be boosted to a target RMS here. It was removed after
# measuring that it changes nothing: Whisper's log-mel features are normalised
# against their own maximum (a relative dynamic range), so a pure gain cancels
# out. Verified on speech decaying from RMS 0.05 to 0.0005 - byte-identical
# transcripts with and without it. Dropping it also stops quiet noise and
# silence from being amplified up to 20x on the way into the decoder.
#
# The separate auto-gain in desktop/main.py's VAD worker is kept: that one sits
# *before* Silero and was measured to matter (without it a quiet utterance is
# never detected as speech at all).


async def handle_session(ws, model: WhisperModel, translator: Translator, config: Config) -> None:
    buffer = np.empty(0, dtype=np.float32)
    base = 0  # absolute stream sample index of buffer[0]
    last_emitted = 0  # absolute sample index up to which we have emitted subtitles

    vad_options = VadOptions(
        threshold=config.vad_threshold,
        min_speech_duration_ms=VAD_OPTIONS.min_speech_duration_ms,
        max_speech_duration_s=config.vad_max_speech_s,
        min_silence_duration_ms=config.vad_min_silence_ms,
        speech_pad_ms=VAD_OPTIONS.speech_pad_ms,
    )

    min_silence_samples = int(SAMPLE_RATE * vad_options.min_silence_duration_ms / 1000)
    speech_pad_samples = int(SAMPLE_RATE * vad_options.speech_pad_ms / 1000)
    # A completed segment always ends at least (min_silence - pad) samples before
    # the buffer end; anything closer than that is still-open speech and must be
    # skipped so we do not cut mid-sentence.
    ongoing_margin = min_silence_samples - speech_pad_samples

    session = {"language": config.language, "translator": config.translator}
    worker = SubtitleWorker(ws, model, translator, config, session)
    worker_task = asyncio.create_task(worker.run())

    debug_wav = None
    if config.debug_audio:
        try:
            debug_wav = wave.open(config.debug_audio_path, "wb")
            debug_wav.setnchannels(1)
            debug_wav.setsampwidth(2)
            debug_wav.setframerate(SAMPLE_RATE)
            log.info("Saving received audio to %s", config.debug_audio_path)
        except Exception as exc:
            log.warning("Could not open debug audio file: %s", exc)
            debug_wav = None

    total_samples = 0
    last_report = 0
    input_rate = SAMPLE_RATE
    resampler = None
    try:
        log.info("WebSocket client connected")
        await ws.send(json.dumps({"type": "ready"}))
        async for message in ws:
            if not isinstance(message, (bytes, bytearray)):
                try:
                    control = json.loads(message)
                except Exception:
                    continue
                if control.get("type") == "hello":
                    try:
                        rate = int(control.get("sampleRate") or SAMPLE_RATE)
                    except (TypeError, ValueError):
                        rate = SAMPLE_RATE
                    input_rate = rate if rate > 0 else SAMPLE_RATE
                    if input_rate != SAMPLE_RATE:
                        resampler = av.AudioResampler(
                            format="s16", layout="mono", rate=SAMPLE_RATE
                        )
                    else:
                        resampler = None
                    log.info(
                        "client hello: capture rate=%s Hz (resample to %s Hz: %s)",
                        input_rate,
                        SAMPLE_RATE,
                        "yes" if resampler is not None else "no",
                    )
                elif control.get("type") == "config":
                    language = (control.get("language") or "").strip() or None
                    session["language"] = language
                    translator = (control.get("translator") or "").strip().lower()
                    if translator in ("deepseek", "qwen"):
                        session["translator"] = translator
                    log.info(
                        "session config: language=%s translator=%s",
                        language or "auto",
                        session["translator"],
                    )
                continue
            raw = bytes(message)
            pcm = np.frombuffer(raw, dtype=np.int16)
            if resampler is not None and pcm.size:
                frame = av.AudioFrame.from_ndarray(
                    pcm.reshape(1, -1), format="s16", layout="mono"
                )
                frame.sample_rate = input_rate
                converted = [
                    out.to_ndarray().reshape(-1) for out in resampler.resample(frame)
                ]
                pcm = (
                    np.concatenate(converted).astype(np.int16)
                    if converted
                    else np.empty(0, dtype=np.int16)
                )
            if debug_wav is not None and pcm.size:
                debug_wav.writeframes(pcm.tobytes())
            chunk = pcm.astype(np.float32) / 32768.0
            buffer = np.concatenate([buffer, chunk])

            total_samples += chunk.size
            if total_samples - last_report >= SAMPLE_RATE * 5:
                chunk_rms = float(np.sqrt(np.mean(chunk**2))) if chunk.size else 0.0
                log.info(
                    "received %.1fs audio (chunk RMS %.4f)",
                    total_samples / SAMPLE_RATE,
                    chunk_rms,
                )
                last_report = total_samples

            max_samples = MAX_BUFFER_SECONDS * SAMPLE_RATE
            if len(buffer) > max_samples:
                drop = len(buffer) - max_samples
                buffer = buffer[drop:]
                base += drop

            if buffer.size == 0:
                continue

            segments = get_speech_timestamps(buffer, vad_options, sampling_rate=SAMPLE_RATE)
            vad_at = time.monotonic()
            for segment in segments:
                start = int(segment["start"])
                end = int(segment["end"])
                if end > len(buffer) - ongoing_margin:
                    continue  # still-open speech at the tail of the buffer
                abs_end = base + end
                if abs_end <= last_emitted:
                    continue
                audio = np.array(buffer[start:end], dtype=np.float32)
                rms = float(np.sqrt(np.mean(audio**2))) if audio.size else 0.0
                log.info("VAD segment %.2fs (RMS %.4f)", len(audio) / SAMPLE_RATE, rms)
                # Approx. wall-clock time of the utterance's final sample (the
                # remaining samples in the buffer arrived after it).
                audio_end_at = vad_at - max(0.0, (len(buffer) - end) / float(SAMPLE_RATE))
                await worker.queue.put((audio, audio_end_at, vad_at))
                last_emitted = abs_end

            keep = last_emitted - base
            if keep > 0:
                buffer = buffer[keep:]
                base = last_emitted
    finally:
        worker_task.cancel()
        METRICS.report(log.info, force=True)
        if debug_wav is not None:
            try:
                debug_wav.close()
                log.info(
                    "Debug audio (%d samples) saved to %s",
                    total_samples,
                    config.debug_audio_path,
                )
            except Exception:
                pass
        log.info("WebSocket client disconnected")


async def main() -> None:
    proxy = apply_system_proxy()
    if proxy:
        print(f"[system-proxy] using {proxy}", flush=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _ensure_cuda_dll_path()
    migrate_legacy_api_key()
    config = Config()

    device = config.device
    compute_type = config.compute_type
    if device == "auto":
        if ctranslate2.get_cuda_device_count() > 0 and _cuda_dlls_present():
            device = "cuda"
            compute_type = compute_type or "float16"
        else:
            device = "cpu"
            compute_type = compute_type or "int8"
    else:
        compute_type = compute_type or "default"

    if not config.api_key:
        log.warning(
            "DEEPSEEK_API_KEY is not set; translation will be skipped. "
            'Set it with: setx DEEPSEEK_API_KEY "sk-..." (then reopen the terminal).'
        )

    log.info(
        "Loading faster-whisper model '%s' (device=%s, compute_type=%s)...",
        config.model,
        device,
        compute_type,
    )
    model = load_whisper_model(
        config.model,
        device=device,
        compute_type=compute_type,
        download_root=config.download_root,
    )
    translator = Translator(config)

    log.info("Model loaded. Listening on ws://%s:%s", config.host, config.port)
    async with serve(
        lambda ws: handle_session(ws, model, translator, config),
        config.host,
        config.port,
    ):
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
