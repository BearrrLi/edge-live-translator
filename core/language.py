"""Per-utterance source-language detection / smoothing shared with tests."""

from __future__ import annotations

import numpy as np

MIN_LANGUAGE_PROB = 0.02


def language_table(model, audio: np.ndarray, log_fn=None) -> dict | None:
    """Language code -> probability for one clip, or None if detection failed."""
    try:
        _lang, _prob, probs = model.detect_language(audio)
    except Exception as exc:
        if log_fn is not None:
            log_fn(f"语言检测失败：{exc}")
        return None
    return {code: float(prob) for code, prob in probs}


def best_allowed(table: dict, allowed) -> tuple:
    best_code, best_prob = None, 0.0
    for code in allowed:
        prob = table.get(code, 0.0)
        if prob > best_prob:
            best_code, best_prob = code, prob
    return best_code, best_prob


def detect_allowed_language(model, audio: np.ndarray, allowed, log_fn=None):
    """Pick the most likely language from the shortlist, or None if none match."""
    table = language_table(model, audio, log_fn)
    if table is None:
        return allowed[0]
    best_code, best_prob = best_allowed(table, allowed)
    if best_code is None or best_prob < MIN_LANGUAGE_PROB:
        if log_fn is not None:
            log_fn(
                "语言检测无匹配（%s 中最高概率 %.3f），跳过该段"
                % ("/".join(allowed), best_prob)
            )
        return None
    if log_fn is not None:
        log_fn(f"语言检测：{best_code}（{best_prob:.2f}）")
    return best_code


class LanguageTracker:
    """Smooths per-segment language detection for live audio.

    Deciding the language of every VAD segment costs an extra language-token
    pass and is unreliable on the short clips fast dialogue produces.  Clips
    shorter than min_detect_s inherit the language already in use; switching
    away needs either a decisive probability margin or two consecutive wins.
    """

    def __init__(
        self,
        min_detect_s: float = 1.0,
        margin: float = 0.20,
        confirm_hits: int = 2,
        log_fn=None,
        sample_rate: int = 16000,
    ) -> None:
        self.min_detect_s = float(min_detect_s)
        self.margin = float(margin)
        self.confirm_hits = int(confirm_hits)
        self.sample_rate = int(sample_rate)
        self._log = log_fn or (lambda _message: None)
        self.current: str | None = None
        self.challenger: str | None = None
        self.challenger_hits = 0

    def reset(self) -> None:
        self.current = None
        self.challenger = None
        self.challenger_hits = 0

    def _adopt(self, code: str) -> str:
        self.current = code
        self.challenger = None
        self.challenger_hits = 0
        return code

    def choose(self, model, audio: np.ndarray, allowed) -> str | None:
        duration = audio.size / float(self.sample_rate)
        if (
            self.current is not None
            and self.current in allowed
            and duration < self.min_detect_s
        ):
            # A skipped detection breaks a streak: the two-hit confirmation is
            # meant to be two consecutive full-length detections, not two wins
            # separated by an inherited short clip.
            self.challenger, self.challenger_hits = None, 0
            self._log(f"语言检测跳过（{duration:.2f}s 过短），沿用 {self.current}")
            return self.current

        table = language_table(model, audio, self._log)
        if table is None:
            return self.current or allowed[0]
        best_code, best_prob = best_allowed(table, allowed)
        if best_code is None or best_prob < MIN_LANGUAGE_PROB:
            self._log(
                "语言检测无匹配（%s 中最高概率 %.3f），跳过该段"
                % ("/".join(allowed), best_prob)
            )
            return None

        if self.current is None:
            self._log(f"语言检测：{best_code}（{best_prob:.2f}）")
            return self._adopt(best_code)
        if best_code == self.current:
            self.challenger, self.challenger_hits = None, 0
            return self.current

        current_prob = table.get(self.current, 0.0)
        if best_prob - current_prob >= self.margin:
            self._log(
                "语言切换：%s → %s（%.2f 对 %.2f）"
                % (self.current, best_code, best_prob, current_prob)
            )
            return self._adopt(best_code)

        if best_code == self.challenger:
            self.challenger_hits += 1
        else:
            self.challenger, self.challenger_hits = best_code, 1
        if self.challenger_hits >= self.confirm_hits:
            self._log(
                "语言切换：%s → %s（连续 %d 段）"
                % (self.current, best_code, self.challenger_hits)
            )
            return self._adopt(best_code)

        self._log(
            "语言保持 %s（%s 仅 %.2f 对 %.2f，待确认）"
            % (self.current, best_code, best_prob, current_prob)
        )
        return self.current
