"""
Focused M8 preparatory checks that do not install hooks or inject input.
"""

from __future__ import annotations

import ctypes
import threading
from unittest.mock import MagicMock

import pytest

from qwasda.conversion import SCAN_ENG, scans_to_eng, scans_to_rus, scans_to_ukr
from qwasda.hooks import (
    CorrectionTask,
    CorrectionWorker,
    DoubleTapDetector,
    KeyboardHook,
    _CommitRequest,
)
from qwasda.win32 import (
    KBDLLHOOKSTRUCT,
    LANG_ENGLISH,
    LANG_RUSSIAN,
    LANG_UKRAINIAN,
    VK_RETURN,
    VK_TAB,
    WM_KEYDOWN,
)


@pytest.fixture
def worker():
    instance = CorrectionWorker(
        dict_loader=MagicMock(dicts_loaded=True),
        learning=MagicMock(
            block_en=set(),
            block_uk=set(),
            block_ru=set(),
            force_en=set(),
            force_uk=set(),
        ),
        config=MagicMock(
            min_autocorrect_len=2,
            min_en_to_uk=2,
            learning_enabled=False,
            ru_to_uk_enabled=True,
        ),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    yield instance
    instance.shutdown()


def test_sep_payload_text_rereads_only_target_punctuation(worker):
    """M9: EN→cyrillic corrections re-read punctuation separators in the target.

    Keys whose target reading is punctuation (``/``→``.``, Shift+4→``;``)
    are re-read; keys whose target reading is a letter (``;``→``ж``) and
    cyrillic-source conversions keep the visible reading.
    """
    cases = (
        (0x20, False, LANG_ENGLISH, LANG_UKRAINIAN, " "),
        (0xBF, False, LANG_ENGLISH, LANG_UKRAINIAN, "."),
        (0xBF, True, LANG_ENGLISH, LANG_UKRAINIAN, ","),
        (0x34, True, LANG_ENGLISH, LANG_UKRAINIAN, ";"),
        (0x36, True, LANG_ENGLISH, LANG_UKRAINIAN, ":"),
        (0x37, True, LANG_ENGLISH, LANG_UKRAINIAN, "?"),
        (0x34, True, LANG_ENGLISH, LANG_RUSSIAN, ";"),
        # Letters in the target layout keep the source reading (SCN-07/08).
        (0xBA, False, LANG_ENGLISH, LANG_UKRAINIAN, ";"),
        (0xBE, False, LANG_ENGLISH, LANG_UKRAINIAN, "."),
        # Cyrillic-source conversions keep the visible reading (SCN-04/05/11).
        (0xBF, False, LANG_UKRAINIAN, LANG_ENGLISH, "."),
        (0xBE, False, LANG_UKRAINIAN, LANG_ENGLISH, "."),
        (0xBA, False, LANG_UKRAINIAN, LANG_ENGLISH, ";"),
    )
    for vk, shifted, source, target, expected in cases:
        assert worker._sep_payload_text(vk, shifted, source, target) == expected


def test_physical_boundary_scans_resolve_per_layout():
    """F4: the same physical scan has the correct reading in each layout."""
    cases = (
        (0x27, False, "ж", "ж", ";"),
        (0x27, True, "Ж", "Ж", ":"),
        (0x33, False, "б", "б", ","),
        (0x33, True, "Б", "Б", "<"),
        (0x34, False, "ю", "ю", "."),
        (0x34, True, "Ю", "Ю", ">"),
    )
    for scan, shifted, ukr, rus, eng in cases:
        assert scans_to_ukr([(scan, shifted)]) == ukr
        assert scans_to_rus([(scan, shifted)]) == rus
        assert scans_to_eng([(scan, shifted)]) == eng

    separator = CorrectionWorker._separator_text
    assert separator(0xBF, False, LANG_UKRAINIAN) == "."
    assert separator(0xBF, True, LANG_UKRAINIAN) == ","
    assert separator(0xBF, True, LANG_RUSSIAN) == ","
    assert separator(0xBF, True, LANG_ENGLISH) == "?"
    assert separator(0xBE, True, LANG_ENGLISH) == ">"
    assert separator(0x34, True, LANG_UKRAINIAN) == ";"
    assert separator(0x34, True, LANG_RUSSIAN) == ";"
    assert separator(0x34, True, LANG_ENGLISH) == "$"
    assert separator(0x36, True, LANG_UKRAINIAN) == ":"
    assert separator(0x36, True, LANG_ENGLISH) == "^"
    assert separator(0x37, True, LANG_UKRAINIAN) == "?"
    assert separator(0x37, True, LANG_ENGLISH) == "&"


def test_pending_batch_reuses_each_resolved_separator_in_text_and_source(worker, monkeypatch):
    """F4: every pending separator contributes to text and expected source."""
    commit = MagicMock()
    monkeypatch.setattr(worker, "_commit_replace", commit)
    worker._active_task = CorrectionTask(
        scans=[],
        layout=LANG_ENGLISH,
        sep_vk=0x20,
        sep_shifted=False,
        seq=3,
        history="xfc ",
        sep_text=" ",
    )
    pending = [
        (5, "тепер", LANG_UKRAINIAN, 0xBF, True, "ntgth", ",", ","),
        (2, "ці", LANG_UKRAINIAN, 0x20, False, "ws", " ", " "),
    ]

    worker._replace_batch(
        pending,
        3,
        "час",
        LANG_UKRAINIAN,
        0x20,
        False,
    )

    commit.assert_called_once_with(
        13,
        "тепер,ці час",
        LANG_UKRAINIAN,
        (0x20, False),
        source="ntgth,ws xfc ",
        sep_text=None,
    )


def test_undo_autocorrect_reuses_resolved_separator_text(worker, monkeypatch):
    """F4: undo strips the exact converted text plus its resolved separator."""
    commit = MagicMock()
    monkeypatch.setattr(worker, "_commit_replace", commit)
    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    original = [(scan_by_char[character], False) for character in "hello"]
    converted = "руддщ"
    worker._last_autocorrect = (
        original,
        LANG_ENGLISH,
        LANG_UKRAINIAN,
        converted,
        0xBF,
        True,
        ",",
        ",",
    )
    worker._autocorrect_undo_available = True

    worker._undo_autocorrect()

    commit.assert_called_once_with(
        len(converted) + 1,
        "hello",
        LANG_ENGLISH,
        (0xBF, True),
        converted + ",",
        sep_text=",",
    )
    worker._consume_async_controls_locked()
    assert worker._autocorrect_undo_available is False


def test_clear_pending_invalidates_generation_and_deferred_context(worker):
    """Invalidation advances freshness before async state is consumed."""
    worker._pending_corrections = [(2, "ці", LANG_UKRAINIAN, 0x20, False, "ws", " ", " ")]
    worker._deferred_prefix = [(2, "ну", LANG_UKRAINIAN, 0x20, False, "ye", " ", " ")]
    worker._deferred_source_layout = LANG_ENGLISH
    worker._deferred_target_layout = LANG_UKRAINIAN
    worker._deferred_has_source_mismatch = True
    generation = worker._context_generation

    worker.clear_pending()

    assert worker._context_generation == generation + 1
    assert worker._clear_pending_requested.is_set()

    worker._consume_async_controls_locked()

    assert worker._pending_corrections == []
    assert worker._deferred_prefix == []
    assert worker._deferred_source_layout is None
    assert worker._deferred_target_layout is None
    assert worker._deferred_has_source_mismatch is False


@pytest.mark.parametrize(
    "vk,scan",
    [
        (VK_RETURN, 0x1C),
        (VK_TAB, 0x0F),
    ],
)
def test_enter_tab_pass_through_clears_buffers_without_enqueue(monkeypatch, vk, scan):
    """Enter/Tab return control once and never queue a textual correction."""
    worker = MagicMock()
    phrase_buffer = MagicMock()
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=phrase_buffer,
        caret_guard=caret_guard,
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    hook._typed_scans = [(0x19, True), (0x26, False), (0x21, False)]
    hook._word_layout = LANG_ENGLISH
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    event = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=scan, flags=0, time=0)

    result = hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(event))

    assert result == 0
    worker.increment_seq.assert_called_once_with()
    worker.clear_pending.assert_called_once_with()
    worker.enqueue.assert_not_called()
    phrase_buffer.clear.assert_called_once_with()
    phrase_buffer.add_sep.assert_not_called()
    caret_guard.on_word_break.assert_called_once_with()
    assert hook._typed_scans == []
    assert hook._word_layout is None


