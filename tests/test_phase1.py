"""Regression tests for Phase 1 reliability components."""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from unittest.mock import MagicMock

import pytest


class _Editor:
    """An editor receiving both physical hook input and injected replacements."""

    def __init__(self, monkeypatch, text="", force_uk=()):
        import ctypes

        from qwasda import hooks
        from qwasda.conversion import SCAN_ENG, scans_to_eng, scans_to_ukr
        from qwasda.win32 import LANG_ENGLISH

        self.ctypes = ctypes
        self.hooks = hooks
        self.text = text
        self.caret = len(text)
        self.layout = LANG_ENGLISH
        self.shifted = False
        self.tasks = []
        # M4.2 harness: distinguish a key that reached the application from a
        # character inserted by a replacement, and let a test model the real
        # action of Enter/Tab (submit, confirm, focus move) instead of text.
        self.physical_keys = []
        self.injected_keys = []
        self.replacements = []
        self.key_effect = None
        self.scan_by_char = {ch: scan for scan, ch in SCAN_ENG.items()}
        self.read = {LANG_ENGLISH: scans_to_eng, 0x0422: scans_to_ukr}
        self.worker = hooks.CorrectionWorker(
            MagicMock(
                dicts_loaded=True,
                contains_en=lambda word: word in {"size", "hello"},
                contains_uk=lambda word: word in {"привіт", "час", "не"},
            ),
            MagicMock(block_en=set(), block_uk=set(), block_ru=set(),
                      force_en=set(), force_uk=set(force_uk)),
            MagicMock(min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=True,
                      ru_to_uk_enabled=True, auto_correct_enabled=True, double_tap_window=0.4),
            lambda force: self.layout,
        )
        self.worker.enqueue = self.tasks.append
        enabled = threading.Event()
        enabled.set()
        self.hook = hooks.KeyboardHook(self.worker, hooks.PhraseBuffer(), hooks.CaretGuard(),
                                       hooks.DoubleTapDetector(), self.worker.config, enabled,
                                       lambda force: self.layout)
        self.mouse = hooks.MouseHook(self.hook.phrase_buffer, self.worker, self.hook,
                                     self.hook.caret_guard)
        monkeypatch.setattr(self.hook, "_foreground_changed", lambda: False)
        monkeypatch.setattr(hooks, "_call_next_hook", lambda *args: 0)
        monkeypatch.setattr(hooks.user32, "GetKeyState", lambda vk: 0x8000 if self.shifted and vk == 0x10 else 0)
        monkeypatch.setattr(hooks, "time", MagicMock(time=time.time, monotonic=time.monotonic, sleep=lambda _: None))
        monkeypatch.setattr(hooks, "set_foreground_layout", self.set_layout)
        monkeypatch.setattr(hooks, "get_input_context", self.context)
        monkeypatch.setattr(hooks, "send_replacement", self.replace)
        monkeypatch.setattr(self.worker, "_dispatch_commit", lambda commit: commit())

    def context(self, read_text=False, **_kwargs):
        from qwasda.win32 import InputContext
        return InputContext(1, 2, self.text if read_text else None,
                            self.caret if read_text else None, self.caret if read_text else None)

    def replace(self, count, text, separator=(0, False)):
        self.replacements.append((text, separator[0]))
        self.backspaces(count)
        self.insert(text)
        if separator[0]:
            self.inject_key(separator[0])

    def set_layout(self, layout):
        self.layout = layout

    def insert(self, text):
        self.text = self.text[:self.caret] + text + self.text[self.caret:]
        self.caret += len(text)

    def backspaces(self, count):
        start = max(0, self.caret - count)
        self.text = self.text[:start] + self.text[self.caret:]
        self.caret = start

    def inject_key(self, vk):
        self.injected_keys.append(vk)
        if self.key_effect is not None and self.key_effect(vk):
            return
        self.insert({0x20: " ", 0x0D: "\n", 0x09: "\t"}.get(vk, ""))

    def key(self, vk, scan=0, shifted=False, up=False):
        from qwasda.win32 import KBDLLHOOKSTRUCT, WM_KEYDOWN, WM_KEYUP
        self.shifted = shifted
        event = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=scan, flags=0, time=0)
        handled = self.hook._hook_proc(0, WM_KEYUP if up else WM_KEYDOWN,
                                       self.ctypes.addressof(event))
        if up or handled == 1:
            return
        self.physical_keys.append(vk)
        if vk == 0x08:
            self.backspaces(1)
        elif vk == 0x24:
            self.caret = 0
        elif vk == 0x23:
            self.caret = len(self.text)
        elif vk == 0x25:
            self.caret = max(0, self.caret - 1)
        elif vk == 0x27:
            self.caret = min(len(self.text), self.caret + 1)
        elif scan in self.hooks.LETTER_SCANS:
            self.insert(self.read[self.layout]([(scan, shifted)]))
        else:
            self.inject_key(vk)

    def type(self, text):
        for ch in text:
            if ch == " ":
                self.key(0x20)
            else:
                self.key(ord(ch.upper()), self.scan_by_char[ch.lower()], ch.isupper())

    def double_ctrl(self):
        for _ in range(2):
            self.key(0xA2)
            self.key(0xA2, up=True)

    def drain(self):
        while self.tasks:
            task = self.tasks.pop(0)
            try:
                (self.worker._do_manual if task.is_manual else self.worker._do_auto)(task)
            except self.hooks._StaleReplacement:
                self.worker.clear_pending()
                self.worker.clear_autocorrect_undo()
            finally:
                self.worker._correcting = False


@pytest.fixture
def editor(monkeypatch):
    instances = []
    def create(*args, **kwargs):
        result = _Editor(monkeypatch, *args, **kwargs)
        instances.append(result)
        return result
    yield create
    for instance in instances:
        instance.worker.shutdown()


def test_editor_learned_single_letter_does_not_corrupt_size_label(editor):
    ed = editor(force_uk={"д"})
    ed.type("size L ")
    ed.drain()
    assert ed.text == "size L "


def test_editor_manual_clears_old_word_before_continuation(editor):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size Д"
    ed.type("e ")
    ed.drain()
    ed.double_ctrl()
    ed.drain()
    assert ed.text.startswith("size Д")


def test_editor_click_fragment_is_not_a_whole_word(editor):
    ed = editor("prefix")
    ed.mouse._reset_input_context()
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "prefixghbdsn "


def test_editor_manual_stale_task_does_not_delete_new_text(editor):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    ed.type("x")
    ed.drain()
    assert ed.text == "size Lx"


def test_editor_physical_typing_during_worker_is_tracked(editor):
    ed = editor()
    ed.type("size ")
    ed.worker._correcting = True
    ed.type("L")
    ed.worker._correcting = False
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size Д"


def test_editor_auto_then_double_ctrl_and_undo_do_not_rewrite_prefix(editor):
    ed = editor("size ")
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "size привіт "
    assert ed.hook.phrase_buffer.copy() == []
    assert ed.hook._typed_scans == []
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size ghbdsn "
    assert ed.layout == 0x0409
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size ghbdsn "
    ed.type("e")
    assert ed.text == "size ghbdsn e"


def test_editor_manual_undo_then_typing_uses_restored_layout(editor):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    ed.drain()
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size L"
    assert ed.layout == 0x0409
    ed.type("e")
    assert ed.text == "size Le"


@pytest.mark.parametrize("position", [0, 3, 6])
def test_editor_manual_fragment_preserves_both_neighbors(editor, position):
    ed = editor("prefix suffix")
    ed.mouse._reset_input_context()
    ed.caret = position
    ed.type("ghbdsn")
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "prefix"[:position] + "привіт" + "prefix"[position:] + " suffix"


@pytest.mark.parametrize("navigation", [0x24, 0x23, 0x25, 0x27])
def test_editor_navigation_fragment_is_not_autocorrected(editor, navigation):
    ed = editor("prefix")
    ed.caret = 3
    ed.key(navigation)
    position = ed.caret
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "prefix"[:position] + "ghbdsn " + "prefix"[position:]


def test_editor_backspace_across_boundary_does_not_correct_suffix(editor):
    ed = editor()
    ed.type("prefix ")
    ed.key(0x08)
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "prefixghbdsn "


def test_editor_click_empty_field_preserves_first_word_autocorrection(editor):
    ed = editor()
    ed.mouse._reset_input_context()
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "привіт "


def test_editor_several_fast_autocorrections_preserve_contiguous_range(editor):
    ed = editor("size ")
    ed.type("ghbdsn xfc yt ")
    ed.drain()
    assert ed.text == "size привіт час не "
    ed.type("xfc ")
    ed.drain()
    assert ed.text == "size привіт час не час "


def test_editor_input_during_layout_activation_cancels_replacement(editor, monkeypatch):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    def race(layout):
        ed.type("x")  # The last sequence check must include this physical key.
        ed.set_layout(layout)
        monkeypatch.setattr(ed.hooks, "set_foreground_layout", ed.set_layout)
    monkeypatch.setattr(ed.hooks, "set_foreground_layout", race)
    ed.drain()
    assert ed.text == "size Lx"
    ed.type("e")
    assert ed.text == "size Lxe"


def test_editor_changed_text_without_physical_keys_cancels_replacement(editor):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    task = ed.tasks.pop()
    ed.text = "other text"  # An app replaced the content without a key event.
    ed.caret = len("size L")  # Keep the caret so the visible suffix is checked.
    try:
        with pytest.raises(ed.hooks._StaleReplacement) as stale:
            ed.worker._do_manual(task)
        assert str(stale.value) == "Visible suffix differs from observed input"
    finally:
        ed.worker._correcting = False
    assert ed.text == "other text"


def test_editor_old_tasks_cannot_revive_ranges_after_navigation(editor):
    ed = editor()
    ed.type("ghbdsn ")
    ed.key(0x24)
    ed.type("xfc ")
    ed.drain()
    assert ed.text == "xfc ghbdsn "
    assert ed.worker._pending_corrections == []


def test_editor_single_latin_word_in_english_context_is_preserved(editor):
    ed = editor()
    ed.type("size z ")
    ed.drain()
    assert ed.text == "size z "


@pytest.mark.parametrize("last", ["L", "hello"])
def test_editor_pending_batch_preserves_english_tail(editor, last):
    ed = editor()
    ed.type("ghbdsn " + last + " ")
    ed.drain()
    assert ed.text == "привіт " + last + " "
    assert ed.layout == 0x0409


def test_editor_manual_after_trailing_punctuation_skips_unsafe_range(editor):
    ed = editor()
    ed.type("size L")
    ed.key(0xBF, shifted=True)
    # The real editor receives punctuation, not an empty mock key.
    ed.insert("?")
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "size L?"


def test_editor_actual_dispatch_runs_commit_on_hook_thread(editor, monkeypatch):
    ed = editor()
    from qwasda.hooks import CorrectionWorker
    ed.worker._commit_thread_id = 123
    monkeypatch.setattr(ed.worker, "_dispatch_commit", CorrectionWorker._dispatch_commit.__get__(ed.worker))
    posted = threading.Event()
    monkeypatch.setattr(ed.hooks.user32, "PostThreadMessageW", lambda *args: posted.set() or True)
    ed.type("size L")
    ed.double_ctrl()
    task = ed.tasks.pop()
    errors = []
    def process():
        try:
            ed.worker._do_manual(task)
        except Exception as error:
            errors.append(error)
    thread = threading.Thread(target=process)
    thread.start()
    assert posted.wait(0.5)
    ed.worker.commit_pending()
    thread.join(0.5)
    assert not thread.is_alive()
    assert errors == []
    assert ed.text == "size Д"
    assert ed.hook.phrase_buffer.copy() == []


