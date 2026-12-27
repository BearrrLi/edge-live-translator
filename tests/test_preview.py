"""Pure tests for core.preview (no model / GPU / audio files needed)."""
from __future__ import annotations

import pytest

from core import preview as pv


def test_language_gate_requires_confirmation_to_switch():
    gate = pv.PreviewLanguageGate(confirm_hits=2)
    assert gate.update("en") == "en"
    assert gate.update("ja") == "en"
    assert gate.update("en") == "en"
    assert gate.update("ja") == "en"
    assert gate.update("ja") == "ja"
    assert gate.update("ja") == "ja"


def test_language_gate_confirms_one_and_ignores_none():
    gate = pv.PreviewLanguageGate(confirm_hits=1)
    assert gate.update(None) is None
    assert gate.update("en") == "en"
    assert gate.update("zh") == "zh"
    assert gate.update(None) == "zh"
    with pytest.raises(ValueError):
        pv.PreviewLanguageGate(confirm_hits=0)


def test_evaluate_draft_accepts_first_good_draft():
    ev = pv.evaluate_draft("みなさん、", avg_logprob=-0.65, no_speech_prob=0.0)
    assert ev.accepted and ev.reason == "accepted"
    assert ev.text == "みなさん、" and ev.normalized == "みなさん"
    assert ev.raw_updated


def test_evaluate_draft_rejects_empty_and_punctuation():
    assert pv.evaluate_draft("").reason == "empty"
    assert pv.evaluate_draft("。。。").reason == "empty"
    assert pv.evaluate_draft("   ").raw_updated is False


def test_evaluate_draft_rejects_hallucination_and_runaway():
    ev = pv.evaluate_draft("ご視聴ありがとうございました")
    assert not ev.accepted and ev.reason == "hallucination"
    assert not ev.raw_updated
    rep = pv.evaluate_draft("チェック・ワン" * 30)
    assert not rep.accepted and rep.reason == "runaway"
    ev2 = pv.evaluate_draft("皆さん、" + "チェック・ワン" * 10)
    assert ev2.accepted and ev2.trimmed_repetition
    assert ev2.text.startswith("皆さん") and "チェック" not in ev2.text


def test_evaluate_draft_confidence_length_and_duplicates():
    low = pv.evaluate_draft("みなさん", avg_logprob=-1.2, no_speech_prob=0.0)
    assert not low.accepted and low.reason == "low_confidence" and low.raw_updated
    noisy = pv.evaluate_draft("みなさん", avg_logprob=-0.3, no_speech_prob=0.7)
    assert not noisy.accepted and noisy.reason == "no_speech"
    short = pv.evaluate_draft("はい")
    assert not short.accepted and short.reason == "too_short"
    assert pv.evaluate_draft("はい", policy=pv.DraftPolicy(min_chars=2)).accepted
    prev = "みなさんです"
    dup = pv.evaluate_draft("みなさんです。", previous_accepted_norm=prev, previous_raw_norm=prev)
    assert not dup.accepted and dup.reason == "duplicate"
    reg = pv.evaluate_draft("みなさん", previous_accepted_norm=prev, previous_raw_norm=prev)
    assert not reg.accepted and reg.reason == "regressed"


def test_evaluate_draft_stability_gate():
    prev = "みなさんです"
    assert pv.evaluate_draft("みなさんですよ", previous_accepted_norm=prev, previous_raw_norm=prev).accepted
    assert pv.evaluate_draft("変更後も文です", previous_accepted_norm="最初の文です", previous_raw_norm="最初の文です").accepted
    wild = pv.evaluate_draft("全然違う話", previous_accepted_norm=prev, previous_raw_norm=prev)
    assert not wild.accepted and wild.reason == "unstable" and wild.raw_updated
    relaxed = pv.evaluate_draft("全然違う話", previous_accepted_norm=prev, previous_raw_norm=prev, policy=pv.DraftPolicy(apply_stability_gate=False))
    assert relaxed.accepted
