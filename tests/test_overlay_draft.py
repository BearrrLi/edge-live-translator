"""Pure state tests for the overlay's provisional-draft slot (no Tk window)."""
from __future__ import annotations

from overlay import SubtitleOverlay, DRAFT_HOLD_S, fit_draft_text


def _make_overlay():
    ov = object.__new__(SubtitleOverlay)
    ov.lines = []
    ov.draft = None
    ov._last_final_seq = None
    ov._finalized_seqs = set()
    ov._last_draw_sig = None
    ov.draws = 0
    ov.at = []
    ov._draw_text = lambda: setattr(ov, 'draws', ov.draws + 1)
    return ov


def test_draft_uses_newest_tail_and_always_has_ellipsis():
    measure = len
    assert fit_draft_text('abcdef', 20, measure) == 'abcdef …'
    short = fit_draft_text('abcdefghij', 7, measure)
    assert len(short) <= 7 and short.endswith(' …') and short.startswith('…')
    assert short != '…abcdefghij …'
    assert 'hij' in short  # newest characters survive truncation
    assert fit_draft_text('   ', 20, measure) == ''


def test_draft_slot_is_monotonic_and_not_in_history():
    ov = _make_overlay()
    ov.set_draft('hello', seq=1)
    assert ov.draft['text'] == 'hello' and ov.lines == []
    assert ov.draws == 1
    ov.set_draft('hello', seq=1)  # duplicate: refresh hold but no redraw
    assert ov.draws == 1
    ov.set_draft('hell', seq=1)   # shorter same-seq regression: ignored
    assert ov.draft['text'] == 'hello' and ov.draws == 1
    ov.set_draft('hello world', seq=1)
    assert ov.draft['text'] == 'hello world' and ov.draws == 2
    ov.set_draft('older', seq=0)  # older seq cannot replace it
    assert ov.draft['seq'] == 1 and ov.draws == 2
    ov.set_draft('next', seq=2)   # next utterance replaces the draft
    assert ov.draft['seq'] == 2 and ov.draws == 3
    assert all('hello' != e['text'] for e in ov.lines)  # never committed to history


def test_final_line_clears_draft_and_blocks_late_drafts_or_partials():
    ov = _make_overlay()
    ov.set_draft('draft', seq=2)
    ov.push_line('FINAL SOURCE', seq=2, pending=True)
    assert ov.draft is None
    assert [(e['seq'], e['text'], e['pending']) for e in ov.lines] == [(2, 'FINAL SOURCE', True)]
    before = ov.draws
    ov.set_draft('late draft', seq=2)   # final source already arrived
    ov.set_draft('old draft', seq=1)
    assert ov.draft is None and ov.draws == before
    ov.push_line('译文', seq=2, pending=False)
    assert ov.lines[-1]['text'] == '译文' and ov.lines[-1]['pending'] is False
    ov.push_line('late partial', seq=2, pending=True)  # must not overwrite final
    assert ov.lines[-1]['text'] == '译文' and ov.lines[-1]['pending'] is False


def test_drop_and_clear_remove_matching_draft_and_reset_final_guards():
    ov = _make_overlay()
    ov.set_draft('draft', seq=3)
    ov.drop_line(3)
    assert ov.draft is None
    ov.push_line('final', seq=3, pending=False)
    ov.set_draft('late', seq=3)
    assert ov.draft is None
    ov.clear()
    assert ov.lines == [] and ov.draft is None and ov._finalized_seqs == set()
    ov.set_draft('fresh', seq=3)  # after clear, the seq is usable again
    assert ov.draft and ov.draft['text'] == 'fresh'


def test_stale_draft_expires_after_hold(monkeypatch):
    import overlay as overlay_module
    ov = _make_overlay()
    now = [1000.0]
    monkeypatch.setattr(overlay_module.time, 'monotonic', lambda: now[0])
    ov.set_draft('draft', seq=1)
    assert ov.draft is not None
    # Simulate _tick's expiry branch without a Tk root.
    now[0] += DRAFT_HOLD_S + 0.1
    if ov.draft is not None and now[0] - float(ov.draft.get('at') or 0.0) >= DRAFT_HOLD_S:
        ov.draft = None; ov._draw_text()
    assert ov.draft is None and ov.draws == 2


def test_subtitle_update_mode_setter_emits_change_and_sentence_clears_draft():
    ov = object.__new__(SubtitleOverlay)
    ov.subtitle_update_mode = 'sentence'
    ov.draft = {'seq': 1, 'text': 'draft', 'at': 0.0}
    ov.draws = 0
    ov._draw_text = lambda: setattr(ov, 'draws', ov.draws + 1)
    ov._panel = None
    changes = []
    ov.on_settings_change = lambda key, value: changes.append((key, value))
    ov.set_subtitle_update_mode('realtime')
    assert ov.subtitle_update_mode == 'realtime'
    assert ov.draft is not None and ov.draws == 0
    assert changes == [('subtitle_update_mode', 'realtime')]
    ov.set_subtitle_update_mode('realtime')  # same: no duplicate callback
    assert len(changes) == 1
    ov.set_subtitle_update_mode('bogus')       # invalid: ignored
    assert ov.subtitle_update_mode == 'realtime' and len(changes) == 1
    ov.set_subtitle_update_mode('sentence')    # clears the visible draft
    assert ov.subtitle_update_mode == 'sentence' and ov.draft is None
    assert ov.draws == 1
    assert changes[-1] == ('subtitle_update_mode', 'sentence')