@pytest.mark.parametrize("manual", [False, True])
def test_editor_accessibility_reader_never_waits_on_hook_thread(editor, monkeypatch, manual):
    """A provider requiring the message thread must be read off that thread."""
    from qwasda.hooks import CorrectionWorker
    from qwasda.win32 import InputContext

    ed = editor()
    owner = threading.get_ident()
    provider_threads = []
    def context(read_text=False, *, allow_accessibility=True):
        if not read_text or not allow_accessibility:
            return InputContext(1, 2)
        provider_threads.append(threading.get_ident())
        if threading.get_ident() == owner:
            # Provider cannot reply while its hook/message thread is waiting.
            return InputContext(1, 2)
        value = ed.context(True)
        return InputContext(1, 2, value.text, value.start, value.end, (42, 1))
    monkeypatch.setattr(ed.hooks, "get_input_context", context)
    ed.worker._commit_thread_id = 123
    monkeypatch.setattr(ed.worker, "_dispatch_commit",
                        CorrectionWorker._dispatch_commit.__get__(ed.worker))
    posted = threading.Event()
    monkeypatch.setattr(ed.hooks.user32, "PostThreadMessageW", lambda *args: posted.set() or True)
    if manual:
        ed.type("size L")
        ed.double_ctrl()
    else:
        ed.type("ghbdsn ")
    errors = []
    def run():
        try:
            ed.drain()
        except BaseException as error:
            errors.append(error)
    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert posted.wait(1), errors
        ed.worker.commit_pending()
        worker.join(1)
        assert not worker.is_alive()
        assert not errors
        assert ed.text == ("size Д" if manual else "привіт ")
        assert provider_threads and all(ident != owner for ident in provider_threads)
        ed.type("e")
        assert ed.text == ("size Ду" if manual else "привіт у")
    finally:
        ed.worker.commit_pending()
        worker.join(1)


