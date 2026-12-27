#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把本地视频（或音频）文件里的语音全部转成纯文本，保存为 .txt。

用法：
    .venv\\Scripts\\python.exe tools\\video_to_text.py "D:\\video.mp4"
    .venv\\Scripts\\python.exe tools\\video_to_text.py "D:\\video.mp4" -o D:\\out.txt
    .venv\\Scripts\\python.exe tools\\video_to_text.py "D:\\video.mp4" --language ja

输入直接交给 faster-whisper 的 decode_audio（内部用 PyAV/FFmpeg 解码），所以
mp4 / mkv / mov / avi / flv / mp3 / wav / m4a 等常见容器都能直接读，不需要事先
用 ffmpeg 抽音轨。

默认输出到输入同目录下的同名 .txt（UTF-8）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)
# 复用 server.py 里已经踩平的东西：Config（读 config.json 的模型/设备设置）、
# CUDA DLL 路径处理、以及复读检测与解码参数。
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, "server"))

import server as backend  # noqa: E402


# Shared hallucination filter and Simplified conversion live in core.text.
from core.text import looks_like_hallucination as _looks_like_hallucination  # noqa: E402
from core.text import to_simplified as _to_simplified  # noqa: E402


def _load_fixes(path: str) -> list:
    """读取纠错表：每行 错误=正确，空行和 # 注释会被忽略。"""
    fixes = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                wrong, right = line.split("=", 1)
                wrong = wrong.strip()
                if wrong:
                    fixes.append((wrong, right.strip()))
    except Exception as exc:
        print("读取纠错表失败：%s" % exc)
    return fixes


def _apply_fixes(text: str, fixes: list) -> str:
    for wrong, right in fixes:
        if wrong in text:
            text = text.replace(wrong, right)
    return text


