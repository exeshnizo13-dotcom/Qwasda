"""Read focused text through Windows UI Automation on a separate COM thread."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import comtypes
import comtypes.client


@dataclass(frozen=True)
class AccessibleText:
    text: str
    start: int
    end: int
    element_id: tuple[int, ...]


def _focused_text(automation: object, interface: object, process_id: int) -> AccessibleText | None:
    element = automation.GetFocusedElement()
    if (not element or element.CurrentProcessId != process_id
            or element.CurrentIsPassword or not element.CurrentHasKeyboardFocus):
        return None
    element_id = tuple(element.GetRuntimeId())
    pattern = element.GetCurrentPattern(10014).QueryInterface(interface)  # UIA_TextPatternId
    selection = pattern.GetSelection()
    if selection.Length != 1:
        return None
    selected = selection.GetElement(0)
    document = pattern.DocumentRange
    text = document.GetText(65537)
    if len(text) > 65536:
        return None
    before_start = document.Clone()
    before_start.MoveEndpointByRange(1, selected, 0)
    before_end = document.Clone()
    before_end.MoveEndpointByRange(1, selected, 1)
    start_text, end_text = before_start.GetText(65537), before_end.GetText(65537)
    if not text.startswith(start_text) or not text.startswith(end_text):
        return None
    # Confirm that the provider did not move selection/focus between reads.
    current = automation.GetFocusedElement()
    if tuple(current.GetRuntimeId()) != element_id or not current.CurrentHasKeyboardFocus:
        return None
    latest = pattern.GetSelection()
    if latest.Length != 1 or not selected.Compare(latest.GetElement(0)):
        return None
    if text != document.GetText(65537):
        return None
    return AccessibleText(text, len(start_text), len(end_text), element_id)


def _automation_reader() -> Callable[[int], AccessibleText | None]:
    # The generated interface is bundled by PyInstaller. Source installations
    # generate it once from the system type library when necessary.
    try:
        from comtypes.gen import UIAutomationClient as uia
    except ImportError:
        uia = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(uia.CUIAutomation8, interface=uia.IUIAutomation2)
    automation.ConnectionTimeout = 50
    automation.TransactionTimeout = 50
    return lambda pid: _focused_text(automation, uia.IUIAutomationTextPattern, pid)


@dataclass
class _ReadRequest:
    process_id: int
    done: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False
    result: AccessibleText | None = None


class ContextReader:
    """Bound caller latency; a slow provider cannot block the keyboard hook."""

    def __init__(self, factory: Callable[[], Callable[[int], AccessibleText | None]] = _automation_reader):
        self._requests: queue.Queue[_ReadRequest | None] = queue.Queue(maxsize=1)
        self._factory = factory
        self._ready = threading.Event()
        self._available = False
        self._thread = threading.Thread(target=self._run, name="Qwasda-UIA", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            try:
                read = self._factory()
                self._available = True
            except (OSError, ImportError, comtypes.COMError):
                def read(_pid: int) -> AccessibleText | None:
                    return None
            finally:
                self._ready.set()
            while (request := self._requests.get()) is not None:
                try:
                    if not request.cancelled:
                        request.result = read(request.process_id)
                except (OSError, comtypes.COMError, AttributeError, ValueError):
                    request.result = None
                finally:
                    request.done.set()
        finally:
            read = None  # Release the apartment-owned COM client before uninitializing.
            comtypes.CoUninitialize()

    def read(self, process_id: int, timeout: float = 0.075) -> AccessibleText | None:
        request = _ReadRequest(process_id)
        try:
            self._requests.put_nowait(request)
        except queue.Full:
            return None
        if not request.done.wait(timeout):
            request.cancelled = True
            return None
        return request.result

    def available(self, timeout: float = 2.0) -> bool:
        return self._ready.wait(timeout) and self._available

    def close(self) -> None:
        try:
            self._requests.put_nowait(None)
        except queue.Full:
            try:
                request = self._requests.get_nowait()
            except queue.Empty:
                request = None
            if request is not None:
                request.cancelled = True
                request.done.set()
            self._requests.put_nowait(None)
        self._thread.join(timeout=0.2)


def verify_accessibility() -> bool:
    """Packaging probe: instantiate the bundled UIA interface on its own thread."""
    reader = ContextReader()
    try:
        return reader.available()
    finally:
        reader.close()


_reader: ContextReader | None = None
_reader_lock = threading.Lock()


def read_accessible_text(process_id: int) -> AccessibleText | None:
    global _reader
    with _reader_lock:
        if _reader is None:
            _reader = ContextReader()
        reader = _reader
    return reader.read(process_id)