def test_editor_accessible_fragment_is_not_autocorrected(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor("prefix")
    def context(read_text=False, *, allow_accessibility=True):
        return ed.context(read_text) if allow_accessibility else InputContext(1, 2)
    monkeypatch.setattr(ed.hooks, "get_input_context", context)
    ed.mouse._reset_input_context()
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "prefixghbdsn "


def test_editor_input_after_accessibility_preflight_cancels_replacement(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    def context(read_text=False, *, allow_accessibility=True):
        return ed.context(read_text) if allow_accessibility else InputContext(1, 2)
    monkeypatch.setattr(ed.hooks, "get_input_context", context)
    ed.type("ghbdsn ")
    def dispatch(commit):
        ed.type("size L")
        commit()
    monkeypatch.setattr(ed.worker, "_dispatch_commit", dispatch)
    ed.drain()
    assert ed.text == "ghbdsn size L"


def test_editor_dispatch_rejects_new_input_before_commit(editor, monkeypatch):
    ed = editor()
    from qwasda.hooks import CorrectionWorker
    ed.worker._commit_thread_id = 123
    monkeypatch.setattr(ed.worker, "_dispatch_commit", CorrectionWorker._dispatch_commit.__get__(ed.worker))
    posted = threading.Event()
    monkeypatch.setattr(ed.hooks.user32, "PostThreadMessageW", lambda *args: posted.set() or True)
    ed.type("size L")
    ed.double_ctrl()
    task = ed.tasks.pop()
    errors = []
    def process():
        try:
            ed.worker._do_manual(task)
        except ed.hooks._StaleReplacement:
            errors.append("stale")
    thread = threading.Thread(target=process)
    thread.start()
    assert posted.wait(0.5)
    ed.type("x")
    ed.worker.commit_pending()
    thread.join(0.5)
    assert not thread.is_alive()
    assert errors == ["stale"]
    assert ed.text == "size Lx"


def test_atomic_replacement_is_one_input_array(monkeypatch):
    import ctypes

    from qwasda import win32
    calls = []
    def send_input(count, pointer, size):
        assert size == ctypes.sizeof(win32.INPUT)
        events = ctypes.cast(pointer, ctypes.POINTER(win32.INPUT))
        calls.append([(events[i].union.ki.wVk, events[i].union.ki.wScan,
                       events[i].union.ki.dwFlags) for i in range(count)])
        return count
    monkeypatch.setattr(win32.user32, "SendInput", send_input)
    win32.send_replacement(2, "Д ")
    assert calls == [[(8, 0, 0), (8, 0, 2), (8, 0, 0), (8, 0, 2),
                      (0, ord("Д"), 4), (0, ord("Д"), 6),
                      (0, ord(" "), 4), (0, ord(" "), 6)]]


def test_atomic_replacement_reports_partial_insertion(monkeypatch):
    from qwasda import win32
    monkeypatch.setattr(win32.user32, "SendInput", lambda *args: 1)
    with pytest.raises(OSError, match="complete replacement"):
        win32.send_replacement(1, "Д")


def test_editor_layout_switch_inside_word_preserves_old_prefix(editor):
    ed = editor()
    ed.type("size")
    ed.set_layout(0x0422)
    ed.type("l")
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "sizel"
    assert ed.layout == 0x0409


def test_editor_selection_change_cancels_manual_range(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda read=False, **kw: InputContext(1, 2, ed.text, 0, 4))
    ed.drain()
    assert ed.text == "size L"


def test_editor_unavailable_focus_cancels_manual_range(editor, monkeypatch):
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: None)
    ed.drain()
    assert ed.text == "size L"


def test_editor_opaque_context_skips_destructive_replacement(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    ed.type("size L")
    ed.double_ctrl()
    task = ed.tasks.pop()
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    try:
        with pytest.raises(ed.hooks._StaleReplacement) as stale:
            ed.worker._do_manual(task)
        assert str(stale.value) == "Editor cannot confirm the replacement range"
    finally:
        ed.worker._correcting = False
    assert ed.text == "size L"


def test_editor_temporarily_unreadable_hook_context_does_not_disable_auto(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    # A field may not answer while its physical key is still inside the hook.
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    ed.type("ghbdsn ")
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    ed.drain()
    assert ed.text == "привіт "
    assert ed.layout == 0x0422


def test_editor_ambiguous_start_is_confirmed_by_next_wrong_layout_word(editor):
    ed = editor()
    ed.worker.dict_loader.contains_en = lambda word: word in {"yt", "hello"}
    ed.worker.dict_loader.contains_uk = lambda word: word in {"не", "зрозуміти"}
    ed.type("yt phjpevsnb ")
    ed.drain()
    assert ed.text == "не зрозуміти "
    assert ed.layout == 0x0422


def test_editor_unreadable_worker_context_retains_run_until_next_boundary(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.type("ghbdsn ")
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    ed.drain()
    assert ed.text == "ghbdsn "
    assert ed.layout == 0x0409
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    ed.type("xfc ")
    ed.drain()
    assert ed.text == "привіт час "
    assert ed.layout == 0x0422


@pytest.mark.parametrize("cancel", ["navigation", "focus", "selection", "changed_text"])
def test_editor_deferred_unreadable_range_is_revalidated(editor, monkeypatch, cancel):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.type("ghbdsn ")
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    ed.drain()
    assert ed.worker._pending_corrections
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    if cancel == "navigation":
        ed.key(0x24)
        ed.key(0x23)
    ed.type("xfc ")
    if cancel == "focus":
        monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(3, 4))
    elif cancel == "selection":
        monkeypatch.setattr(ed.hooks, "get_input_context",
                            lambda *args, **kw: InputContext(1, 2, ed.text, 0, ed.caret))
    elif cancel == "changed_text":
        ed.text = "HELLO! " + ed.text[7:]
    ed.drain()
    if cancel == "navigation":
        assert ed.text == "ghbdsn час "
    else:
        assert ed.text == ("HELLO! " if cancel == "changed_text" else "ghbdsn ") + "xfc "
    assert ed.worker._pending_corrections == []


def test_editor_codex_like_field_recovers_entire_latin_start(editor, monkeypatch):
    from qwasda.conversion import scans_to_ukr
    from qwasda.win32 import InputContext

    ed = editor()
    words = ("yt", "vje", "phjpevsnb")
    expected = [scans_to_ukr([(ed.scan_by_char[ch], False) for ch in word]) for word in words]
    ed.worker.dict_loader.contains_en = lambda word: word == "yt"
    ed.worker.dict_loader.contains_uk = lambda word: word in expected
    def opaque(*args, **kw):
        return InputContext(1, 2)
    monkeypatch.setattr(ed.hooks, "get_input_context", opaque)
    for word in words[:2]:
        ed.type(word + " ")
        ed.drain()
    assert ed.text == "yt vje "
    ed.type(words[2] + " ")
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    ed.drain()
    assert ed.text == " ".join(expected) + " "
    assert ed.layout == 0x0422
    assert ed.worker._pending_corrections == []


def test_editor_immediate_english_name_preserves_valid_ukrainian_start(editor):
    ed = editor()
    ed.set_layout(0x0422)
    ed.worker.dict_loader.contains_en = lambda word: word == "wt"
    ed.worker.dict_loader.contains_uk = lambda word: word == "це"
    ed.worker.learning.force_en = {"clanfolk"}
    ed.type("wt clanfolk ")
    ed.drain()
    assert ed.text == "це clanfolk "


def test_editor_hook_snapshot_lag_does_not_disable_auto(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    ed.type("ghbdsn")
    # The preceding physical letter has not yet been handled by the editor.
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2, "ghbds", 5, 5))
    ed.key(0x20)
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    ed.drain()
    assert ed.text == "привіт "


def test_editor_accessibility_lag_waits_for_separator(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо", "привіт"}

    def lagging(read_text=False, **kwargs):
        # Chromium exposes no native text; its UIA text misses the separator.
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        if read_text and lagging.reads:
            lagging.reads -= 1
            return InputContext(1, 2, ed.text[:-1], ed.caret - 1, ed.caret - 1)
        return ed.context(read_text)

    lagging.reads = 2
    monkeypatch.setattr(ed.hooks, "get_input_context", lagging)
    ed.type("jj ")
    ed.drain()
    assert ed.text == "оо "
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_lag_waits_for_punctuation(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо"}

    def punctuation(vk):
        if vk == 0xBF:  # '/' key, Shift+7 on the English layout
            ed.insert("?")
            return True
        return False

    def lagging(read_text=False, **kwargs):
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        if read_text and lagging.reads:
            lagging.reads -= 1
            return InputContext(1, 2, ed.text[:-1], ed.caret - 1, ed.caret - 1)
        return ed.context(read_text)

    ed.key_effect = punctuation
    lagging.reads = 1
    monkeypatch.setattr(ed.hooks, "get_input_context", lagging)
    ed.type("jj")
    ed.key(0xBF, 0x35, shifted=True)
    ed.drain()
    assert ed.text == "оо,"
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_unreadable_reads_wait_for_text(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо", "привіт"}

    def republishing(read_text=False, **kwargs):
        # Discord/Chromium fail inside the provider while republishing the
        # field: the same focused editor reports no text at all.
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        if read_text and republishing.reads:
            republishing.reads -= 1
            return InputContext(1, 2)
        return ed.context(read_text)

    republishing.reads = 3
    monkeypatch.setattr(ed.hooks, "get_input_context", republishing)
    ed.type("jj ")
    ed.drain()
    assert ed.text == "оо "
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_unreadable_reads_wait_for_punctuation(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо"}

    def punctuation(vk):
        if vk == 0xBF:  # '/' key, Shift+7 on the English layout
            ed.insert("?")
            return True
        return False

    def republishing(read_text=False, **kwargs):
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        if read_text and republishing.reads:
            republishing.reads -= 1
            return InputContext(1, 2)
        return ed.context(read_text)

    ed.key_effect = punctuation
    republishing.reads = 2
    monkeypatch.setattr(ed.hooks, "get_input_context", republishing)
    ed.type("jj")
    ed.key(0xBF, 0x35, shifted=True)
    ed.drain()
    assert ed.text == "оо,"
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_unreadable_other_editor_is_not_waited(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо"}

    def other_focus(read_text=False, **kwargs):
        # A different window never becomes the observed range by waiting.
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        return InputContext(7, 8)

    monkeypatch.setattr(ed.hooks, "get_input_context", other_focus)
    ed.type("jj ")
    ed.drain()
    assert ed.text == "jj "
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_second_boundary_before_read(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"спогади"}

    def punctuation(vk):
        if vk == 0x30:  # '0' key, Shift+0 on the English layout
            ed.insert(")")
            return True
        return False

    def browser(read_text=False, **kwargs):
        # Chromium exposes no native text, so the caret is never observed.
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        return ed.context(read_text)

    ed.key_effect = punctuation
    monkeypatch.setattr(ed.hooks, "get_input_context", browser)
    ed.type("cgjuflb")
    ed.key(0x30, 0x0B, shifted=True)
    ed.key(0x30, 0x0B, shifted=True)
    ed.drain()
    assert ed.text == "спогади))"
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_second_boundary_keeps_word_characters(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"спогади"}

    def punctuation(vk):
        if vk == 0x30:
            ed.insert(")")
            return True
        return False

    def browser(read_text=False, **kwargs):
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        return ed.context(read_text)

    ed.key_effect = punctuation
    monkeypatch.setattr(ed.hooks, "get_input_context", browser)
    ed.type("cgjuflb")
    ed.key(0x30, 0x0B, shifted=True)
    # The next word is already being typed: never rewrite across it.
    ed.insert("x")
    ed.drain()
    assert ed.text == "cgjuflb)x"
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_lag_defers_run_until_next_boundary(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо", "привіт"}
    lagging = {"on": True}

    def lagging_context(read_text=False, **kwargs):
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        if read_text and lagging["on"]:
            return InputContext(1, 2, ed.text[:-1], ed.caret - 1, ed.caret - 1)
        return ed.context(read_text)

    monkeypatch.setattr(ed.hooks, "get_input_context", lagging_context)
    ed.type("jj ")
    ed.drain()
    assert ed.text == "jj "
    assert ed.worker._pending_corrections
    lagging["on"] = False
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "оо привіт "
    assert ed.worker._pending_corrections == []


def test_editor_accessibility_lag_does_not_mask_changed_text(editor, monkeypatch):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"оо"}

    def other_text(read_text=False, **kwargs):
        if not kwargs.get("allow_accessibility", True):
            return InputContext(1, 2)
        return InputContext(1, 2, "xx ", 3, 3)

    monkeypatch.setattr(ed.hooks, "get_input_context", other_text)
    ed.type("jj ")
    ed.drain()
    assert ed.text == "jj "
    assert ed.worker._pending_corrections == []


def test_editor_deferred_context_still_rejects_fragment(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor("prefix")
    ed.mouse._reset_input_context()
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    ed.type("ghbdsn ")
    monkeypatch.setattr(ed.hooks, "get_input_context", ed.context)
    ed.drain()
    assert ed.text == "prefixghbdsn "


@pytest.mark.parametrize("separator", [0x0D, 0x09])
def test_editor_unreadable_context_does_not_swallow_enter_or_tab(editor, monkeypatch, separator):
    from qwasda.win32 import InputContext
    ed = editor()
    monkeypatch.setattr(ed.hooks, "get_input_context", lambda *args, **kw: InputContext(1, 2))
    ed.type("ghbdsn")
    ed.key(separator)
    ed.drain()
    assert ed.text == "ghbdsn" + ("\n" if separator == 0x0D else "\t")


def test_editor_browser_context_preserves_auto_and_manual(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    def browser_context(read_text=False, **_kwargs):
        context = ed.context(read_text)
        return InputContext(context.foreground, context.focus, context.text,
                            context.start, context.end, (42, 3))
    monkeypatch.setattr(ed.hooks, "get_input_context", browser_context)
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "привіт "
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "ghbdsn "
    ed.type("size L")
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "ghbdsn size Д"


def test_editor_browser_focus_change_with_identical_text_cancels_range(editor, monkeypatch):
    from qwasda.win32 import InputContext
    ed = editor()
    element_id = (42, 3)
    def context(read_text=False, **_kwargs):
        base = ed.context(read_text)
        return InputContext(base.foreground, base.focus, base.text, base.start, base.end, element_id)
    monkeypatch.setattr(ed.hooks, "get_input_context", context)
    ed.type("size L")
    ed.double_ctrl()
    element_id = (42, 4)
    ed.drain()
    assert ed.text == "size L"


def test_editor_external_caret_move_to_identical_suffix_cancels_range(editor):
    ed = editor("L size ")
    ed.type("L")
    ed.double_ctrl()
    ed.caret = 1
    ed.drain()
    assert ed.text == "L size L"


@pytest.mark.parametrize("control_class", ["Edit", "RichEditD2DPT"])
def test_native_reader_returns_text_and_selection(monkeypatch, control_class):
    import ctypes

    from qwasda import win32
    monkeypatch.setattr(win32.user32, "GetForegroundWindow", lambda: 1)
    monkeypatch.setattr(win32.user32, "GetWindowThreadProcessId", lambda *args: 7)
    def gui_info(tid, pointer):
        ctypes.cast(pointer, ctypes.POINTER(win32.GUITHREADINFO)).contents.hwndFocus = 2
        return True
    monkeypatch.setattr(win32.user32, "GetGUIThreadInfo", gui_info)
    monkeypatch.setattr(win32, "fg_class", lambda hwnd: control_class)
    monkeypatch.setattr(win32.user32, "GetWindowLongW", lambda *args: 0)
    def message(hwnd, msg, wp, lp, flags, timeout, result):
        assert timeout == 10
        answer = 0
        if msg == 0x000E:
            answer = 6
        elif msg == 0x000D:
            buf = ctypes.create_unicode_buffer("size L")
            ctypes.memmove(lp, buf, ctypes.sizeof(buf))
            answer = 6
        elif msg == 0x00B0:
            ctypes.cast(wp, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = 6
            ctypes.cast(lp, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = 6
        ctypes.cast(result, ctypes.POINTER(ctypes.c_size_t)).contents.value = answer
        return True
    monkeypatch.setattr(win32.user32, "SendMessageTimeoutW", message)
    assert win32.get_input_context(True) == win32.InputContext(1, 2, "size L", 6, 6)


@pytest.mark.parametrize("control_class", ["Edit", "OpaqueControl"])
def test_hook_reader_never_falls_back_to_accessibility(monkeypatch, control_class):
    import ctypes
    from qwasda import win32
    monkeypatch.setattr(win32.user32, "GetForegroundWindow", lambda: 1)
    monkeypatch.setattr(win32.user32, "GetWindowThreadProcessId", lambda *args: 7)
    def gui_info(tid, pointer):
        ctypes.cast(pointer, ctypes.POINTER(win32.GUITHREADINFO)).contents.hwndFocus = 2
        return True
    monkeypatch.setattr(win32.user32, "GetGUIThreadInfo", gui_info)
    monkeypatch.setattr(win32, "fg_class", lambda hwnd: control_class)
    monkeypatch.setattr(win32.user32, "GetWindowLongW", lambda *args: 0)
    monkeypatch.setattr(win32.user32, "SendMessageTimeoutW", lambda *args: 0)
    def forbidden(context):
        pytest.fail("The hook reader must not wait for an accessibility provider")
    monkeypatch.setattr(win32, "_accessible_input_context", forbidden)
    assert win32.get_input_context(True, allow_accessibility=False) == win32.InputContext(1, 2)


def test_native_reader_unknown_control_never_reports_empty_text(monkeypatch):
    import ctypes

    from qwasda import win32
    monkeypatch.setattr(win32.user32, "GetForegroundWindow", lambda: 1)
    monkeypatch.setattr(win32.user32, "GetWindowThreadProcessId", lambda *args: 7)
    def gui_info(tid, pointer):
        ctypes.cast(pointer, ctypes.POINTER(win32.GUITHREADINFO)).contents.hwndFocus = 2
        return True
    monkeypatch.setattr(win32.user32, "GetGUIThreadInfo", gui_info)
    monkeypatch.setattr(win32, "fg_class", lambda hwnd: "Chrome_RenderWidgetHostHWND")
    assert win32.get_input_context(True) == win32.InputContext(1, 2)


def test_request_elevation_preserves_arguments_and_adds_marker(monkeypatch):
    from qwasda import admin

    monkeypatch.setattr(sys, "argv", ["qwasda.exe", "--config", "custom.json"])
    called = {}

    def fake_run_as_admin(*, args):
        called["args"] = args
        return True, None

    monkeypatch.setattr(admin, "run_as_admin", fake_run_as_admin)
    assert admin.request_elevation() == (True, None)
    assert called["args"] == ["--config", "custom.json", admin.ELEVATED_ARG]


def test_request_elevation_does_not_duplicate_marker(monkeypatch):
    from qwasda import admin

    monkeypatch.setattr(sys, "argv", ["qwasda.exe", admin.ELEVATED_ARG])
    monkeypatch.setattr(admin, "run_as_admin", lambda **kwargs: (True, None))
    admin.request_elevation()
    assert sys.argv.count(admin.ELEVATED_ARG) == 1


def test_json_logging_writes_structured_record(tmp_path):
    from qwasda.logging_config import initialize_logging, shutdown_logging

    initialize_logging(log_dir=tmp_path, console=False)
    try:
        logging.getLogger("phase1.test").info("hello", extra={"operation": "test"})
        for handler in logging.getLogger().handlers:
            handler.flush()
        record = (tmp_path / "qwasda.json.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        assert '"message": "hello"' in record
        assert '"operation": "test"' in record
    finally:
        shutdown_logging()


def test_crash_reporter_restores_exception_hook(tmp_path):
    from qwasda.crash_reporting import CrashReporter

    original = sys.excepthook
    original_thread = threading.excepthook
    reporter = CrashReporter()
    reporter.initialize(tmp_path)
    assert sys.excepthook != original
    assert threading.excepthook != original_thread
    reporter.shutdown()
    assert sys.excepthook is original
    assert threading.excepthook is original_thread


class _HealthyCheck:
    name = "fake"
    interval = 0.0

    def should_run(self):
        return True

    def run(self):
        from qwasda.health_monitor import ComponentHealth, HealthStatus

        return ComponentHealth(self.name, HealthStatus.HEALTHY, time.time())


def test_health_monitor_registers_and_runs_checks():
    from qwasda.health_monitor import HealthMonitor, HealthStatus

    monitor = HealthMonitor(check_interval=60, metrics_interval=60)
    monitor.register_check(_HealthyCheck())
    result = monitor.run_checks()
    assert result["fake"].status is HealthStatus.HEALTHY
    assert monitor.get_overall_status() is HealthStatus.HEALTHY


def test_watchdog_calls_callback_once_after_timeout():
    from qwasda.health_monitor import Watchdog

    called = threading.Event()
    watchdog = Watchdog(timeout=0.05, callback=called.set)
    watchdog.start()
    try:
        assert called.wait(1.0)
        time.sleep(0.06)
        assert called.is_set()
    finally:
        watchdog.stop()


def _hook_health_doubles():
    state = {
        "keyboard": {
            "registered": True,
            "generation": 1,
            "callback_seen": True,
            "callback_count": 1,
            "last_event_monotonic": 0.0,
        },
        "mouse": {
            "registered": True,
            "generation": 1,
            "callback_seen": True,
            "callback_count": 1,
            "last_event_monotonic": 0.0,
        },
    }

    class Hook:
        def __init__(self, name):
            self.name = name

        def is_installed(self):
            return state[self.name]["registered"]

        def health_snapshot(self):
            return dict(state[self.name])

    return state, Hook("keyboard"), Hook("mouse")


def test_hook_health_ignores_short_telemetry_gap(monkeypatch):
    from qwasda.health_monitor import HealthStatus, HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300, 400])
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    _, keyboard, mouse = _hook_health_doubles()
    stale = []
    check = HookHealthCheck(
        keyboard,
        mouse,
        on_stale=lambda request: stale.append(request),
        stale_after=25.0,
    )

    assert check.check().status is HealthStatus.HEALTHY
    for now in (5.0, 10.0, 20.0):
        clock["now"] = now
        assert check.check().status is HealthStatus.HEALTHY
    assert stale == []


def test_hook_health_requests_one_pair_recovery_after_long_stale_window(monkeypatch):
    from qwasda.health_monitor import HealthStatus, HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    _, keyboard, mouse = _hook_health_doubles()
    requests = []
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    result = check.check()

    assert result.status is HealthStatus.DEGRADED
    assert result.metadata["decision"] == "rearm_pair"
    assert requests[0]["affected_hooks"] == ("keyboard", "mouse")
    assert requests[0]["reason"] == "liveness"


def test_hook_health_recovers_only_stale_component(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    state["mouse"]["callback_count"] = 2
    state["mouse"]["last_event_monotonic"] = 26.0
    result = check.check()

    assert result.metadata["decision"] == "rearm_keyboard"
    assert requests[0]["affected_hooks"] == ("keyboard",)


def test_hook_health_rearm_success_resets_generation_and_starts_cooldown(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    check.check()
    check.mark_rearm_success(("keyboard", "mouse"))
    state["keyboard"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    state["mouse"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    clock["now"] = 31.0

    assert check.check().metadata["cooldown_active"] is True
    assert len(requests) == 1


def test_hook_health_waits_for_first_callback_of_new_generation(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    state["keyboard"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    state["mouse"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    clock["now"] = 60.0
    assert check.check().metadata["liveness"] == "healthy"
    assert requests == []


def test_hook_health_reports_registration_failure_separately(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    requests = []
    ticks = iter([100])

    class FailedHook:
        def is_installed(self):
            return False

        def health_snapshot(self):
            return {
                "registered": False,
                "generation": 1,
                "callback_seen": False,
                "callback_count": 0,
                "install_last_error": 5,
            }

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(FailedHook(), FailedHook(), on_stale=requests.append)

    result = check.check()

    assert result.metadata["liveness"] == "registration_failure"
    assert result.metadata["decision"] == "rearm_keyboard"
    assert requests[0]["reason"] == "registration_failure"


def test_hook_health_ignores_idle_hook_before_first_callback(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck, HealthStatus

    ticks = iter([100, 200, 300, 400])

    class Hook:
        def health_snapshot(self):
            return {"last_event_tick": None, "callback_seen": False, "generation": 1}

        def is_installed(self):
            return True

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(Hook(), Hook())
    assert all(check.check().status is HealthStatus.HEALTHY for _ in range(4))


def test_hook_health_keeps_callback_telemetry_in_metadata(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    class Hook:
        def health_snapshot(self):
            return {
                "last_event_tick": 10,
                "callback_seen": True,
                "callback_count": 7,
                "install_last_error": 5,
                "generation": 2,
            }

        def is_installed(self):
            return True

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: 10)
    result = HookHealthCheck(Hook(), Hook()).check()
    assert result.metadata["keyboard"]["callback_count"] == 7
    assert result.metadata["keyboard"]["install_last_error"] == 5


def test_increment_seq_never_waits_for_worker_correction_lock():
    from qwasda.hooks import CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    entered = threading.Event()
    release = threading.Event()

    def hold_worker_lock():
        with worker._lock:
            entered.set()
            release.wait(1.0)

    holder = threading.Thread(target=hold_worker_lock)
    holder.start()
    assert entered.wait(1.0)
    try:
        result = []
        caller = threading.Thread(target=lambda: result.append(worker.increment_seq()))
        caller.start()
        caller.join(0.2)
        assert not caller.is_alive()
        assert result == [1]
    finally:
        release.set()
        holder.join(1.0)
        worker.shutdown()


def test_engine_cleanup_is_idempotent_and_cleans_in_reverse_order(monkeypatch):
    from qwasda import engine

    calls = []
    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._cleanup_done = False
    app._running = True
    app._health_monitor = MagicMock()
    app.tray = MagicMock()
    app.kb_hook = MagicMock()
    app.mouse_hook = MagicMock()
    app.worker = MagicMock()
    app.single_instance = MagicMock()

    for resource, method in (
        (app._health_monitor, "stop"),
        (app.tray, "stop"),
        (app.kb_hook, "uninstall"),
        (app.mouse_hook, "uninstall"),
        (app.worker, "shutdown"),
        (app.single_instance, "release"),
    ):
        getattr(resource, method).side_effect = lambda r=resource, m=method: calls.append(
            (id(r), m)
        )

    monkeypatch.setattr(engine, "shutdown_logging", lambda: calls.append(("global", "logging")))
    monkeypatch.setattr(
        engine, "shutdown_crash_reporting", lambda: calls.append(("global", "crash"))
    )
    app._cleanup()
    app._cleanup()

    assert [method for _, method in calls] == [
        "stop",
        "stop",
        "uninstall",
        "uninstall",
        "shutdown",
        "release",
        "logging",
        "crash",
    ]
    assert calls[:5] == [
        (id(app._health_monitor), "stop"),
        (id(app.tray), "stop"),
        (id(app.mouse_hook), "uninstall"),
        (id(app.kb_hook), "uninstall"),
        (id(app.worker), "shutdown"),
    ]
    assert app._cleanup_done


def test_exit_callback_posts_quit_to_main_message_thread(monkeypatch):
    from qwasda import engine

    posted = []
    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._running = True
    app._message_thread_id = 4242
    app.tray = MagicMock()
    monkeypatch.setattr(
        engine.user32,
        "PostThreadMessageW",
        lambda thread_id, message, wparam, lparam: posted.append(
            (thread_id, message, wparam, lparam)
        ),
    )

    app._request_exit()

    assert not app._running
    assert app._shutdown_reason == "tray exit"
    assert posted == [(4242, engine.WM_QUIT, 0, 0)]
    app.tray.stop.assert_called_once_with()


def test_resume_event_is_forwarded_to_message_thread(monkeypatch):
    from qwasda import engine
    from qwasda.win32 import PBT_APMRESUMEAUTOMATIC, PBT_APMSUSPEND

    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._message_thread_id = 4242
    posted = []
    monkeypatch.setattr(
        engine.user32,
        "PostThreadMessageW",
        lambda tid, msg, wparam, lparam: posted.append((tid, msg, wparam, lparam)),
    )

    app._on_power_event(PBT_APMSUSPEND)
    app._on_power_event(PBT_APMRESUMEAUTOMATIC)

    assert posted == [(4242, engine.WM_APP_REARM_HOOKS, PBT_APMRESUMEAUTOMATIC, 0)]


def test_rearm_hooks_resets_state_and_reinstalls_keyboard_before_mouse():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app._rearm_lock = threading.Lock()
    app._hook_hinst = 123
    app.phrase_buffer = MagicMock()
    app.typed_scans = [1]
    app.caret_guard = MagicMock()
    events = []

    class Worker:
        def increment_seq(self):
            events.append("seq")

        def clear_pending(self):
            events.append("pending")

        def clear_autocorrect_undo(self):
            events.append("undo")

    class Hook:
        _install_generation = 7

        def reset_runtime_state(self):
            events.append("reset")

        def uninstall(self):
            events.append("kb-uninstall")

        def install(self, hinst):
            events.append(("kb-install", hinst))
            return True

    class Mouse:
        def uninstall(self):
            events.append("mouse-uninstall")

        def install(self, hinst):
            events.append(("mouse-install", hinst))
            return True

    app.worker = Worker()
    app.kb_hook = Hook()
    app.mouse_hook = Mouse()
    app.tray = None

    assert app._rearm_hooks() is True
    assert events == [
        "seq",
        "pending",
        "undo",
        "reset",
        "mouse-uninstall",
        "kb-uninstall",
        ("kb-install", 123),
        ("mouse-install", 123),
    ]


def test_rearm_hooks_notifies_only_after_real_registration_failures():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app._rearm_lock = threading.Lock()
    app._hook_hinst = 123
    app._rearm_posted = threading.Event()
    app.phrase_buffer = MagicMock()
    app.typed_scans = []
    app.caret_guard = MagicMock()
    app.worker = MagicMock()
    app.tray = MagicMock()
    app._hook_health_check = None

    class FailedHook:
        _install_generation = 1
        _install_last_error = 5

        def reset_runtime_state(self):
            pass

        def uninstall(self):
            pass

        def install(self, _hinst):
            return False

    class HealthyMouse:
        _install_generation = 1
        _install_last_error = None

        def uninstall(self):
            pass

        def install(self, _hinst):
            return True

    app.kb_hook = FailedHook()
    app.mouse_hook = HealthyMouse()

    assert app._rearm_hooks("liveness", ("keyboard",)) is False
    app.tray.notify.assert_called_once_with("Qwasda не змогла відновити input hooks", "Qwasda")


def test_correction_worker_state_lock_is_reentrant():
    from qwasda.hooks import CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    try:
        assert worker._lock.acquire(blocking=False)
        try:
            assert worker._lock.acquire(blocking=False)
            worker._lock.release()
        finally:
            worker._lock.release()
    finally:
        worker.shutdown()


def test_dictionary_loading_finishes_before_input_is_enabled():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app.dict_loader = MagicMock(dicts_loaded=True)
    app.dict_loader.load_cached_or_async.return_value = False
    logger = MagicMock()

    assert app._prepare_dictionaries(logger) is True
    app.dict_loader.load_cached_or_async.assert_called_once_with()
    app.dict_loader.wait_loaded.assert_called_once_with()
    logger.error.assert_not_called()


def test_first_word_is_corrected_without_prior_phrase_context(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    word_scans = [(scan_by_char[character], False) for character in "zrfcm"]
    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.return_value = False
    dict_loader.contains_uk.side_effect = lambda word: word == "якась"
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(block_en=set(), block_uk=set(), force_en=set(), force_uk=set()),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=False),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replace = MagicMock()
    monkeypatch.setattr(worker, "_replace_single", replace)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        worker._input_seq = 1
        worker._do_auto(
            CorrectionTask(word_scans, LANG_ENGLISH, 0x20, False, seq=1)
        )

        replace.assert_called_once_with(6, "якась", LANG_UKRAINIAN, 0x20, False, " ")
    finally:
        worker.shutdown()


def test_worker_recovers_after_failed_first_task(monkeypatch):
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    process = MagicMock(side_effect=[RuntimeError("first task failed"), None])
    monkeypatch.setattr(worker, "_do_auto", process)
    try:
        first = CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=1)
        second = CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2)
        worker.enqueue(first)
        worker.enqueue(second)
        worker._queue.join()

        assert process.call_count == 2
        assert worker._correcting is False
    finally:
        worker.shutdown()


def test_manual_switch_undoes_autocorrect_before_converting_phrase(monkeypatch):
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    try:
        worker._autocorrect_undo_available = True
        worker._last_autocorrect = ([(30, False)], 0x0409, 0x0422, "ф", 0x20, False, " ", " ")
        undo = MagicMock()
        monkeypatch.setattr(worker, "_undo_autocorrect", undo)
        monkeypatch.setattr(worker, "_replace_phrase", MagicMock())

        worker._do_manual(
            CorrectionTask(
                scans=[],
                layout=0,
                sep_vk=0,
                sep_shifted=False,
                seq=0,
                is_manual=True,
                phrase=[("w", [(30, False)])],
            )
        )

        undo.assert_called_once_with()
        worker._replace_phrase.assert_not_called()
    finally:
        worker.shutdown()


def test_manual_switch_undoes_only_the_last_manual_suffix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {char: scan for scan, char in SCAN_ENG.items()}
    scans = [(scan_by_char[c], False) for c in "papers"]
    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.return_value = True
    dict_loader.contains_uk.return_value = False
    config = MagicMock(
        min_autocorrect_len=2,
        min_en_to_uk=2,
        learning_enabled=False,
        ru_to_uk_enabled=True,
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(force_en=set(), force_uk=set(), block_en=set(), block_uk=set()),
        config=config,
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replace = MagicMock()
    monkeypatch.setattr(worker, "_replace_phrase", replace)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        task = CorrectionTask([], 0, 0, False, 0, is_manual=True, phrase=[("w", scans)])
        worker._do_manual(task)
        assert replace.call_args.args[2] == LANG_ENGLISH

        worker.get_layout = MagicMock(return_value=LANG_ENGLISH)
        worker._do_manual(task)
        assert replace.call_args.args[2] == LANG_UKRAINIAN
        assert replace.call_args.args[1] == len(scans)
    finally:
        worker.shutdown()


def test_replacement_switches_layout_before_atomic_input(editor, monkeypatch):
    ed = editor()
    events = []
    def change_layout(layout):
        events.append(("layout", layout))
        ed.set_layout(layout)
    def replace(*args):
        events.append(("replace", ed.layout))
        ed.replace(*args)
    monkeypatch.setattr(ed.hooks, "set_foreground_layout", change_layout)
    monkeypatch.setattr(ed.hooks, "send_replacement", replace)
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "привіт "
    assert events == [("layout", 0x0422), ("replace", 0x0422)]


def test_pending_correction_keeps_short_middle_word_and_target_layout(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=3),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    # The shipped dictionaries contain both target readings; the pending
    # batch may only convert the middle word because of that evidence.
    target_words = {"\u0446\u0456", "\u0442\u0443\u0447\u0435"}
    worker.dict_loader.contains_en.side_effect = lambda word: False
    worker.dict_loader.contains_uk.side_effect = lambda word: word in target_words
    replacements = iter(
        [
            ("\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN),
            (None, None),
            (None, None),
        ]
    )
    batch = MagicMock()
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: next(replacements),
    )
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker._input_seq = 2
        worker._do_auto(
            CorrectionTask(scans("ntgth"), LANG_ENGLISH, 0x20, False, seq=1, sep_text=" ")
        )
        worker._input_seq = 3
        worker._do_auto(
            CorrectionTask(scans("ws"), LANG_ENGLISH, 0xBC, False, seq=2, sep_text=",")
        )

        assert worker._pending_corrections == [
            (5, "\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN, 0x20, False, "ntgth", " ", " "),
            (2, "\u0446\u0456", LANG_UKRAINIAN, 0xBC, False, "ws", ",", ","),
        ]

        worker._do_auto(
            CorrectionTask(scans("next"), LANG_ENGLISH, 0x20, False, seq=3, sep_text=" ")
        )

        batch.assert_called_once_with(
            [
                (5, "\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN, 0x20, False, "ntgth", " ", " "),
                (2, "\u0446\u0456", LANG_UKRAINIAN, 0xBC, False, "ws", ",", ","),
            ],
            4,
            "\u0442\u0443\u0447\u0435",
            LANG_UKRAINIAN,
            0x20,
            False,
            " ",
        )
    finally:
        worker.shutdown()


def test_auto_correction_uses_layout_captured_at_word_boundary(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replacement = MagicMock(return_value=(None, None))
    monkeypatch.setattr("qwasda.conversion.autocorrect_replacement", replacement)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker._input_seq = 1
        worker._do_auto(
            CorrectionTask([(0x19, True)], LANG_ENGLISH, 0xBF, True, seq=1)
        )

        assert replacement.call_args.args[1] == LANG_ENGLISH
    finally:
        worker.shutdown()


def test_empty_space_flushes_pending_word_terminated_by_punctuation(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replacements = iter([("Здається", LANG_UKRAINIAN), (None, None)])
    batch = MagicMock()
    sleeper = MagicMock()
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: next(replacements),
    )
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", sleeper)

    try:
        word_scans = [(index, False) for index in range(9)]
        worker._input_seq = 2
        worker._do_auto(
            CorrectionTask(word_scans, LANG_ENGLISH, 0xBF, True, seq=1)
        )
        assert worker._pending_corrections == [
            (9, "Здається", LANG_UKRAINIAN, 0xBF, True, "", "", ",")
        ]

        worker._do_auto(
            CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2)
        )

        batch.assert_called_once_with(
            [(9, "Здається", LANG_UKRAINIAN, 0xBF, True, "", "", ",")],
            0,
            "",
            LANG_UKRAINIAN,
            0x20,
            False,
            "",
        )
        assert worker._pending_corrections == []
        # The stale first word (seq=1 vs current seq=2) only accumulates a
        # pending range; sleeping for it would build a backlog during fast
        # typing.
        sleeper.assert_not_called()
    finally:
        worker.shutdown()


def test_later_layout_context_converts_ambiguous_phrase_prefix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "ye"
    dict_loader.contains_uk.side_effect = lambda word: word in {"ну", "час"}
    learning = MagicMock(
        block_en=set(),
        block_uk=set(),
        force_en=set(),
        force_uk=set(),
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        tasks = [
            CorrectionTask(scans("ye"), LANG_ENGLISH, 0xBF, True, seq=1),
            CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2),
            CorrectionTask(scans("zrbcm"), LANG_ENGLISH, 0x20, False, seq=3),
            # Physical ``xfc`` reads as ``час`` after the user/application has
            # switched to Ukrainian, confirming the language of the prefix.
            CorrectionTask(scans("xfc"), LANG_UKRAINIAN, 0x20, False, seq=4),
        ]
        for task in tasks:
            worker._input_seq = task.seq
            worker._do_auto(task)

        batch.assert_called_once_with(
            [
                (2, "ну", LANG_UKRAINIAN, 0xBF, True, "ye", "", ","),
                (0, "", LANG_UKRAINIAN, 0x20, False, "", "", " "),
                (5, "якись", LANG_UKRAINIAN, 0x20, False, "zrbcm", "", " "),
            ],
            3,
            "час",
            LANG_UKRAINIAN,
            0x20,
            False,
            "",
        )
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_manual_switch_learns_ambiguous_dictionary_word():
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    word_scans = [(scan_by_char[character], False) for character in "ye"]
    learning = MagicMock()
    learning.learn_valid_word.return_value = True
    worker = CorrectionWorker(
        dict_loader=MagicMock(dicts_loaded=True),
        learning=learning,
        config=MagicMock(min_autocorrect_len=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    try:
        worker._learn_from_phrase([("w", word_scans)], LANG_ENGLISH, LANG_UKRAINIAN)

        learning.learn_valid_word.assert_called_once_with("ну", LANG_UKRAINIAN)
        learning.save.assert_called_once_with()
    finally:
        worker.shutdown()


def test_layout_change_does_not_rewrite_valid_mixed_language_prefix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "ye"
    dict_loader.contains_uk.side_effect = lambda word: word in {"ну", "час"}
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(block_en=set(), block_uk=set(), force_en=set(), force_uk=set()),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        worker._input_seq = 1
        worker._do_auto(CorrectionTask(scans("ye"), LANG_ENGLISH, 0x20, False, seq=1))
        worker._input_seq = 2
        worker._do_auto(CorrectionTask(scans("xfc"), LANG_UKRAINIAN, 0x20, False, seq=2))

        batch.assert_not_called()
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_late_english_name_does_not_rewrite_valid_ukrainian_sentence(monkeypatch):
    from qwasda import LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "wt"
    dict_loader.contains_uk.side_effect = lambda word: word in {"це", "слово"}
    learning = MagicMock(
        block_en=set(),
        block_uk=set(),
        force_en={"clanfolk"},
        force_uk=set(),
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replace_single = MagicMock()
    replace_batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_single", replace_single)
    monkeypatch.setattr(worker, "_replace_batch", replace_batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        tasks = [
            CorrectionTask(scans("wt"), LANG_UKRAINIAN, 0x20, False, seq=1),
            CorrectionTask(scans("ckjdj"), LANG_UKRAINIAN, 0x20, False, seq=2),
            CorrectionTask(scans("clanfolk"), LANG_UKRAINIAN, 0x20, False, seq=3),
        ]
        for task in tasks:
            worker._input_seq = task.seq
            worker._do_auto(task)

        replace_batch.assert_not_called()
        replace_single.assert_called_once_with(
            len("clanfolk") + 1, "clanfolk", 0x0409, 0x20, False, " "
        )
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_keyboard_hook_enqueues_empty_space_after_punctuation(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, WM_KEYDOWN

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 7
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
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    event = KBDLLHOOKSTRUCT(vkCode=0x20, scanCode=0x39, flags=0, time=0)

    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(event))

    task = worker.enqueue.call_args.args[0]
    assert task.scans == []
    assert task.layout == LANG_ENGLISH
    assert task.sep_vk == 0x20
    assert task.seq == 7
    assert task.input_reserved is False
    worker.reserve_input.assert_not_called()


def test_keyboard_hook_never_suppresses_enter_and_skips_correction(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_RETURN, WM_KEYDOWN

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 9
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    phrase_buffer = MagicMock()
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
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    event = KBDLLHOOKSTRUCT(vkCode=VK_RETURN, scanCode=0x1C, flags=0, time=0)

    result = hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(event))

    # M4.2: Enter must reach the application now.  Autocorrection is skipped
    # instead of being replayed as a character after the key action.
    assert result == 0
    worker.enqueue.assert_not_called()
    worker.clear_pending.assert_called_once_with()
    phrase_buffer.clear.assert_called_once_with()
    phrase_buffer.add_sep.assert_not_called()


def test_keyboard_hook_does_not_reserve_input_at_first_word_boundary():
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook

    worker = MagicMock()
    worker._input_seq = 11
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(),
        enabled_flag=threading.Event(),
        get_layout_func=MagicMock(),
    )
    scans = [(0x19, True), (0x26, False), (0x21, False)]

    hook._enqueue_auto(scans, LANG_ENGLISH, 0xBF, True)

    worker.reserve_input.assert_not_called()
    task = worker.enqueue.call_args.args[0]
    assert task.scans == scans
    assert task.seq == 11
    assert task.input_reserved is False


def test_keyboard_hook_keeps_layout_from_first_letter_when_layout_changes(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_SHIFT, WM_KEYDOWN

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 12
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=caret_guard,
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr(
        "qwasda.hooks.user32.GetKeyState",
        lambda vk: 0x8000 if vk == VK_SHIFT else 0,
    )

    first_letter = KBDLLHOOKSTRUCT(
        vkCode=ord("Z"), scanCode=scan_by_char["z"], flags=0, time=0
    )
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(first_letter))
    assert hook._word_layout == LANG_ENGLISH

    expected_scans = [
        (scan_by_char["z"], True),
        (scan_by_char["r"], False),
        (scan_by_char["o"], False),
        (scan_by_char["j"], False),
    ]
    hook._typed_scans = list(expected_scans)
    get_layout.return_value = LANG_UKRAINIAN
    space = KBDLLHOOKSTRUCT(vkCode=0x20, scanCode=0x39, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(space))

    task = worker.enqueue.call_args.args[0]
    assert task.layout == LANG_ENGLISH
    assert task.scans == expected_scans
    # The word layout stays the captured one; the extra probe resolves the
    # separator character from the layout that actually types it.
    assert get_layout.call_count == 2


def test_keyboard_hook_captures_first_letter_immediately_after_alt_release(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_LMENU, WM_KEYDOWN, WM_KEYUP

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 13
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr("qwasda.hooks.user32.GetKeyState", lambda vk: 0)

    alt = KBDLLHOOKSTRUCT(vkCode=VK_LMENU, scanCode=0x38, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(alt))
    hook._hook_proc(0, WM_KEYUP, ctypes.addressof(alt))

    scan_y = next(scan for scan, character in SCAN_ENG.items() if character == "y")
    first_letter = KBDLLHOOKSTRUCT(vkCode=ord("Y"), scanCode=scan_y, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(first_letter))

    assert hook._typed_scans == [(scan_y, False)]
    assert hook._word_layout == LANG_ENGLISH


def test_keyboard_hook_restores_word_layout_after_backspace_edit(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_UKR
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_BACK, WM_KEYDOWN

    scan_by_char = {character: scan for scan, character in SCAN_UKR.items()}
    worker = MagicMock(_correcting=False, _input_seq=20)
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    hook._typed_scans = [
        (scan_by_char["л"], False),
        (scan_by_char["о"], False),
        (scan_by_char["г"], False),
    ]
    hook._word_layout = LANG_UKRAINIAN
    restored = []
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr("qwasda.hooks.set_foreground_layout", restored.append)
    monkeypatch.setattr("qwasda.hooks.user32.GetKeyState", lambda vk: 0)

    backspace = KBDLLHOOKSTRUCT(vkCode=VK_BACK, scanCode=0x0E, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(backspace))

    assert hook._typed_scans == [
        (scan_by_char["л"], False),
        (scan_by_char["о"], False),
    ]
    assert restored == [LANG_UKRAINIAN]

    get_layout.return_value = LANG_UKRAINIAN
    letter = KBDLLHOOKSTRUCT(
        vkCode=ord("H"), scanCode=scan_by_char["р"], flags=0, time=0
    )
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(letter))

    assert hook._typed_scans[-1] == (scan_by_char["р"], False)
    assert restored == [LANG_UKRAINIAN]


def test_win_space_layout_switch_preserves_deferred_phrase_context(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_LWIN, VK_SPACE, WM_KEYDOWN

    worker = MagicMock(_correcting=False, _input_seq=0)
    enabled = threading.Event()
    enabled.set()
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)

    win = KBDLLHOOKSTRUCT(vkCode=VK_LWIN, scanCode=0x5B, flags=0, time=0)
    space = KBDLLHOOKSTRUCT(vkCode=VK_SPACE, scanCode=0x39, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(win))
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(space))

    worker.clear_pending.assert_not_called()


def test_worker_boundary_task_does_not_block_input(monkeypatch):
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: (None, None),
    )
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker.enqueue(
            CorrectionTask(
                [(0x19, True)],
                LANG_ENGLISH,
                0x20,
                False,
                seq=0,
                    input_reserved=False,
                )
            )
        worker._queue.join()
    finally:
        worker.shutdown()


def test_mouse_click_resets_context_and_requires_caret_evidence():
    from qwasda.hooks import MouseHook, PhraseBuffer

    phrase_buffer = PhraseBuffer()
    worker = MagicMock()
    keyboard_hook = MagicMock()
    keyboard_hook._typed_scans = []
    caret_guard = MagicMock()
    mouse_hook = MouseHook(phrase_buffer, worker, keyboard_hook, caret_guard)

    mouse_hook._reset_input_context()

    worker.increment_seq.assert_called_once_with()
    keyboard_hook.clear_typed_scans.assert_called_once_with()
    assert phrase_buffer.copy() == []
    worker.clear_pending.assert_called_once_with()
    worker.clear_autocorrect_undo.assert_called_once_with()
    caret_guard.on_nav.assert_called_once_with()
    caret_guard.on_focus_change.assert_not_called()


def test_mouse_click_with_stale_typed_context_requires_caret_evidence():
    from qwasda.hooks import MouseHook, PhraseBuffer

    phrase_buffer = PhraseBuffer()
    phrase_buffer.add_letter(0x10, False)
    worker = MagicMock()
    keyboard_hook = MagicMock()
    keyboard_hook._typed_scans = [(0x10, False)]
    caret_guard = MagicMock()
    mouse_hook = MouseHook(phrase_buffer, worker, keyboard_hook, caret_guard)

    mouse_hook._reset_input_context()

    keyboard_hook.clear_typed_scans.assert_called_once_with()
    assert phrase_buffer.copy() == []
    caret_guard.on_nav.assert_called_once_with()
    caret_guard.on_focus_change.assert_not_called()


# =============================================================================
# Regression tests from the 2026-11 audit (F1-F5)
#
# These tests intentionally describe the expected user-visible behaviour and
# currently fail on HEAD 497e8b9.  Production code is not changed here.
# =============================================================================


def test_pending_batch_after_enter_does_not_drop_the_key(editor):
    """F1: a physical Enter must survive between two words during a race."""
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(VK_RETURN)  # Enter acts immediately; it is not swallowed
    ed.type("xfc")  # the next word races a queued correction
    ed.key(0x20)
    ed.drain()

    # The specification does not require a particular autocorrection winner.
    # The invariant is that Enter survives exactly once between the two words.
    assert ed.text.count("\n") == 1
    before, after = ed.text.split("\n")
    assert before.rstrip() in {"ghbdsn", "\u043f\u0440\u0438\u0432\u0456\u0442"}
    assert after.rstrip() in {"xfc", "\u0447\u0430\u0441"}
    assert ed.worker._pending_corrections == []


def test_pending_batch_preserves_ukrainian_single_letter(editor):
    """F2: a valid single-letter Ukrainian word must survive a pending batch."""
    from qwasda.win32 import LANG_UKRAINIAN

    ed = editor()
    ed.layout = LANG_UKRAINIAN
    ed.type("hello ")  # read as "руддщ", auto-corrected to English "hello"
    ed.type("z ")  # read as the valid Ukrainian word "я"
    ed.drain()

    assert ed.text == "hello \u044f "


@pytest.mark.parametrize(
    "vk,scan,char",
    [
        (0xBC, 0x33, ","),
        (0xBE, 0x34, "."),
        (0xBA, 0x27, ";"),
    ],
)
def test_manual_conversion_preserves_ascii_punctuation(editor, vk, scan, char):
    """F3: manual conversion must not turn ASCII punctuation into letters."""
    ed = editor()
    ed.type("ghbdsn")
    ed.key(vk, scan=scan)
    ed.double_ctrl()
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442" + char


@pytest.mark.parametrize(
    "vk,scan,shifted,char",
    [
        (0xC0, 0x29, False, "`"),
        (0xC0, 0x29, True, "~"),
        (0xDB, 0x1A, False, "["),
        (0xDB, 0x1A, True, "{"),
        (0xDD, 0x1B, False, "]"),
        (0xDD, 0x1B, True, "}"),
        (0xBA, 0x27, False, ";"),
        (0xBA, 0x27, True, ":"),
        (0xDE, 0x28, False, "'"),
        (0xDE, 0x28, True, '"'),
        (0xDC, 0x2B, False, "\\"),
        (0xDC, 0x2B, True, "|"),
        (0xBC, 0x33, False, ","),
        (0xBC, 0x33, True, "<"),
        (0xBE, 0x34, False, "."),
        (0xBE, 0x34, True, ">"),
    ],
)
def test_manual_conversion_preserves_all_oem_punctuation(
    editor, vk, scan, shifted, char
):
    """F3: every Ukrainian OEM letter position keeps typed English punctuation."""
    ed = editor()
    ed.type("ghbdsn")
    ed.key(vk, scan=scan, shifted=shifted)
    ed.double_ctrl()
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442" + char
    assert ed.caret == len(ed.text)
    assert len(ed.replacements) == 1


def test_manual_conversion_preserves_punctuation_inside_word(editor):
    """F3: punctuation between two letter runs is kept in one replacement."""
    ed = editor()
    ed.type("ghbdsn")
    ed.key(0xBC, scan=0x33)
    ed.type("rfr")
    ed.double_ctrl()
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442,\u043a\u0430\u043a"
    assert ed.caret == len(ed.text)
    assert len(ed.replacements) == 1


def test_manual_conversion_undo_restores_oem_punctuation(editor):
    """F3: undo restores the exact source text, including punctuation."""
    ed = editor()
    ed.type("ghbdsn")
    ed.key(0xBC, scan=0x33)
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442,"

    ed.double_ctrl()
    ed.drain()

    assert ed.text == "ghbdsn,"
    assert ed.caret == len(ed.text)


def test_manual_conversion_after_autocorrect_preserves_punctuation(editor):
    """F3: a later manual conversion still keeps OEM punctuation."""
    from qwasda.win32 import LANG_ENGLISH

    ed = editor()
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 "

    ed.layout = LANG_ENGLISH
    ed.type("ghbdsn")
    ed.key(0xBC, scan=0x33)
    ed.double_ctrl()
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 \u043f\u0440\u0438\u0432\u0456\u0442,"


def test_correct_layout_word_with_punctuation_is_not_auto_corrected(editor):
    """F3: normal English typing with punctuation stays untouched."""
    ed = editor()
    ed.type("hello")
    ed.key(0xBC, scan=0x33)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "hello, "


def test_manual_conversion_uk_to_en_keeps_oem_positions(editor):
    """F3: UK→EN manual conversion still reads OEM positions as English keys."""
    from qwasda.win32 import LANG_UKRAINIAN

    ed = editor()
    ed.layout = LANG_UKRAINIAN
    ed.type("ghbdsn")
    ed.key(0xBC, scan=0x33)
    ed.double_ctrl()
    ed.drain()

    assert ed.text == "ghbdsn,"


@pytest.mark.parametrize(
    "vk,scan,shifted,char",
    [
        (0xBF, 0x35, False, "."),
        (0xBF, 0x35, True, ","),
        (0x37, 0x08, True, "?"),
        (0x34, 0x05, True, ";"),
        (0x36, 0x07, True, ":"),
    ],
)
def test_autocorrect_after_layout_specific_punctuation(
    editor, vk, scan, shifted, char
):
    """F4: the separator must match the character the layout actually types."""
    from qwasda.win32 import LANG_UKRAINIAN

    ed = editor()
    ed.layout = LANG_UKRAINIAN
    ed.type("hello")
    ed.key(vk, scan=scan, shifted=shifted)
    ed.insert(char)
    ed.drain()

    assert ed.text == "hello" + char


@pytest.mark.parametrize(
    "vk,scan,shifted,char",
    [
        (0xBF, 0x35, False, "."),
        (0xBF, 0x35, True, ","),
    ],
)
def test_undo_after_layout_specific_punctuation(editor, vk, scan, shifted, char):
    """F4: undo restores the word and keeps the typed separator."""
    from qwasda.win32 import LANG_UKRAINIAN

    ed = editor()
    ed.layout = LANG_UKRAINIAN
    ed.type("hello")
    ed.key(vk, scan=scan, shifted=shifted)
    ed.insert(char)
    ed.drain()
    assert ed.text == "hello" + char

    ed.double_ctrl()
    ed.drain()
    assert ed.text == "\u0440\u0443\u0434\u0434\u0449" + char


@pytest.mark.parametrize("shifted,char", [(False, "/"), (True, "?")])
def test_english_layout_punctuation_is_not_autocorrected(editor, shifted, char):
    """F4: the English reading of the same key keeps its own character."""
    from qwasda.win32 import LANG_ENGLISH

    ed = editor()
    ed.layout = LANG_ENGLISH
    ed.type("hello")
    ed.key(0xBF, scan=0x35, shifted=shifted)
    ed.insert(char)
    ed.drain()

    assert ed.text == "hello" + char
    assert ed.replacements == []


def test_enter_after_layout_specific_punctuation_passes_once(editor):
    """F4/M4.2: Enter stays physical and autocorrection is skipped."""
    from qwasda.win32 import LANG_UKRAINIAN, VK_RETURN

    ed = editor()
    ed.layout = LANG_UKRAINIAN
    ed.type("hello")
    ed.key(0xBF, scan=0x35, shifted=True)
    ed.insert(",")
    ed.key(VK_RETURN)
    ed.drain()

    assert ed.text == "\u0440\u0443\u0434\u0434\u0449,\n"
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1
    assert ed.replacements == []
    assert ed.worker._pending_corrections == []


def test_separator_text_resolves_layout_specific_punctuation():
    """F4: the resolver returns the character each layout types."""
    from qwasda.hooks import CorrectionWorker
    from qwasda.win32 import LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN

    separator = CorrectionWorker._separator_text
    assert separator(0x20) == " "
    assert separator(0x0D) == "\n"
    assert separator(0x09) == "\t"

    assert separator(0xBF, False, LANG_ENGLISH) == "/"
    assert separator(0xBF, True, LANG_ENGLISH) == "?"
    assert separator(0x37, True, LANG_ENGLISH) == "&"

    for layout in (LANG_UKRAINIAN, LANG_RUSSIAN):
        assert separator(0xBF, False, layout) == "."
        assert separator(0xBF, True, layout) == ","
        assert separator(0x37, True, layout) == "?"
        assert separator(0x34, True, layout) == ";"
        assert separator(0x36, True, layout) == ":"
        assert separator(0x30, False, layout) == "0"


def test_pending_batch_keeps_layout_specific_separator(monkeypatch):
    """F4: a race must not drop a correction because the separator differs."""
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    worker = CorrectionWorker(
        MagicMock(),
        MagicMock(),
        MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        MagicMock(return_value=LANG_ENGLISH),
    )
    replacements = iter(
        [
            ("\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN),
            ("\u0446\u0456", LANG_UKRAINIAN),
        ]
    )
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement", lambda *args: next(replacements)
    )
    commit = MagicMock()
    monkeypatch.setattr(worker, "_commit_replace", commit)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        worker._input_seq = 2
        worker._do_auto(
            CorrectionTask(scans("ntgth"), LANG_ENGLISH, 0xBF, True, seq=1, sep_text=",")
        )
        assert worker._pending_corrections == [
            (
                5,
                "\u0442\u0435\u043f\u0435\u0440",
                LANG_UKRAINIAN,
                0xBF,
                True,
                "ntgth",
                ",",
                ",",
            )
        ]

        worker._input_seq = 3
        worker._do_auto(CorrectionTask(scans("ws"), LANG_ENGLISH, 0x20, False, seq=3, sep_text=" "))
        commit.assert_called_once_with(
            9,
            "\u0442\u0435\u043f\u0435\u0440,\u0446\u0456",
            LANG_UKRAINIAN,
            (0x20, False),
            source="ntgth,",
            sep_text=" ",
        )
    finally:
        worker.shutdown()


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_undo_after_autocorrect_space_in_multiline(editor, line_ending):
    """F5: undo must restore a Space-corrected word in LF and CRLF documents.

    M4.2 changed the contract: Enter performs its physical action immediately
    and does not trigger autocorrection, so no correction separator can be a
    line ending.  The reachable multiline scenario is a Space-triggered
    correction on a later line; undo must not depend on the document's line
    ending and must not leave a second newline or replacement behind.
    """
    from qwasda.win32 import VK_RETURN

    ed = editor("first" + line_ending)
    original_inject = ed.inject_key
    ed.inject_key = (
        lambda vk: ed.insert(line_ending) if vk == VK_RETURN else original_inject(vk)
    )
    ed.type("ghbdsn")
    ed.key(0x20)
    ed.drain()
    assert ed.text == "first" + line_ending + "\u043f\u0440\u0438\u0432\u0456\u0442 "
    assert len(ed.replacements) == 1

    ed.double_ctrl()
    ed.drain()
    assert ed.text == "first" + line_ending + "ghbdsn "
    assert len(ed.replacements) == 2  # the correction and its undo

    # Undo settled the word; the following physical Enter must only add its
    # own line ending and must not schedule another correction or replay.
    ed.key(VK_RETURN)
    ed.drain()
    assert ed.text == "first" + line_ending + "ghbdsn " + line_ending
    assert len(ed.replacements) == 2


# =============================================================================
# M2 regression coverage from the MiMo audit
# =============================================================================


def test_pending_batch_preserves_english_word_with_punctuation(editor):
    """M2-T1: pending passthrough must keep an English word and its punctuation."""
    ed = editor()
    ed.type("ghbdsn ")  # creates a pending correction with a Ukrainian target
    ed.type("hello")
    ed.key(0xBE, scan=0x34)  # period; scan 0x34 is also Ukrainian "ю"
    ed.key(0x20)  # flushes the pending batch
    ed.drain()

    # Do not require the first word's correction here: the regression is that
    # "hello." must not be rewritten as "руддщю" by the pending passthrough.
    assert ed.text.endswith("hello. ")
    assert "\u0440\u0443\u0434\u0434\u0449\u044e" not in ed.text


@pytest.mark.parametrize(
    ("vk", "scan", "shifted", "char"),
    [
        (0xBE, 0x34, False, "."),
        (0xBC, 0x33, False, ","),
        (0xBA, 0x27, False, ";"),
        (0xBA, 0x27, True, ":"),
        (0xDB, 0x1A, False, "["),
        (0xDD, 0x1B, False, "]"),
        (0xDE, 0x28, False, "'"),
        (0xDC, 0x2B, False, "\\"),
        (0xC0, 0x29, False, "`"),
    ],
)
def test_pending_batch_preserves_english_word_with_oem_punctuation(
    editor, vk, scan, shifted, char
):
    ed = editor()
    ed.type("ghbdsn ")
    ed.type("hello")
    ed.key(vk, scan=scan, shifted=shifted)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "привіт hello" + char + " "
    assert ed.layout == 0x0409


def test_pending_batch_preserves_several_english_words_with_punctuation(editor):
    ed = editor()
    ed.type("ghbdsn ")
    ed.type("hello")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.type("size")
    ed.key(0xBC, scan=0x33)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "привіт hello. size, "
    assert ed.layout == 0x0409


def test_pending_batch_preserves_english_word_with_internal_oem_apostrophe(editor):
    ed = editor()
    ed.worker.dict_loader.contains_en = lambda word: word in {"hello", "don't"}
    ed.type("ghbdsn ")
    ed.type("don")
    ed.key(0xDE, scan=0x28)
    ed.type("t")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "привіт don't. "
    assert ed.layout == 0x0409


def test_pending_batch_still_converts_known_ukrainian_oem_word(editor):
    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"привіт", "хто"}
    ed.key(0xDB, scan=0x1A)
    ed.type("nj ")
    ed.drain()

    assert ed.text == "хто "
    assert ed.layout == 0x0422


def test_pending_batch_keeps_unknown_ambiguous_oem_word_as_typed(editor):
    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"привіт"}
    ed.key(0xDB, scan=0x1A)
    ed.type("fx ")
    ed.drain()

    assert ed.text == "[fx "
    assert ed.layout == 0x0409


def test_english_word_with_punctuation_without_pending_is_untouched(editor):
    ed = editor()
    ed.type("hello")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "hello. "
    assert ed.replacements == []


# =============================================================================
# M6.2 regression coverage: unknown English words in a pending batch
# =============================================================================


@pytest.mark.parametrize("token", ["Zzz", "Zzz.", "hello.world", "don't."])
def test_pending_batch_preserves_unknown_english_token(editor, token):
    """M6.2: a token without a confident dictionary reading must survive."""
    ed = editor()
    ed.type("ghbdsn ")
    for ch in token:
        if ch == ".":
            ed.key(0xBE, scan=0x34)
        elif ch == "'":
            ed.key(0xDE, scan=0x28)
        else:
            ed.type(ch)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 " + token + " "
    assert ed.layout == 0x0409
    assert ed.worker._pending_corrections == []


def test_pending_batch_converts_known_ukrainian_oem_word_after_pending(editor):
    ed = editor()
    ed.worker.dict_loader.contains_uk = lambda word: word in {"\u043f\u0440\u0438\u0432\u0456\u0442", "\u0445\u0442\u043e"}
    ed.type("ghbdsn ")
    ed.key(0xDB, scan=0x1A)
    ed.type("nj ")
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 \u0445\u0442\u043e "
    assert ed.layout == 0x0422


def test_pending_batch_converts_known_ukrainian_word_with_oem_punctuation(editor):
    ed = editor()
    ukrainian_words = {"\u043f\u0440\u0438\u0432\u0456\u0442", "\u0447\u0430\u0441"}
    ed.worker.dict_loader.contains_uk = lambda word: word in ukrainian_words
    ed.type("ghbdsn xfc")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 \u0447\u0430\u0441. "
    assert ed.layout == 0x0422


@pytest.mark.parametrize(
    ("vk", "char"),
    [(0x0D, "\n"), (0x09, "\t")],
)
def test_enter_or_tab_after_unknown_token_keeps_physical_key(editor, vk, char):
    """M4.2 contract: Enter/Tab act immediately and skip autocorrection."""
    ed = editor()
    ed.type("ghbdsn ")
    ed.type("Zzz")
    ed.key(0xBE, scan=0x34)
    ed.key(vk)
    ed.drain()

    assert ed.text == "ghbdsn Zzz." + char
    assert ed.text.count(char) == 1
    assert _physical_key_count(ed, vk) == 1
    assert ed.worker._pending_corrections == []


def test_normal_flush_keeps_later_unknown_english_token(editor):
    ed = editor()
    ed.type("ghbdsn ")
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 "
    assert ed.layout == 0x0422

    ed.set_layout(0x0409)
    ed.type("Zzz")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 Zzz. "
    assert ed.layout == 0x0409


def test_pending_batch_unknown_token_is_not_replaced_twice(editor):
    ed = editor()
    ed.type("ghbdsn ")
    ed.type("Zzz")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 Zzz. "

    ed.type("next ")
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 Zzz. next "


def test_delayed_separator_skips_autocorrection_without_corruption(editor):
    """M2-T2: a slow editor must keep text and separator, then allow a retry."""
    ed = editor()
    original_inject = ed.inject_key

    def defer_space(vk):
        if vk != 0x20:
            original_inject(vk)

    ed.inject_key = defer_space
    ed.type("ghbdsn")
    ed.key(0x20)  # hook enqueues the check before the editor renders the space
    assert ed.text == "ghbdsn"

    ed.drain()  # the worker sees no visible separator and must skip safely
    assert ed.text == "ghbdsn"

    ed.inject_key = original_inject
    ed.insert(" ")  # the editor finally renders the separator
    assert ed.text == "ghbdsn "

    # The skipped operation remains recoverable by an explicit manual retry.
    ed.double_ctrl()
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 "


def test_worker_health_check_reports_alive_while_worker_is_blocked():
    """M2-T3: current health check proves liveness, not processing progress."""
    from qwasda.health_monitor import HealthStatus, WorkerHealthCheck
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    first_started = threading.Event()
    release = threading.Event()
    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )

    def blocked_auto(task):
        first_started.set()
        release.wait(2.0)

    worker._do_auto = blocked_auto
    try:
        worker.enqueue(CorrectionTask([], 0x0409, 0, False, seq=1))
        assert first_started.wait(1.0)

        worker.enqueue(CorrectionTask([], 0x0409, 0, False, seq=2))
        assert worker._thread.is_alive()
        # The first task is blocked, therefore the second one is still queued.
        assert worker._queue.qsize() == 1

        health = WorkerHealthCheck(worker).check()
        assert health.status is HealthStatus.HEALTHY
        assert health.message == "Worker thread alive"
        assert health.metadata == {}
    finally:
        release.set()
        worker.shutdown()

    assert not worker._thread.is_alive()


# =============================================================================
# M4/M4.2 - Enter and Tab semantics
#
# The hook never defers Enter or Tab: their action is target-specific (newline,
# send, confirm, focus move) and a later character insertion is not equivalent.
# The controlled editor records whether the application received a real key
# action or only a character from a replacement, so a test cannot pass by
# inserting "\n"/"\t" instead of delivering the key.  Autocorrection at these
# boundaries is optional; the tests below do not require a correction winner.
# =============================================================================


def _physical_key_count(ed, vk: int) -> int:
    return ed.physical_keys.count(vk)


def _injected_key_count(ed, vk: int) -> int:
    return ed.injected_keys.count(vk)


def test_caret_guard_suppresses_the_boundary_after_navigation():
    """Navigation and focus changes suppress only the next word boundary."""
    from qwasda.hooks import CaretGuard

    guard = CaretGuard()
    guard.on_nav()
    assert guard.on_word_break() is True
    assert guard.on_word_break() is False

    guard.on_focus_change()
    assert guard.on_word_break() is True
    assert guard.on_word_break() is False


def test_enter_without_race_reaches_application_exactly_once(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(VK_RETURN)

    # The action must happen now, not as a correction scheduled afterwards.
    assert ed.tasks == []
    assert ed.text == "ghbdsn\n"
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1

    ed.drain()
    assert ed.text == "ghbdsn\n"
    assert ed.replacements == []
    assert ed.worker._pending_corrections == []


def test_repeated_enter_reaches_application_once_per_press(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    ed.key(VK_RETURN)
    ed.drain()

    assert ed.text == "ghbdsn\n\n"
    assert _physical_key_count(ed, VK_RETURN) == 2
    assert _injected_key_count(ed, VK_RETURN) == 2
    assert ed.worker._pending_corrections == []


def test_enter_during_race_keeps_order_and_is_not_replayed(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    assert ed.text == "ghbdsn\n"
    assert ed.tasks == []

    ed.type("xfc")
    ed.key(0x20)
    ed.drain()

    assert ed.text.count("\n") == 1
    before, after = ed.text.split("\n")
    # Autocorrection of the commit word is skipped, so its typed text remains.
    assert before == "ghbdsn"
    assert after.rstrip() in {"xfc", "\u0447\u0430\u0441"}
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1
    assert all("\n" not in text for text, _separator in ed.replacements)
    assert ed.worker._pending_corrections == []


def test_tab_during_race_moves_focus_without_inserting_a_tab(editor):
    from qwasda.win32 import VK_TAB

    ed = editor()
    focus_moves = []

    def focus_effect(vk):
        if vk != VK_TAB:
            return False
        focus_moves.append(vk)
        return True

    ed.key_effect = focus_effect
    ed.type("ghbdsn")
    ed.key(VK_TAB)
    assert focus_moves == [VK_TAB]
    assert ed.tasks == []
    assert ed.text == "ghbdsn"
    assert "\t" not in ed.text

    ed.type("xfc")
    ed.key(0x20)
    ed.drain()

    assert focus_moves == [VK_TAB]
    assert _physical_key_count(ed, VK_TAB) == 1
    assert _injected_key_count(ed, VK_TAB) == 1
    assert all(separator != VK_TAB for _text, separator in ed.replacements)
    assert ed.worker._pending_corrections == []


def test_enter_submits_a_message_once_and_never_inserts_a_newline(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    submitted = []

    def chat_effect(vk):
        if vk != VK_RETURN:
            return False
        submitted.append(ed.text)
        ed.text = ""
        ed.caret = 0
        return True

    ed.key_effect = chat_effect
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    ed.drain()

    assert submitted == ["ghbdsn"]
    assert ed.text == ""
    assert ed.replacements == []
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1


def test_chat_enter_submits_once_even_with_queued_correction(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    submitted = []

    def chat_effect(vk):
        if vk != VK_RETURN:
            return False
        submitted.append(ed.text)
        ed.text = ""
        ed.caret = 0
        return True

    ed.key_effect = chat_effect
    ed.type("ghbdsn")
    ed.key(0x20)  # queued correction for the first word
    ed.type("xfc")
    ed.key(VK_RETURN)
    ed.drain()

    assert submitted == ["ghbdsn xfc"]
    assert ed.text == ""
    assert ed.replacements == []
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1


def test_enter_confirms_an_action_once(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    confirmed = []

    def confirm_effect(vk):
        if vk != VK_RETURN:
            return False
        confirmed.append(ed.text)
        ed.text = ""
        ed.caret = 0
        return True

    ed.key_effect = confirm_effect
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    ed.drain()

    assert confirmed == ["ghbdsn"]
    assert ed.text == ""
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1


def test_enter_discards_queued_correction_instead_of_correcting_after_action(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(0x20)  # queues a correction for the first word
    ed.type("xfc")
    ed.key(VK_RETURN)  # physical action; queued work must not run afterwards

    assert ed.text == "ghbdsn xfc\n"
    ed.drain()

    assert ed.text == "ghbdsn xfc\n"
    assert ed.replacements == []
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1
    assert ed.worker._pending_corrections == []


def test_enter_in_multiline_editor_is_a_real_key(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor(text="first\n")
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    ed.drain()

    assert ed.text == "first\nghbdsn\n"
    assert ed.text.count("\n") == 2
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1
    assert ed.replacements == []


def test_focus_change_with_pending_batch_does_not_replay_into_new_target(
    editor, monkeypatch
):
    from qwasda.win32 import InputContext

    ed = editor()
    ed.type("ghbdsn")
    ed.key(0x20)
    ed.type("xfc")
    ed.key(0x20)

    def other_focus(read_text=False, **_kwargs):
        return InputContext(
            99,
            2,
            "other" if read_text else None,
            5 if read_text else None,
            5 if read_text else None,
        )

    monkeypatch.setattr(ed.hooks, "get_input_context", other_focus)
    ed.drain()

    assert ed.text == "ghbdsn xfc "
    assert ed.replacements == []
    assert ed.worker._pending_corrections == []


def test_pending_batch_cancelled_by_navigation_does_not_replay_enter(editor):
    from qwasda.win32 import VK_RETURN

    ed = editor()
    ed.type("ghbdsn")
    ed.key(VK_RETURN)
    ed.type("xfc")
    ed.key(0x20)

    ed.mouse._reset_input_context()
    ed.drain()

    assert ed.text.count("\n") == 1
    assert _physical_key_count(ed, VK_RETURN) == 1
    assert _injected_key_count(ed, VK_RETURN) == 1
    assert ed.worker._pending_corrections == []


def test_space_boundary_still_allows_async_autocorrection(editor):
    ed = editor()
    ed.type("ghbdsn")
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 "
    assert ed.worker._pending_corrections == []


@pytest.fixture(scope="module")
def real_dictionary(tmp_path_factory):
    """Load the shipped dictionaries once, outside the user's app cache."""
    from qwasda import dicts as dicts_module
    from qwasda.dicts import DictionaryLoader

    root = tmp_path_factory.mktemp("qwasda-real-dict")
    previous_local_app_data = os.environ.get("LOCALAPPDATA")
    saved_globals = (
        dicts_module.DICT_EN,
        dicts_module.DICT_UK,
        dicts_module.dicts_loaded,
    )
    loader = DictionaryLoader(str(root))
    os.environ["LOCALAPPDATA"] = str(root)
    try:
        loader.load()
    finally:
        dicts_module.DICT_EN, dicts_module.DICT_UK, dicts_module.dicts_loaded = saved_globals
        if previous_local_app_data is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = previous_local_app_data
    assert loader.dicts_loaded
    try:
        yield loader
    finally:
        loader.close()


def test_real_dictionary_has_no_apostrophe_contraction(real_dictionary):
    assert real_dictionary.contains_en("hello")
    assert real_dictionary.contains_en("world")
    assert real_dictionary.contains_en("don't") is False
    assert real_dictionary.contains_en("zzz") is False


def test_pending_batch_preserves_real_dictionary_unknown_apostrophe(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn ")
    ed.type("don")
    ed.key(0xDE, scan=0x28)
    ed.type("t")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 don't. "
    assert ed.layout == 0x0409


@pytest.mark.parametrize(
    ("vk", "scan", "letter"),
    [
        (ord("Z"), 0x2C, "\u044f"),
        (ord("F"), 0x21, "\u0430"),
        (ord("J"), 0x24, "\u043e"),
        (ord("E"), 0x12, "\u0443"),
        (ord("S"), 0x1F, "\u0456"),
        (ord("Q"), 0x10, "\u0439"),
        (ord("P"), 0x19, "\u0437"),
        (0xDE, 0x28, "\u0454"),
        (0xBC, 0x33, "\u0431"),
        (0xBA, 0x27, "\u0436"),
        (ord("D"), 0x20, "\u0432"),
    ],
)
def test_pending_batch_preserves_real_dictionary_ukrainian_single_letters(
    editor, real_dictionary, vk, scan, letter
):
    """F2: single-letter entries are absent from the shipped uk dictionary."""
    from qwasda.win32 import LANG_UKRAINIAN

    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.layout = LANG_UKRAINIAN
    ed.type("hello ")
    ed.key(vk, scan=scan)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "hello " + letter + " "
    assert ed.layout == LANG_UKRAINIAN


def test_real_dictionary_single_latin_letter_still_converts_to_ukrainian(editor, real_dictionary):
    """The deliberate EN->UK single-letter correction contract stays intact."""
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("z ")
    ed.drain()

    assert ed.text == "\u044f "
    assert ed.layout == 0x0422


def test_real_dictionary_corrects_xfc_period(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("xfc")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u0447\u0430\u0441. "
    assert ed.layout == 0x0422


def test_real_dictionary_pending_batch_corrects_xfc_period(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn ")
    ed.type("xfc")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 \u0447\u0430\u0441. "
    assert ed.layout == 0x0422


def test_real_dictionary_pending_batch_corrects_ghbdsn_period(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn ")
    ed.type("ghbdsn")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 \u043f\u0440\u0438\u0432\u0456\u0442. "
    assert ed.layout == 0x0422


@pytest.mark.parametrize("token", ["Zzz.", "hello.world"])
def test_real_dictionary_pending_batch_preserves_unknown_token(editor, real_dictionary, token):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn ")
    for ch in token:
        if ch == ".":
            ed.key(0xBE, scan=0x34)
        else:
            ed.type(ch)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442 " + token + " "
    assert ed.layout == 0x0409


def test_real_dictionary_converts_leading_oem_letter(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.key(0xDB, scan=0x1A)
    ed.type("nj ")
    ed.drain()

    assert ed.text == "\u0445\u0442\u043e "
    assert ed.layout == 0x0422


def test_real_dictionary_converts_internal_oem_letter(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("d")
    ed.key(0xBA, scan=0x27)
    ed.type("t ")
    ed.drain()

    assert ed.text == "\u0432\u0436\u0435 "
    assert ed.layout == 0x0422


def test_real_dictionary_converts_internal_apostrophe(editor, real_dictionary):
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("g")
    ed.key(0xC0, scan=0x29)
    ed.type("znm ")
    ed.drain()

    assert ed.text == "\u043f'\u044f\u0442\u044c "
    assert ed.layout == 0x0422


def test_pending_passthrough_prefers_punctuation_over_unknown_full_word(real_dictionary):
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker
    from qwasda.win32 import LANG_ENGLISH, LANG_UKRAINIAN

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [
            (0x34, False) if ch == "." else (0x33, False) if ch == "," else (scan_by_char[ch], False)
            for ch in text
        ]

    worker = CorrectionWorker(
        real_dictionary,
        MagicMock(block_en=set(), block_uk=set(), block_ru=set(), force_en=set(), force_uk=set()),
        MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        MagicMock(return_value=LANG_ENGLISH),
    )
    try:
        xfc = CorrectionTask(scans("xfc."), LANG_ENGLISH, 0x20, False, seq=1)
        assert worker._pending_passthrough(xfc, LANG_UKRAINIAN) == (
            "\u0447\u0430\u0441.",
            LANG_UKRAINIAN,
        )
        liubliu = CorrectionTask(scans("k.,k."), LANG_ENGLISH, 0x20, False, seq=1)
        assert worker._pending_passthrough(liubliu, LANG_UKRAINIAN) == (
            "\u043b\u044e\u0431\u043b\u044e",
            LANG_UKRAINIAN,
        )
    finally:
        worker.shutdown()


# =============================================================================
# M9 regression coverage for the live Windows E2E defects
# =============================================================================


def test_en_word_with_slash_key_corrects_to_target_punctuation(editor, real_dictionary):
    """E2E defect 2: ``ghbdsn`` + the ``/`` key + Space must give ``привіт. ``.

    The ``/`` key (scan 0x35) is a Ukrainian punctuation position.  The word
    was typed in the English layout, so the visible separator is ``/``, but
    after the EN→UK correction the intended reading is the target layout's
    ``.``  (SCN-04 keeps the symmetric UK→EN reading unchanged.)
    """
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn")
    ed.key(0xBF, scan=0x35)
    ed.insert("/")
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442. "


def test_en_word_with_period_key_keeps_english_period(editor, real_dictionary):
    """SCN-08 through the separator path: ``ghbdsn`` + ``.`` + Space.

    The period key (vk 0xBE) resolves to ``.`` in both layouts, so the
    separator stays the typed ``.``  The letter reading ``ю`` never enters
    the picture because ``0xBE`` is absent from ``_CYRILLIC_OEM``, so the
    target re-read finds no replacement and keeps the source reading.
    """
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn")
    ed.key(0xBE, scan=0x34)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442. "


def test_en_word_with_semicolon_key_keeps_semicolon(editor, real_dictionary):
    """SCN-07: ``ghbdsn`` + the ``;`` key + Space must give ``привіт; ``.

    The ``;`` key sits on the Ukrainian letter ``ж``, so the correction is
    deferred to the next boundary and the typed ``;`` must survive.
    """
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn")
    ed.key(0xBA, scan=0x27)
    ed.key(0x20)
    ed.drain()

    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442; "


def test_undo_restores_slash_separator_after_period_correction(editor, real_dictionary):
    """Undo after the target-punctuation re-read restores the raw typed text.

    The committed payload ends with ``.`` (the UK reading), so undo must
    strip exactly that suffix and retype the originally visible ``ghbdsn/``.
    """
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghbdsn")
    ed.key(0xBF, scan=0x35)
    ed.insert("/")
    ed.drain()
    assert ed.text == "\u043f\u0440\u0438\u0432\u0456\u0442."

    ed.double_ctrl()
    ed.drain()
    assert ed.text == "ghbdsn/"

    ed.key(0x20)
    ed.drain()
    assert ed.text == "ghbdsn/ "


def test_commit_declines_when_range_starts_inside_existing_word(editor, real_dictionary):
    """E2E defect 1: an untracked left prefix must not be deleted.

    A hook liveness rearm clears the hook buffers mid-flow while the editor
    keeps the already-typed ``ghb``.  The re-typed word's commit range then
    starts inside the existing word.  Caret and suffix validation alone used
    to pass and the prefix was deleted together with the word
    (``ghbпривіт ``); the left boundary check must decline instead.
    """
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask
    from qwasda.win32 import LANG_ENGLISH

    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("ghb")
    # A hook blind window / rearm: the app keeps ``ghb`` while the hook
    # forgets the partial word and starts a fresh buffer.
    ed.hook.clear_typed_scans()
    ed.caret = len(ed.text)
    ed.type("ghbdsn")
    ed.key(0x20)
    assert ed.text == "ghbghbdsn "

    # The task the hook would have enqueued once the boundary guard let it
    # through (the same caret-known, boundary-free commit state as the live
    # E2E defect).
    scan_of = {ch: vk for vk, ch in SCAN_ENG.items()}
    scans = [(scan_of[ch], False) for ch in "ghbdsn"]
    task = CorrectionTask(
        scans=scans,
        layout=LANG_ENGLISH,
        sep_vk=0x20,
        sep_shifted=False,
        seq=ed.worker.get_seq(),
        history="ghbdsn ",
        context=ed.context(True),
        caret=len(ed.text),
        sep_text=" ",
    )
    with pytest.raises(ed.hooks._StaleReplacement):
        ed.worker._do_auto(task)
    assert ed.text == "ghbghbdsn "
    assert ed.replacements == []


def test_commit_still_corrects_after_clean_separator(editor, real_dictionary):
    """The left boundary check must not block corrections after a separator."""
    ed = editor()
    ed.worker.dict_loader = real_dictionary
    ed.type("size ")
    ed.type("ghbdsn")
    ed.key(0x20)
    ed.drain()

    assert ed.text == "size \u043f\u0440\u0438\u0432\u0456\u0442 "
