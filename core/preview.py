"""Pure draft-preview helpers shared by the desktop pipeline and tests."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from core.text import looks_like_hallucination, trim_runaway_repetition


def normalize_text(text: str) -> str:
    """NFKC + casefold, keep Unicode letters/numbers only (for draft comparison)."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", str(text)).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in ("L", "N"))


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


def _common_suffix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[len(a) - 1 - i] == b[len(b) - 1 - i]:
        i += 1
    return i


class PreviewLanguageGate:
    """Per-utterance language smoothing for previews (first result is adopted;
    switching needs confirm_hits consecutive detections)."""

    def __init__(self, confirm_hits: int = 2) -> None:
        if int(confirm_hits) < 1:
            raise ValueError("confirm_hits 必须 >= 1")
        self.confirm_hits = int(confirm_hits)
        self.current = None
        self.candidate = None
        self.candidate_hits = 0

    def update(self, detected):
        if detected is None:
            return self.current
        if self.current is None:
            self.current = detected
            self.candidate = None
            self.candidate_hits = 0
            return self.current
        if detected == self.current:
            self.candidate = None
            self.candidate_hits = 0
            return self.current
        if detected == self.candidate:
            self.candidate_hits += 1
        else:
            self.candidate = detected
            self.candidate_hits = 1
        if self.candidate_hits >= self.confirm_hits:
            self.current = detected
            self.candidate = None
            self.candidate_hits = 0
        return self.current


@dataclass(frozen=True)
class DraftPolicy:
    min_chars: int = 3
    min_avg_logprob: float = -1.0
    max_no_speech_prob: float = 0.6
    stability_anchor: int = 3
    apply_stability_gate: bool = True


@dataclass(frozen=True)
class DraftEvaluation:
    accepted: bool
    reason: str
    text: str
    normalized: str
    raw_updated: bool
    trimmed_repetition: bool = False


def _stability_ok(norm: str, prev_raw, prev_accepted, anchor: int) -> bool:
    if anchor <= 0 or not prev_accepted:
        return True
    if norm.startswith(prev_accepted):
        return True
    if prev_raw and norm.startswith(prev_raw):
        return True
    for reference in (prev_raw, prev_accepted):
        if not reference:
            continue
        if _common_prefix_len(norm, reference) >= anchor:
            return True
        if _common_suffix_len(norm, reference) >= anchor:
            return True
    return False


def evaluate_draft(raw_text, *, avg_logprob=None, no_speech_prob=None, previous_raw_norm=None,
                   previous_accepted_norm=None, policy: DraftPolicy | None = None) -> DraftEvaluation:
    """Decide whether one prefix decode may be shown as a temporary draft."""
    policy = policy or DraftPolicy()
    raw = (raw_text or "").strip()
    if not raw:
        return DraftEvaluation(False, "empty", "", "", False)
    raw_norm = normalize_text(raw)
    if not raw_norm:
        return DraftEvaluation(False, "empty", raw, "", False)
    if looks_like_hallucination(raw):
        return DraftEvaluation(False, "hallucination", raw, raw_norm, False)
    trimmed = trim_runaway_repetition(raw).strip()
    was_trimmed = trimmed != raw
    if not trimmed:
        return DraftEvaluation(False, "runaway", raw, "", False, was_trimmed)
    norm = normalize_text(trimmed)
    if not norm:
        return DraftEvaluation(False, "empty", trimmed, "", False, was_trimmed)
    if no_speech_prob is not None and float(no_speech_prob) > float(policy.max_no_speech_prob):
        return DraftEvaluation(False, "no_speech", trimmed, norm, True, was_trimmed)
    if avg_logprob is not None and float(avg_logprob) < float(policy.min_avg_logprob):
        return DraftEvaluation(False, "low_confidence", trimmed, norm, True, was_trimmed)
    if len(norm) < int(policy.min_chars):
        return DraftEvaluation(False, "too_short", trimmed, norm, True, was_trimmed)
    if previous_accepted_norm:
        if norm == previous_accepted_norm:
            return DraftEvaluation(False, "duplicate", trimmed, norm, True, was_trimmed)
        if len(norm) < len(previous_accepted_norm) and previous_accepted_norm.startswith(norm):
            return DraftEvaluation(False, "regressed", trimmed, norm, True, was_trimmed)
    if policy.apply_stability_gate and previous_accepted_norm:
        if not _stability_ok(norm, previous_raw_norm, previous_accepted_norm, int(policy.stability_anchor)):
            return DraftEvaluation(False, "unstable", trimmed, norm, True, was_trimmed)
    return DraftEvaluation(True, "accepted", trimmed, norm, True, was_trimmed)
