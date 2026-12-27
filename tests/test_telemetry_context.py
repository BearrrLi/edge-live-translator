"""Regression tests for the P0 telemetry / latency / ordered-context helpers."""
from __future__ import annotations
import json
import threading

import server, telemetry


def test_percentile_linear():
    assert telemetry.percentile([0.1, 0.2, 0.3, 0.4, 0.5], 0.5) == 0.3
    assert abs(telemetry.percentile([0.1, 0.2, 0.3, 0.4, 0.5], 0.95) - 0.48) < 1e-9
    assert telemetry.percentile([], 0.5) == 0.0


def test_telemetry_snapshot_rates_and_summary(tmp_path):
    t = telemetry.Telemetry("test", window=5, log_path=str(tmp_path / "m.jsonl"))
    for v in (0.1, 0.2, 0.3, 0.4, 0.5):
        t.add_latency("total", v)
    t.count("asr_ok", 9); t.count("asr_failed", 1)
    t.count("translation_ok", 8); t.count("translation_failed", 2)
    snap = t.snapshot()
    assert snap["latency_ms"]["total"]["n"] == 5
    assert snap["latency_ms"]["total"]["p50_ms"] == 300.0
    assert snap["success_rate"] == {"asr": 90.0, "translation": 80.0}
    out = []
    assert t.report(out.append, force=True) is True
    assert "p50=300ms" in out[0] and "80.0%" in out[0]
    last = json.loads((tmp_path / "m.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["kind"] == "metrics_summary"


def test_jsonl_log_is_capped(tmp_path):
    path = tmp_path / "cap.jsonl"
    for i in range(200):
        telemetry.append_record({"i": i, "pad": "x" * 80}, path=str(path), max_bytes=4096)
    assert path.stat().st_size <= 4096
    lines = path.read_text(encoding="utf-8").splitlines()
    assert all("}" in line for line in lines)
    assert json.loads(lines[-1])["i"] == 199


def test_ordered_context_is_sorted_by_seq_not_completion():
    ctx = server.OrderedTranslationContext(max_pairs=2, keep=4)
    ctx.add(3, "s3", "t3")
    ctx.add(1, "s1", "t1")
    ctx.add(2, "s2", "t2")
    assert ctx.snapshot(4) == [("s2", "t2"), ("s3", "t3")]
    assert ctx.snapshot(2) == [("s1", "t1")]


def test_ordered_context_thread_safe_adds():
    ctx = server.OrderedTranslationContext(max_pairs=3, keep=10)
    threads = [threading.Thread(target=ctx.add, args=(i, str(i), str(i))) for i in range(1, 11)]
    for th in threads: th.start()
    for th in threads: th.join()
    assert ctx.snapshot(99) == [("8", "8"), ("9", "9"), ("10", "10")]
