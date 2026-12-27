"""Real-material replay regression; optional full-model run behind an env flag."""
from __future__ import annotations
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "debug_segments" / "155554_repeat_3.41s.wav"


@pytest.mark.skipif(not SAMPLE.exists(), reason="real debug segment is not present")
def test_real_material_goes_through_streaming_vad():
    from faster_whisper.audio import decode_audio
    from tools import benchmark_replay as bench

    audio = decode_audio(str(SAMPLE), sampling_rate=16000).astype(np.float32)
    cfg = SimpleNamespace(vad_threshold=0.3, vad_max_speech_s=10.0, vad_min_silence_ms=600)
    pieces = bench._segment_stream(audio, cfg)
    assert pieces, "the real sample must be segmented into at least one speech piece"
    assert all(piece["audio"].size > 0 for piece in pieces)
    assert all(piece["audio"].dtype == np.float32 for piece in pieces)
    assert all(piece["vad_wait_s"] >= 0 for piece in pieces)


@pytest.mark.skipif(os.environ.get("RUN_AUDIO_REPLAY") != "1", reason="set RUN_AUDIO_REPLAY=1 for the slow real-ASR benchmark")
@pytest.mark.skipif(not SAMPLE.exists(), reason="real debug segment is not present")
def test_full_real_asr_replay_smoke():
    from tools import benchmark_replay as bench
    import server

    cfg = server.Config()
    server._ensure_cuda_dll_path()
    device, compute_type = bench._resolve_device(cfg)
    model = server.load_whisper_model(
        cfg.model, device=device, compute_type=compute_type, download_root=cfg.download_root
    )
    args = SimpleNamespace(limit_seconds=None, language="ja", translate=False, verbose=False)
    summary = bench.benchmark_file(str(SAMPLE), model, cfg, args)
    assert summary["segments"] >= 1
    assert summary["kept_segments"] >= 1
    assert summary["asr_ms"]["n"] >= 1
    assert summary["asr_ms"]["p50"] >= 0
