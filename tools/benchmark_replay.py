#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""真实素材回放基准：流式 VAD 切句 -> faster-whisper 识别。

用法（不加参数会使用 debug_segments/*.wav 和项目根目录的 测试视频.mp4）：
    .venv\\Scripts\\python.exe tools\\benchmark_replay.py
    .venv\\Scripts\\python.exe tools\\benchmark_replay.py 测试视频.mp4 --limit-seconds 20
    .venv\\Scripts\\python.exe tools\\benchmark_replay.py debug_segments\\xxx.wav --translate

它不运行 GUI，也不连接音频设备：解码文件后用与在线链路相同的 100 ms 块、
Silero VAD 和同参数 transcribe 逐段计时。输出 VAD 等待、ASR 的 p50/p95、RTF，
以及“从语音结束到可用文本/译文”的估算。--translate 会真实调用当前翻译引擎，
可能产生 API 费用（默认关闭）。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

import numpy as np

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "server"))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "desktop"))

import server as backend
from telemetry import percentile

SAMPLE_RATE = 16000
BLOCK_SAMPLES = SAMPLE_RATE // 10  # 100 ms, same as the live pipeline


def _resolve_device(config):
    import ctranslate2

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
    return device, compute_type


def _load_audio(path: str, limit_seconds: float | None = None) -> np.ndarray:
    from faster_whisper.audio import decode_audio

    audio = decode_audio(path, sampling_rate=SAMPLE_RATE)
    audio = np.asarray(audio, dtype=np.float32)
    if limit_seconds and limit_seconds > 0:
        audio = audio[: int(limit_seconds * SAMPLE_RATE)]
    return audio


def _segment_stream(audio: np.ndarray, config):
    """Feed 100 ms blocks from the decoded file through Silero VAD offline.

    Returned pieces carry the trailing audio time (vad_wait_s): in a live
    stream that audio must arrive after speech ends before VAD emits a segment.
    """
    from faster_whisper.vad import get_speech_timestamps
    from faster_whisper.vad import VadOptions

    vad_options = VadOptions(
        threshold=config.vad_threshold,
        min_speech_duration_ms=backend.VAD_OPTIONS.min_speech_duration_ms,
        max_speech_duration_s=config.vad_max_speech_s,
        min_silence_duration_ms=config.vad_min_silence_ms,
        speech_pad_ms=backend.VAD_OPTIONS.speech_pad_ms,
    )
    ongoing_margin = int(SAMPLE_RATE * (config.vad_min_silence_ms - backend.VAD_OPTIONS.speech_pad_ms) / 1000)
    buffer = np.empty(0, dtype=np.float32)
    pieces = []

    def feed(block):
        nonlocal buffer
        buffer = np.concatenate([buffer, block])
        found = get_speech_timestamps(buffer, vad_options, sampling_rate=SAMPLE_RATE)
        emitted = 0
        for segment in found:
            start, end = int(segment["start"]), int(segment["end"])
            if end > len(buffer) - ongoing_margin or end <= emitted:
                continue
            pieces.append({
                "audio": np.array(buffer[start:end], dtype=np.float32),
                "vad_wait_s": max(0.0, (len(buffer) - end) / SAMPLE_RATE),
            })
            emitted = end
        if emitted > 0:
            buffer = buffer[emitted:]

    for offset in range(0, len(audio), BLOCK_SAMPLES):
        block = audio[offset: offset + BLOCK_SAMPLES]
        if block.size:
            feed(block)
    # Close a sentence that ends exactly at EOF: feed the silence a live stream
    # would have received next, so VAD can emit the final segment.
    tail = np.zeros(ongoing_margin + BLOCK_SAMPLES, dtype=np.float32)
    for offset in range(0, len(tail), BLOCK_SAMPLES):
        feed(tail[offset: offset + BLOCK_SAMPLES])
    return pieces


def _transcribe_piece(model, audio: np.ndarray, config, language: str | None) -> str:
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
    return backend._trim_runaway_repetition(
        "".join((seg.text or "") for seg in segments).strip()
    )


def _stats_ms(values):
    if not values:
        return {"n": 0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "n": len(values),
        "p50": round(percentile(values, 0.50) * 1000, 1),
        "p95": round(percentile(values, 0.95) * 1000, 1),
        "max": round(max(values) * 1000, 1),
    }


def benchmark_file(path, model, config, args, translator=None):
    decoded = time.monotonic()
    audio = _load_audio(path, args.limit_seconds)
    decode_s = time.monotonic() - decoded
    pieces = _segment_stream(audio, config)
    asr_times = []
    asr_durations = []
    vad_waits = []
    estimated_text = []
    estimated_translation = []
    details = []
    for index, piece in enumerate(pieces, 1):
        started = time.monotonic()
        text = _transcribe_piece(model, piece["audio"], config, args.language)
        asr_s = time.monotonic() - started
        if not text:
            continue
        asr_times.append(asr_s)
        asr_durations.append(len(piece["audio"]) / SAMPLE_RATE)
        vad_waits.append(piece["vad_wait_s"])
        est_text = piece["vad_wait_s"] + asr_s
        estimated_text.append(est_text)
        detail = {
            "index": index,
            "audio_s": round(len(piece["audio"]) / SAMPLE_RATE, 2),
            "asr_s": round(asr_s, 3),
            "vad_wait_s": round(piece["vad_wait_s"], 3),
            "estimated_end_to_text_s": round(est_text, 3),
            "text": text[:160],
        }
        if translator is not None:
            t0 = time.monotonic()
            translated = translator.translate(text)
            tr_s = time.monotonic() - t0
            detail["translation_s"] = round(tr_s, 3)
            detail["translation_ok"] = bool(translated)
            if translated:
                estimated_translation.append(piece["vad_wait_s"] + asr_s + tr_s)
        details.append(detail)

    def rtf(vals):
        if not vals:
            return None
        return round(float(np.median(vals)), 2)

    asr_rtf = [t / d for t, d in zip(asr_times, asr_durations) if d > 0]
    summary = {
        "file": os.path.abspath(path),
        "model": config.model,
        "audio_seconds": round(len(audio) / SAMPLE_RATE, 2),
        "decode_s": round(decode_s, 2),
        "segments": len(pieces),
        "kept_segments": len(asr_times),
        "asr_ms": _stats_ms(asr_times),
        "vad_wait_ms": _stats_ms(vad_waits),
        "estimated_end_to_text_ms": _stats_ms(estimated_text),
        "asr_rtf_median": rtf(asr_rtf),
        "estimated_end_to_translation_ms": _stats_ms(estimated_translation) if translator is not None else None,
        "details": details if args.verbose else [],
    }
    return summary


def _default_inputs():
    candidates = sorted(glob.glob(os.path.join(PROJECT_ROOT, "debug_segments", "*.wav")))
    video = os.path.join(PROJECT_ROOT, "测试视频.mp4")
    if os.path.isfile(video):
        candidates.append(video)
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("inputs", nargs="*", help="要回放的音频/视频文件；默认使用 debug_segments/*.wav + 测试视频.mp4")
    parser.add_argument("--limit-seconds", type=float, default=None, help="只回放每个文件的前 N 秒（快速测）")
    parser.add_argument("--language", default=None, help="识别语言（ja/en/zh/ko）；默认自动")
    parser.add_argument("--model", default=None, help="覆盖 whisper 模型，如 large-v3-turbo")
    parser.add_argument("--device", default=None, help="cpu / cuda，默认用 config.json")
    parser.add_argument("--translate", action="store_true", help="同时调用翻译引擎（可能产生 API 费用）")
    parser.add_argument("--json-out", default=None, help="把汇总 JSON 写到文件")
    parser.add_argument("--verbose", action="store_true", help="在 JSON 里包含每段文本与计时")
    args = parser.parse_args()

    inputs = args.inputs or _default_inputs()
    if not inputs:
        print("没有找到可回放的素材：请传入文件路径，或先准备 debug_segments/*.wav / 测试视频.mp4")
        return 2
    for path in inputs:
        if not os.path.isfile(path):
            print("找不到文件：%s" % path)
            return 2

    config = backend.Config()
    if args.model:
        config.model = args.model
    if args.device:
        config.device = args.device
    backend._ensure_cuda_dll_path()
    device, compute_type = _resolve_device(config)
    print("模型：%s (%s / %s)" % (config.model, device, compute_type))
    started = time.monotonic()
    model = backend.load_whisper_model(config.model, device=device, compute_type=compute_type, download_root=config.download_root)
    print("模型加载 %.1fs；开始回放 %d 个文件" % (time.monotonic() - started, len(inputs)))

    translator = None
    if args.translate:
        import main as desktop_main
        translator = desktop_main.SyncTranslator(config)
        if (config.translator or "").lower() == "deepseek" and not config.api_key:
            print("警告：没有配置 DeepSeek API Key，翻译会失败。")

    summaries = []
    for path in inputs:
        summary = benchmark_file(path, model, config, args, translator)
        summaries.append(summary)
        print("\n%s" % os.path.basename(path))
        print("  音频 %.1fs · %d 段 · ASR p50 %.0fms / p95 %.0fms · RTF %.2f" % (
            summary["audio_seconds"], summary["segments"],
            summary["asr_ms"]["p50"], summary["asr_ms"]["p95"],
            summary["asr_rtf_median"] or 0.0))
        print("  语音结束→可用文本 估算 p50 %.0fms / p95 %.0fms" % (
            summary["estimated_end_to_text_ms"]["p50"],
            summary["estimated_end_to_text_ms"]["p95"]))
        if translator is not None:
            print("  语音结束→译文 估算 p50 %.0fms / p95 %.0fms" % (
                summary["estimated_end_to_translation_ms"]["p50"],
                summary["estimated_end_to_translation_ms"]["p95"]))
        if args.verbose:
            for item in summary["details"]:
                print("   #%d %.2fs audio | ASR %.2fs | %s" % (item["index"], item["audio_s"], item["asr_s"], item["text"][:60]))

    if args.json_out:
        out = os.path.abspath(args.json_out)
        with open(out, "w", encoding="utf-8") as handle:
            json.dump(summaries, handle, ensure_ascii=False, indent=2)
        print("\n汇总 JSON 已写入：%s" % out)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)