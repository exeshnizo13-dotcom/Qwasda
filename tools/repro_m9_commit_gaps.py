"""In-process E2E reproduction for the two M9 Windows commit-gap defects.

The harness runs entirely in-process and must never install a global
keyboard hook or inject global input:

- a real top-level EDIT-class window provides real native text/caret
  context (``win32.get_input_context`` is used unpatched);
- ``KeyboardHook._hook_proc`` is driven directly with fabricated
  ``KBDLLHOOKSTRUCT`` events (``KeyboardHook.__init__`` does not install
  a hook and ``install()`` is never called);
- keys the hook passes through act on the window as WM_CHAR, mirroring
  how the operating system would deliver them to the focused control;
- ``send_replacement`` is redirected to in-process ``EM_SETSEL`` /
  ``EM_REPLACESEL`` messages instead of SendInput.

Run with ``python tools/repro_m9_commit_gaps.py`` from the repository
root.  Exit code 0 means both scenarios reproduce the fixed behavior:

- scenario A (defect 2): ``ghbdsn`` + the ``/`` key (scan 0x35) + Space
  must give ``привіт. `` through the full hook -> worker -> commit path;
- scenario B (defect 1): an untracked left prefix (``ghb`` left by a
  hook blind window) must be preserved; the commit must decline with
  the left-boundary ``_StaleReplacement``.

App-side character readings are taken from the project's own layout
tables (``conversion`` scan maps and ``_separator_text``), the same
layout model the hook itself uses; the operating system's ``ToUnicode``
is not consulted.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from qwasda import hooks as hooks_module  # noqa: E402  (path bootstrap ordering)
from qwasda.config import ConfigManager  # noqa: E402  (path bootstrap ordering)
from qwasda.conversion import (  # noqa: E402  (path bootstrap ordering)
    LETTER_SCANS,
    scans_to_eng,
    scans_to_rus,
    scans_to_ukr,
)
from qwasda.dicts import DictionaryLoader  # noqa: E402  (path bootstrap ordering)
from qwasda.hooks import (  # noqa: E402  (path bootstrap ordering)
    CaretGuard,
    CorrectionTask,
    CorrectionWorker,
    DoubleTapDetector,
    KeyboardHook,
    PhraseBuffer,
    _StaleReplacement,
)
from qwasda.learning import LearningManager  # noqa: E402  (path ordering)
from qwasda.win32 import (  # noqa: E402  (path bootstrap ordering)
    KBDLLHOOKSTRUCT,
    LANG_ENGLISH,
    LANG_RUSSIAN,
    LANG_UKRAINIAN,
    VK_SHIFT,
    WM_KEYDOWN,
    WM_KEYUP,
    kernel32,
    user32,
)

EN_TO_SCAN = {
    ch: vk
    for vk, ch in {
        0x10: "q",
        0x11: "w",
        0x12: "e",
        0x13: "r",
        0x14: "t",
        0x15: "y",
        0x16: "u",
        0x17: "i",
        0x18: "o",
        0x19: "p",
        0x1E: "a",
        0x1F: "s",
        0x20: "d",
        0x21: "f",
        0x22: "g",
        0x23: "h",
        0x24: "j",
        0x25: "k",
        0x26: "l",
        0x2C: "z",
        0x2D: "x",
        0x2E: "c",
        0x2F: "v",
        0x30: "b",
        0x31: "n",
        0x32: "m",
    }.items()
}

WM_CHAR = 0x0102
EM_GETSEL = 0x00B0
EM_SETSEL = 0x00B1
EM_REPLACESEL = 0x00C2

# The shared user32 object has no SendMessageW prototype; 64-bit LPARAM
# values (buffer addresses) need an explicit ssize_t-sized signature.
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_ssize_t, ctypes.c_ssize_t]
user32.SendMessageW.restype = ctypes.c_ssize_t
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_VSCROLL = 0x00200000
ES_MULTILINE = 0x00000004
ES_AUTOVSCROLL = 0x00000040

_global_calls: list[str] = []


def _forbid_global_input(*_args: object, **_kwargs: object) -> int:
    _global_calls.append("global-input call during harness run (hook install or SendInput)")
    raise RuntimeError("harness must not install hooks or inject global input")


class Harness:
    """In-process window + production hook/worker wiring."""

    def __init__(self) -> None:
        self.layout = LANG_ENGLISH
        self.shift_down = False
        self.replacements: list[tuple[int, str]] = []
        self.hwnd = self._create_window()
        self._ensure_foreground()

        # Global-input guards.  No hook is ever installed and no SendInput
        # is issued: replacements go through EM_SETSEL/EM_REPLACESEL.
        user32.SetWindowsHookExW = _forbid_global_input
        user32.SetWindowsHookExA = _forbid_global_input
        user32.SendInput = _forbid_global_input

        profile_roaming = Path(os.environ["APPDATA"]).resolve()
        manager = ConfigManager(app_dir=str(profile_roaming / "Qwasda"))
        manager.load()
        self.learning = LearningManager(manager.config)
        self.loader = DictionaryLoader(str(REPO_ROOT / "data"))
        self.loader.load()
        if not self.loader.dicts_loaded:
            raise RuntimeError("shipped dictionaries failed to load")
        self.worker = CorrectionWorker(
            dict_loader=self.loader,
            learning=self.learning,
            config=manager.config,
            get_layout_func=lambda _force: self.layout,
        )
        self.hook = KeyboardHook(
            self.worker,
            PhraseBuffer(),
            CaretGuard(),
            DoubleTapDetector(),
            self.worker.config,
            self._enabled_event(),
            lambda force: self.layout,
        )

        # Production substitutes that keep everything in-process.
        hooks_module.set_foreground_layout = self._set_layout
        hooks_module.send_replacement = self._apply_replacement
        hooks_module._call_next_hook = lambda *args: 0
        user32.GetKeyState = lambda vk: 0x8000 if (self.shift_down and vk == VK_SHIFT) else 0
        self.worker._dispatch_commit = lambda commit: commit()
        self.hook._last_hwnd = self.hwnd

    # -- window ---------------------------------------------------------------

    def _create_window(self) -> int:
        hinst = int(kernel32.GetModuleHandleW(None))
        # A top-level EDIT-class window: fg_class() == "edit", so
        # get_input_context takes the native WM_GETTEXT/EM_GETSEL path.
        style = WS_OVERLAPPEDWINDOW | WS_VISIBLE | ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL
        hwnd = int(
            user32.CreateWindowExW(
                0,
                "EDIT",
                "",
                style,
                60,
                60,
                640,
                320,
                0,
                0,
                hinst,
                None,
            )
        )
        if not hwnd:
            raise OSError("failed to create the harness EDIT window")
        user32.SetFocus(hwnd)
        return hwnd

    def _ensure_foreground(self) -> None:
        if int(user32.GetForegroundWindow()) == self.hwnd:
            self.foreground_patched = False
            return
        user32.SetForegroundWindow(self.hwnd)
        if int(user32.GetForegroundWindow()) == self.hwnd:
            self.foreground_patched = False
            return
        # Deterministic fallback: both the hook and the context reader use
        # the same shared user32 object, so identity stays consistent.
        user32.GetForegroundWindow = lambda: self.hwnd
        self.foreground_patched = True

    @staticmethod
    def _enabled_event() -> threading.Event:
        event = threading.Event()
        event.set()
        return event

    # -- production substitutes -----------------------------------------------

    def _set_layout(self, target: int) -> None:
        if target not in (LANG_ENGLISH, LANG_RUSSIAN, LANG_UKRAINIAN):
            raise RuntimeError(f"unexpected layout target {target!r}")
        self.layout = target

    def _apply_replacement(
        self, strip_len: int, text: str, _separator: tuple[int, bool] = (0, False)
    ) -> None:
        if _separator[0]:
            raise RuntimeError("harness cannot act on injected separator keys")
        start = wintypes.INT()
        end = wintypes.INT()
        user32.SendMessageW(self.hwnd, EM_GETSEL, ctypes.addressof(start), ctypes.addressof(end))
        caret = int(end.value)
        begin = max(0, caret - strip_len)
        user32.SendMessageW(self.hwnd, EM_SETSEL, begin, caret)
        payload = ctypes.create_unicode_buffer(text)
        user32.SendMessageW(self.hwnd, EM_REPLACESEL, 0, ctypes.addressof(payload))
        self.replacements.append((strip_len, text))

    # -- text helpers -----------------------------------------------------------

    def text(self) -> str:
        length = int(user32.SendMessageW(self.hwnd, 0x000E, 0, 0))  # WM_GETTEXTLENGTH
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.SendMessageW(self.hwnd, 0x000D, length + 1, ctypes.addressof(buf))
        return buf.value

    # -- message pump / queue idle ----------------------------------------------

    def _pump(self, seconds: float) -> None:
        msg = wintypes.MSG()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):  # PM_REMOVE
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.001)

    def wait_idle(self) -> None:
        """Pump until every enqueued correction task has been processed."""
        while self.worker._queue.unfinished_tasks != 0:
            self._pump(0.005)
        self._pump(0.02)

    # -- key driver --------------------------------------------------------------

    def _appside_char(self, vk: int, scan: int, shifted: bool) -> str:
        if scan in LETTER_SCANS:
            reader = {
                LANG_UKRAINIAN: scans_to_ukr,
                LANG_RUSSIAN: scans_to_rus,
            }.get(self.layout, scans_to_eng)
            return reader([(scan, shifted)])
        return self.worker._separator_text(vk, shifted, self.layout)

    def key(self, vk: int, scan: int = 0, shifted: bool = False) -> int:
        """Drive one key through the hook; the app acts on passed-through keys."""
        self.shift_down = shifted
        down = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=scan, flags=0, time=0)
        handled = self.hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(down))
        if handled != 1:
            reading = self._appside_char(vk, scan, shifted)
            if reading:
                user32.SendMessageW(self.hwnd, WM_CHAR, ord(reading), 0)
            elif vk == 0x08:
                self.backspace()
        up = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=scan, flags=0x80, time=0)
        self.hook._hook_proc(0, WM_KEYUP, ctypes.addressof(up))
        self.wait_idle()
        return handled

    def type_word(self, word: str) -> None:
        for ch in word:
            self.key(ord(ch.upper()), EN_TO_SCAN[ch], ch.isupper())

    def backspace(self) -> None:
        start = wintypes.INT()
        end = wintypes.INT()
        user32.SendMessageW(self.hwnd, EM_GETSEL, ctypes.addressof(start), ctypes.addressof(end))
        caret = int(end.value)
        user32.SendMessageW(self.hwnd, EM_SETSEL, max(0, caret - 1), caret)
        user32.SendMessageW(self.hwnd, EM_REPLACESEL, 0, ctypes.create_unicode_buffer(""))
        self.shift_down = False

    # -- teardown -----------------------------------------------------------------

    def reset(self) -> None:
        """Start a scenario from an empty editor with fresh hook state."""
        user32.SendMessageW(
            self.hwnd, 0x000C, 0, ctypes.addressof(ctypes.create_unicode_buffer(""))
        )  # WM_SETTEXT
        self.hook.clear_typed_scans()
        self.hook.phrase_buffer.clear()
        self.hook._phrase_layout = None
        self.worker.clear_pending()
        self.worker.clear_autocorrect_undo()
        self.wait_idle()

    def close(self) -> None:
        self.worker.shutdown()
        self.loader.close()
        user32.DestroyWindow(self.hwnd)


def scenario_a(harness: Harness) -> str:
    """Defect 2 through the full hook path: ``ghbdsn`` + ``/`` + Space."""
    harness.reset()
    harness.replacements.clear()
    harness.layout = LANG_ENGLISH
    harness.type_word("ghbdsn")
    harness.key(0xBF, 0x35)  # the / key (UK position of ".")
    harness.key(0x20, 0x39)  # Space
    text = harness.text()
    # Exactly one replacement: strip 7 visible chars (``ghbdsn`` + ``/``)
    # and insert the converted ``привіт.``.
    expected = [(7, "\u043f\u0440\u0438\u0432\u0456\u0442.")]
    if harness.replacements != expected:
        raise AssertionError(f"scenario A replacements: {harness.replacements!r}")
    return text


def scenario_b(harness: Harness) -> str:
    """Defect 1: an untracked left prefix must not be deleted.

    Mirrors the live E2E state: the editor keeps ``ghb`` typed before a
    hook blind window, the re-typed ``ghbdsn `` then commits a range that
    starts inside the existing word.  The task mirrors what the hook
    would have enqueued once the caret guard let it through.
    """
    harness.reset()
    harness.replacements.clear()
    harness.layout = LANG_ENGLISH
    harness.type_word("ghb")
    # A hook blind window / rearm: the app keeps ``ghb`` while the hook
    # forgets the partial word and starts a fresh buffer.
    harness.hook.clear_typed_scans()
    harness.type_word("ghbdsn")
    harness.key(0x20, 0x39)
    before = harness.text()
    if before != "ghbghbdsn ":
        raise AssertionError(f"scenario B precondition: {before!r}")

    context = hooks_module.get_input_context(True, allow_accessibility=False)
    task = CorrectionTask(
        scans=[(EN_TO_SCAN[ch], False) for ch in "ghbdsn"],
        layout=LANG_ENGLISH,
        sep_vk=0x20,
        sep_shifted=False,
        seq=harness.worker.get_seq(),
        history="ghbdsn ",
        context=context,
        caret=len(before),
        generation=harness.worker._context_generation,
        sep_text=" ",
    )
    try:
        harness.worker._do_auto(task)
    except _StaleReplacement as error:
        if "part of an existing word" not in str(error):
            raise
        harness.worker._correcting = False
        return harness.text()
    raise AssertionError("scenario B commit was not declined")


def main() -> int:
    if os.environ.get("QWASDA_ALLOW_GLOBAL_HOOKS"):
        raise RuntimeError("global hooks must not be enabled for the harness")

    import logging

    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")

    # Isolated profile: keep the user's AppData out of this run entirely.
    previous_env = {
        name: os.environ.get(name) for name in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
    }
    profile = Path(tempfile.mkdtemp(prefix="qwasda-m9-repro-"))
    (profile / "roaming").mkdir()
    (profile / "local").mkdir()
    (profile / "temp").mkdir()
    os.environ["APPDATA"] = str(profile / "roaming")
    os.environ["LOCALAPPDATA"] = str(profile / "local")
    os.environ["TEMP"] = str(profile / "temp")
    os.environ["TMP"] = str(profile / "temp")

    harness: Harness | None = None
    try:
        app_dir_override = getattr(sys.modules["qwasda"], "APP_DIR", None)
        if app_dir_override is not None:
            sys.modules["qwasda"].APP_DIR = str(profile / "roaming" / "Qwasda")

        harness = Harness()
        assert harness.text() == "", f"edit must start empty: {harness.text()!r}"
        result_a = scenario_a(harness)
        result_b = scenario_b(harness)

        expected_a = "\u043f\u0440\u0438\u0432\u0456\u0442. "
        ok_a = result_a == expected_a
        ok_b = result_b == "ghbghbdsn "
        sys.stdout.write(f"scenario A text: {result_a!r}  ->  {'PASS' if ok_a else 'FAIL'}\n")
        sys.stdout.write(f"scenario B text: {result_b!r}  ->  {'PASS' if ok_b else 'FAIL'}\n")
        if _global_calls:
            for call in _global_calls:
                sys.stdout.write(f"GLOBAL INPUT GUARD: {call}\n")
            ok_a = ok_b = False
        if harness.foreground_patched:
            sys.stdout.write("note: foreground identity pinned via patched GetForegroundWindow\n")
        return 0 if (ok_a and ok_b and not _global_calls) else 1
    finally:
        if harness is not None:
            harness.close()
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001  (diagnostic tool)
        sys.stderr.write(f"HARNESS FAIL: {error!r}\n")
        sys.exit(1)