def _fmt_time(seconds: float) -> str:
    seconds = int(max(0.0, seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%02d:%02d" % (minutes, secs)


def _progress(done: float, total: float) -> None:
    """单行刷新进度；只在真正的终端里画，被重定向到文件时不刷屏。"""
    if total <= 0:
        return
    pct = min(100.0, max(0.0, done / total * 100.0))
    width = 24
    filled = int(width * pct / 100.0)
    bar = "#" * filled + "-" * (width - filled)
    sys.stdout.write(
        "\r[%s] %5.1f%%  %s / %s" % (bar, pct, _fmt_time(done), _fmt_time(total))
    )
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# 设备选择（与 server.py 的 main() 同一套规则）
# ---------------------------------------------------------------------------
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把本地视频/音频里的语音转成纯文本（输出 UTF-8 .txt）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("input", help="视频或音频文件路径")
    parser.add_argument("-o", "--output", help="输出 .txt 路径（默认与输入同名同目录）")
    parser.add_argument(
        "--language",
        default=None,
        help="指定语言代码（zh/en/ja/ko...）；默认自动检测",
    )
    parser.add_argument("--model", help="覆盖模型名，默认用 config.json 的 whisper_model")
    parser.add_argument("--device", help="cpu / cuda，默认用 config.json 的 whisper_device")
    parser.add_argument(
        "--timestamps",
        action="store_true",
        help="每行前加 [HH:MM:SS] 时间戳",
    )
    parser.add_argument(
        "--no-vad",
        action="store_true",
        help="关闭 VAD 过滤（默认开启，可跳过纯静音段）",
    )
    parser.add_argument(
        "--hotwords",
        default=None,
        help="逗号分隔的领域词汇表（人名/术语），可显著提升专有名词识别率，"
             "例如 --hotwords \"Opus,DeepSeek,大模型,核聚变\"",
    )
    parser.add_argument(
        "--fix-file",
        default=None,
        help="术语纠错表文件（每行 错误=正确，支持 # 注释）。用于修正同一主播"
             "反复出现的固定错词，例如 精卫天人=惊为天人",
    )
    parser.add_argument(
        "--keep-hallucination",
        action="store_true",
        help="不过滤 Whisper 的套话幻听（默认过滤）",
    )
    parser.add_argument(
        "--no-rep-guard",
        action="store_true",
        help="不截断解码器复读（默认截断）",
    )
    return parser


def main() -> int:
    args = _build_parser().parse_args()

    src = os.path.abspath(args.input)
    if not os.path.exists(src):
        print("找不到文件：%s" % src)
        return 2
    if os.path.isdir(src):
        print("这是一个目录，请传具体的视频文件：%s" % src)
        return 2

    out_path = args.output or os.path.splitext(src)[0] + ".txt"
    out_path = os.path.abspath(out_path)

    config = backend.Config()
    if args.model:
        config.model = args.model
    if args.device:
        config.device = args.device

    backend._ensure_cuda_dll_path()
    device, compute_type = _resolve_device(config)

    from faster_whisper import WhisperModel

    print("输入   : %s" % src)
    print("输出   : %s" % out_path)
    print("模型   : %s (%s / %s)" % (config.model, device, compute_type))
    print("语言   : %s" % (args.language or "自动检测"))
    print()

    load_start = time.monotonic()
    model = backend.load_whisper_model(
        config.model,
        device=device,
        compute_type=compute_type,
        download_root=config.download_root,
    )
    print("模型加载完成（%.1fs）" % (time.monotonic() - load_start))

    vad_parameters = backend.VadOptions(
        threshold=config.vad_threshold,
        min_speech_duration_ms=250,
        max_speech_duration_s=config.vad_max_speech_s,
        min_silence_duration_ms=config.vad_min_silence_ms,
        speech_pad_ms=120,
    )

    started = time.monotonic()
    segments, info = model.transcribe(
        src,
        language=args.language,
        beam_size=config.beam_size,
        vad_filter=not args.no_vad,
        vad_parameters=vad_parameters,
        condition_on_previous_text=False,
        # 与 server.py 保持一致：单趟 greedy 解码，再用下面两个参数抑制复读。
        # 不要传 initial_prompt —— 实测它会触发套话/幻听。
        temperature=0.0,
        no_repeat_ngram_size=backend.NO_REPEAT_NGRAM,
        repetition_penalty=backend.REPETITION_PENALTY,
        no_speech_threshold=config.no_speech_threshold,
        # 同语言场景下词表能明显修正专有名词（跨语言场景会覆盖真实内容，
        # 所以这里只由用户显式提供）。
        hotwords=args.hotwords or None,
        log_progress=False,
    )

    total = float(getattr(info, "duration", 0.0) or 0.0)
    detected = getattr(info, "language", None)
    print("音频时长 %.1fs（%.2f 分钟），检测语言：%s" % (total, total / 60.0, detected or "未知"))
    print()

    is_tty = sys.stdout.isatty()
    lines: list[str] = []
    kept = dropped_hallucination = dropped_repetition = 0

    try:
        for seg in segments:
            if is_tty:
                _progress(float(seg.end or 0.0), total)

            text = (seg.text or "").strip()
            if not text:
                continue

            if not args.keep_hallucination and _looks_like_hallucination(text):
                dropped_hallucination += 1
                continue

            if not args.no_rep_guard:
                trimmed = backend._trim_runaway_repetition(text)
                if trimmed != text:
                    dropped_repetition += 1
                text = trimmed
                if not text:
                    continue

            if args.timestamps:
                lines.append("[%s] %s" % (_fmt_time(seg.start), text))
            else:
                lines.append(text)
            kept += 1
    except KeyboardInterrupt:
        if is_tty:
            sys.stdout.write("\n")
        print("已中断，正在保存已转写的部分 …")

    if is_tty:
        sys.stdout.write("\n")

    elapsed = time.monotonic() - started
    lines = [_to_simplified(line) for line in lines]
    fixes = _load_fixes(args.fix_file) if args.fix_file else []
    if fixes:
        lines = [_apply_fixes(line, fixes) for line in lines]
    body = "\n".join(lines)
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write(body)
        if body:
            handle.write("\n")

    chars = len("".join(lines))
    speed = (total / elapsed) if elapsed > 0 else 0.0
    print()
    print("完成：%d 段 / %d 字" % (kept, chars))
    print("耗时：%.1fs（约 %.1fx 实时）" % (elapsed, speed))
    if dropped_hallucination or dropped_repetition:
        print("过滤：套话幻听 %d 段，复读截断 %d 段"
              % (dropped_hallucination, dropped_repetition))
        print("      （想要完整原文可加 --keep-hallucination / --no-rep-guard）")
    print("已写入：%s" % out_path)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("运行失败：%s: %s" % (type(exc).__name__, exc))
        raise SystemExit(1)
