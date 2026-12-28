"""Whisper segment boundaries are kept for split subtitles."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

import main as desktop_main


class _Seg:
    def __init__(self, text, start, end, no_speech=0.0):
        self.text = text
        self.start = start
        self.end = end
        self.no_speech_prob = no_speech


class _FakeModel:
    def __init__(self, segments):
        self.segments = segments
        self.kwargs = None

    def transcribe(self, audio, **kwargs):
        self.kwargs = kwargs
        return iter(self.segments), None


def _cfg():
    return SimpleNamespace(
        languages=[],
        language="zh",
        beam_size=5,
        no_speech_threshold=0.8,
        initial_prompt="",
    )


def test_transcribe_segments_keeps_natural_boundaries_and_times():
    model = _FakeModel([
        _Seg("关于他究竟有没有爱过自己的问题", 0.0, 2.0),
        _Seg("从此都失去了回答的机会", 2.0, 3.94),
    ])
    parts = desktop_main.transcribe_segments(model, np.zeros(16000, dtype=np.float32), _cfg())
    assert [p["text"] for p in parts] == [
        "关于他究竟有没有爱过自己的问题",
        "从此都失去了回答的机会",
    ]
    assert (parts[0]["start"], parts[0]["end"]) == (0.0, 2.0)
    assert (parts[1]["start"], parts[1]["end"]) == (2.0, 3.94)
    # transcribe() must still behave like the old plain-text helper.
    assert desktop_main.transcribe(model, np.zeros(16000, dtype=np.float32), _cfg()) == "关于他究竟有没有爱过自己的问题从此都失去了回答的机会"


def test_transcribe_keeps_english_spaces_from_raw_segment_text():
    model = _FakeModel([_Seg(" Hello world", 0.0, 1.0), _Seg(" How are you", 1.0, 2.5)])
    parts = desktop_main.transcribe_segments(model, np.zeros(16000, dtype=np.float32), _cfg())
    assert [p["text"] for p in parts] == ["Hello world", "How are you"]
    assert desktop_main.transcribe(model, np.zeros(16000, dtype=np.float32), _cfg()) == "Hello world How are you"


def test_transcribe_segments_filters_low_confidence_and_empty_pieces():
    model = _FakeModel([
        _Seg("不准确的", 0.0, 1.0, no_speech=0.9),
        _Seg("  ", 1.0, 1.5),
        _Seg("正常内容", 1.5, 2.5),
    ])
    parts = desktop_main.transcribe_segments(model, np.zeros(16000, dtype=np.float32), _cfg())
    assert [p["text"] for p in parts] == ["正常内容"]


def test_child_seq_block_does_not_collide_with_next_utterance():
    # VAD allocates base seqs in steps of SEQ_STRIDE; child seqs are base+i.
    bases = [desktop_main.SEQ_STRIDE * i for i in (1, 2)]
    children_of_first = [bases[0] + i for i in range(6)]
    assert max(children_of_first) < bases[1]
    assert len(set(children_of_first)) == 6
