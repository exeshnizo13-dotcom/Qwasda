"""Context acquisition regressions for modern Windows text controls."""

from __future__ import annotations

import ctypes
import threading
from unittest.mock import MagicMock

import pytest

from qwasda import win32
from qwasda.uia_context import AccessibleText, ContextReader, _focused_text


class _Range:
    def __init__(self, text, start=0, end=None):
        self.text, self.start = text, start
        self.end = len(text) if end is None else end

    def GetText(self, limit):
        return self.text[self.start:self.end][:limit]

    def Clone(self):
        return _Range(self.text, self.start, self.end)

    def MoveEndpointByRange(self, endpoint, other, other_endpoint):
        position = other.start if other_endpoint == 0 else other.end
        if endpoint == 0:
            self.start = position
        else:
            self.end = position

    def Compare(self, other):
        return (self.start, self.end) == (other.start, other.end)


def _provider(text="size L", selection=(6, 6)):
    pattern = MagicMock(DocumentRange=_Range(text))
    selected = MagicMock(Length=1)
    selected.GetElement.return_value = _Range(text, *selection)
    pattern.GetSelection.return_value = selected
    element = MagicMock(CurrentProcessId=7, CurrentIsPassword=False, CurrentHasKeyboardFocus=True)
    element.GetRuntimeId.return_value = (42, 3)
    element.GetCurrentPattern.return_value.QueryInterface.return_value = pattern
    automation = MagicMock()
    automation.GetFocusedElement.return_value = element
    return automation, element, pattern


@pytest.mark.parametrize("selection", [(0, 0), (6, 6), (2, 4)])
def test_text_pattern_reports_real_caret_and_selection(selection):
    automation, _, _ = _provider(selection=selection)
    assert _focused_text(automation, object(), 7) == AccessibleText("size L", *selection, (42, 3))


def test_text_pattern_uses_character_offsets_with_non_bmp_text():
    automation, _, _ = _provider("😀 size L", (8, 8))
    assert _focused_text(automation, object(), 7) == AccessibleText("😀 size L", 8, 8, (42, 3))


def test_password_control_does_not_read_text():
    automation, element, _ = _provider()
    element.CurrentIsPassword = True
    assert _focused_text(automation, object(), 7) is None
    element.GetCurrentPattern.assert_not_called()


def test_context_for_another_process_is_rejected():
    automation, element, _ = _provider()
    assert _focused_text(automation, object(), 8) is None
    element.GetCurrentPattern.assert_not_called()


def test_multiple_selection_is_not_a_caret():
    automation, _, pattern = _provider()
    pattern.GetSelection.return_value.Length = 2
    assert _focused_text(automation, object(), 7) is None


def test_changed_selection_during_snapshot_is_rejected():
    automation, _, pattern = _provider()
    selections = [MagicMock(Length=1), MagicMock(Length=1)]
    selections[0].GetElement.return_value = _Range("size L", 6, 6)
    selections[1].GetElement.return_value = _Range("size L", 1, 1)
    pattern.GetSelection.side_effect = selections
    assert _focused_text(automation, object(), 7) is None


def test_changed_focused_element_during_snapshot_is_rejected():
    automation, _, _ = _provider()
    changed = MagicMock(CurrentHasKeyboardFocus=True)
    changed.GetRuntimeId.return_value = (42, 4)
    automation.GetFocusedElement.side_effect = [automation.GetFocusedElement.return_value, changed]
    assert _focused_text(automation, object(), 7) is None


def test_modern_field_receives_accessibility_context(monkeypatch):
    monkeypatch.setattr(win32.user32, "GetForegroundWindow", lambda: 1)
    def window_thread(hwnd, pid):
        if pid is not None:
            ctypes.cast(pid, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = 7
        return 9
    monkeypatch.setattr(win32.user32, "GetWindowThreadProcessId", window_thread)
    def gui_info(tid, ptr):
        ctypes.cast(ptr, ctypes.POINTER(win32.GUITHREADINFO)).contents.hwndFocus = 2
        return True
    monkeypatch.setattr(win32.user32, "GetGUIThreadInfo", gui_info)
    monkeypatch.setattr(win32, "fg_class", lambda hwnd: "Chrome_RenderWidgetHostHWND")
    monkeypatch.setattr(win32, "read_accessible_text", lambda pid: AccessibleText("size L", 6, 6, (42, 3)))
    assert win32.get_input_context(True) == win32.InputContext(1, 2, "size L", 6, 6, (42, 3))


def test_slow_provider_cannot_block_the_caller():
    started, release = threading.Event(), threading.Event()
    def read(pid):
        started.set()
        release.wait(1)
        return AccessibleText("hello", 5, 5, (42, 3))
    reader = ContextReader(lambda: read)
    try:
        assert reader.read(7, timeout=0.01) is None
        assert started.wait(0.5)
    finally:
        release.set()
        reader._requests.put(None)
        reader._thread.join(0.5)
    assert not reader._thread.is_alive()


def test_provider_failure_does_not_disable_future_reads():
    expected = AccessibleText("hello", 5, 5, (42, 3))
    read = MagicMock(side_effect=[OSError("temporarily unavailable"), expected])
    reader = ContextReader(lambda: read)
    try:
        assert reader.read(7, timeout=0.5) is None
        assert reader.read(7, timeout=0.5) == expected
    finally:
        reader._requests.put(None)
        reader._thread.join(0.5)