def test_auto_correction_rejects_stale_generation_before_conversion(worker, monkeypatch):
    """A task captured before clear_pending cannot reach correction logic."""
    conversion = MagicMock(return_value=("wrong", LANG_UKRAINIAN))
    replace = MagicMock()
    monkeypatch.setattr("qwasda.conversion.autocorrect_replacement", conversion)
    monkeypatch.setattr(worker, "_replace_single", replace)
    worker._context_generation = 1
    worker._input_seq = 1
    task = CorrectionTask(
        scans=[(0x19, True), (0x26, False), (0x21, False)],
        layout=LANG_ENGLISH,
        sep_vk=0x20,
        sep_shifted=False,
        seq=1,
        generation=0,
    )

    worker._do_auto(task)

    conversion.assert_not_called()
    replace.assert_not_called()
    assert worker._active_task is None
    assert worker._correcting is False


def test_auto_correction_cannot_double_apply_while_commit_in_progress(worker, monkeypatch):
    """A second task yields while the active task owns the commit path."""
    conversion = MagicMock(return_value=("wrong", LANG_UKRAINIAN))
    replace = MagicMock()
    monkeypatch.setattr("qwasda.conversion.autocorrect_replacement", conversion)
    monkeypatch.setattr(worker, "_replace_single", replace)
    worker._correcting = True
    worker._input_seq = 1
    task = CorrectionTask(
        scans=[(0x19, True), (0x26, False), (0x21, False)],
        layout=LANG_ENGLISH,
        sep_vk=0x20,
        sep_shifted=False,
        seq=1,
    )

    worker._do_auto(task)

    conversion.assert_not_called()
    replace.assert_not_called()
    assert worker._correcting is True


def test_commit_pending_skips_cancelled_request_and_runs_accepted_once(worker):
    """Cancellation before acceptance prevents a stale commit callback."""
    cancelled_callback = MagicMock()
    accepted_callback = MagicMock()
    cancelled = _CommitRequest(cancelled_callback, threading.Event(), cancelled=True)
    accepted = _CommitRequest(accepted_callback, threading.Event())
    worker._commits.put(cancelled)
    worker._commits.put(accepted)

    worker.commit_pending()

    cancelled_callback.assert_not_called()
    accepted_callback.assert_called_once_with()
    assert cancelled.started is False
    assert accepted.started is True
    assert cancelled.done.is_set()
    assert accepted.done.is_set()
