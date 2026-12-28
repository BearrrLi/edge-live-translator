"""Lightweight latency/success telemetry and a size-capped JSONL log.

The app streams audio continuously, so this module deliberately keeps only a
rolling window in memory and appends compact JSON records to ONE log file.
The file has a hard 10 MiB cap: when full, the oldest half is dropped and the
newest records are kept. Nothing here ever grows without bound.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict, deque

MAX_LOG_BYTES = 10 * 1024 * 1024
PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)
LOG_PATH = os.path.join(PROJECT_ROOT, "logs", "runtime.jsonl")
_APPEND_LOCK = threading.Lock()

# Human-readable labels used by the periodic one-line summary.
_LATENCY_LABELS = {
    "speech_end_to_vad": "语音结束→VAD",
    "asr_queue": "ASR 排队",
    "asr": "ASR",
    "first_text": "首次原文",
    "first_partial": "首字",
    "translation": "翻译",
    "total": "端到端",
}


def percentile(values, q: float) -> float:
    """Linear-interpolated percentile (q in 0..1); 0 when there is no data."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * max(0.0, min(1.0, float(q)))
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    fraction = position - low
    return ordered[low] + (ordered[high] - ordered[low]) * fraction


def reset_log(path: str | None = None) -> None:
    """Delete the structured log (used by tests / a clean start)."""
    try:
        os.remove(path or LOG_PATH)
    except OSError:
        pass


def trim_log(path: str | None = None, max_bytes: int = MAX_LOG_BYTES) -> None:
    """Keep the newest half of a too-large log, preserving whole lines."""
    path = path or LOG_PATH
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    if size <= max_bytes:
        return
    keep = max(1, max_bytes // 2)
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, size - keep))
            tail = handle.read()
        cut = tail.find(b"\n")
        if cut >= 0:
            tail = tail[cut + 1:]
        tail = tail[-max_bytes:]
        tmp = path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(tail)
        os.replace(tmp, path)
    except OSError:
        pass


def append_record(record: dict, path: str | None = None,
                  max_bytes: int = MAX_LOG_BYTES) -> None:
    """Append one JSON line, trimming the file before it could exceed the cap."""
    path = path or LOG_PATH
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        line += b"\n"
        if len(line) > max_bytes:
            line = line[:max_bytes - 1] + b"\n"
        with _APPEND_LOCK:
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            if size + len(line) > max_bytes:
                trim_log(path, max_bytes)
            with open(path, "ab") as handle:
                handle.write(line)
    except Exception:
        # Logging/metrics must never take down live subtitles.
        pass


class Telemetry:
    """Rolling latency percentiles + cumulative counters for one backend."""

    def __init__(self, source: str, window: int = 200, log_path: str | None = None,
                 report_interval: float = 30.0, max_bytes: int = MAX_LOG_BYTES):
        self.source = source
        self.window = int(window)
        self.log_path = log_path or LOG_PATH
        self.report_interval = float(report_interval)
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()
        self._latency: dict = defaultdict(lambda: deque(maxlen=self.window))
        self._counters: dict = defaultdict(int)
        self._last_report = 0.0

    def add_latency(self, name: str, seconds: float | None) -> None:
        if seconds is None:
            return
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if value < 0 or value != value:
            return
        with self._lock:
            self._latency[name].append(value)

    def count(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += int(amount)

    def event(self, kind: str, **fields) -> None:
        record = {"ts": round(time.time(), 3), "source": self.source, "kind": kind}
        record.update(fields)
        append_record(record, self.log_path, self.max_bytes)

    @staticmethod
    def _rate(ok: int, bad: int):
        total = int(ok) + int(bad)
        return round(100.0 * ok / total, 1) if total > 0 else None

    def snapshot(self) -> dict:
        with self._lock:
            latency_values = {k: list(v) for k, v in self._latency.items()}
            counters = dict(self._counters)
        latency = {}
        for name, values in latency_values.items():
            if not values:
                continue
            latency[name] = {
                "n": len(values),
                "p50_ms": round(percentile(values, 0.50) * 1000.0, 1),
                "p95_ms": round(percentile(values, 0.95) * 1000.0, 1),
                "max_ms": round(max(values) * 1000.0, 1),
            }
        return {
            "source": self.source,
            "window": self.window,
            "latency_ms": latency,
            "counters": counters,
            "success_rate": {
                "asr": self._rate(counters.get("asr_ok", 0), counters.get("asr_failed", 0)),
                "translation": self._rate(
                    counters.get("translation_ok", 0),
                    counters.get("translation_failed", 0),
                ),
            },
        }

    def summary_line(self, snap: dict | None = None) -> str:
        snap = snap or self.snapshot()
        latency = snap.get("latency_ms", {})
        counters = snap.get("counters", {})
        pieces = []
        for key in ("speech_end_to_vad", "asr_queue", "asr", "first_text", "first_partial", "translation", "total"):
            if key in latency:
                item = latency[key]
                label = _LATENCY_LABELS.get(key, key)
                pieces.append("%s p50=%.0fms p95=%.0fms" % (label, item["p50_ms"], item["p95_ms"]))
        rates = snap.get("success_rate", {})
        if rates.get("asr") is not None:
            pieces.append("ASR 成功率 %.1f%%（成功 %d / 失败 %d）" % (
                rates["asr"], counters.get("asr_ok", 0), counters.get("asr_failed", 0)))
        if rates.get("translation") is not None:
            pieces.append("翻译成功率 %.1f%%（成功 %d / 失败 %d）" % (
                rates["translation"], counters.get("translation_ok", 0),
                counters.get("translation_failed", 0)))
        if counters.get("translation_total"):
            pieces.append("翻译提交 %d 条" % counters["translation_total"])
        if counters.get("backlog_dropped"):
            pieces.append("积压丢弃 %d 条" % counters["backlog_dropped"])
        if counters.get("translation_retry_ok"):
            pieces.append("重试后成功 %d 条" % counters["translation_retry_ok"])
        if counters.get("fallback_qwen_ok"):
            pieces.append("本地模型（混元）降级成功 %d 条" % counters["fallback_qwen_ok"])
        prefix = "[%s 指标]" % self.source
        return prefix + " " + "；".join(pieces) if pieces else prefix + " 暂无样本"

    def report(self, emit, force: bool = False) -> bool:
        """Emit a periodic human-readable summary and persist a snapshot."""
        now = time.monotonic()
        if not force and now - self._last_report < self.report_interval:
            return False
        snap = self.snapshot()
        if not snap["counters"] and not snap["latency_ms"]:
            return False
        self._last_report = now
        try:
            emit(self.summary_line(snap))
        except Exception:
            pass
        self.event("metrics_summary", data=snap)
        return True
