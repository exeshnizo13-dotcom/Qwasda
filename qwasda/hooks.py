"""
Low-level keyboard and mouse hooks for Qwasda.

Implements:
- Keyboard LL hook: captures keystrokes, manages buffers, triggers corrections
- Mouse LL hook: clears buffers on click (focus change)
- DoubleTapDetector: recognizes a configurable modifier double-tap
- CaretGuard: suppresses auto-correct after navigation keys
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import Config
    from .dicts import DictionaryLoader
    from .learning import LearningManager
    from .statistics import StatisticsManager

from .conversion import LETTER_SCANS, PhraseSegment, PhraseToken, Scan
from .win32 import (
    ALT_VKS,
    CTRL_VKS,
    DOWN_MSGS,
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    LANG_ENGLISH,
    LANG_RUSSIAN,
    LANG_UKRAINIAN,
    LLKHF_INJECTED,
    LLMHF_INJECTED,
    MODIFIER_VKS,
    MOUSE_DOWN_MSGS,
    MSLLHOOKSTRUCT,
    NAV_CLEAR_VKS,
    SHIFT_VKS,
    UP_MSGS,
    VK_BACK,
    VK_CAPITAL,
    VK_RETURN,
    VK_SHIFT,
    VK_SPACE,
    VK_TAB,
    WH_KEYBOARD_LL,
    WH_MOUSE_LL,
    WIN_VKS,
    WM_APP_COMMIT_CORRECTION,
    WORD_BREAK_VKS,
    InputContext,
    get_input_context,
    kernel32,
    send_replacement,
    set_foreground_layout,
    user32,
)


def _shortcut_modifier_family(vk: int) -> str | None:
    """Normalize left/right modifier variants for reliable key-up tracking."""
    if vk in CTRL_VKS:
        return "ctrl"
    if vk in ALT_VKS:
        return "alt"
    if vk in WIN_VKS:
        return "win"
    return None


def _call_next_hook(hook: ctypes.c_void_p | None, n_code: int, w_param: int, l_param: int) -> int:
    """Call the next Windows hook and normalize the untyped ctypes result."""
    return int(user32.CallNextHookEx(hook, n_code, w_param, l_param))


# =============================================================================
# Double-Tap Detector
# =============================================================================


class DoubleTapDetector:
    """
    Detects double-tap of the configured trigger modifier.
    Clean tap = key down + up with NO other keys pressed in between.
    Fires on SECOND key UP (so physical key is released before correction).
    """

    __slots__ = (
        "_last_tap",
        "_last_family",
        "_down_family",
        "_interrupted",
        "_trigger_vks",
    )

    def __init__(self, trigger_vks: frozenset[int] = CTRL_VKS):
        self._last_tap = 0.0
        self._last_family: str | None = None
        self._down_family: str | None = None
        self._interrupted = True
        self._trigger_vks = trigger_vks

    @staticmethod
    def _family(vk: int | None) -> str:
        if vk in CTRL_VKS:
            return "ctrl"
        if vk in SHIFT_VKS:
            return "shift"
        if vk in ALT_VKS:
            return "alt"
        return "configured"

    def on_trigger_down(self, vk: int | None = None) -> None:
        family = self._family(vk)
        if self._down_family is None:
            self._down_family = family
            self._interrupted = False
        elif self._down_family != family:
            self.on_other_key()

    def on_trigger_up(self, now: float, window: float, vk: int | None = None) -> bool:
        """
        Returns True if this is the second clean tap within window.
        """
        family = self._family(vk)
        matching_down = self._down_family == family
        self._down_family = None
        if self._interrupted or not matching_down:
            self._last_tap = 0.0
            self._last_family = None
            return False
        if self._last_tap and self._last_family == family and now - self._last_tap < window:
            self._last_tap = 0.0
            self._last_family = None
            return True
        self._last_tap = now
        self._last_family = family
        return False

    def on_other_key(self) -> None:
        """Any other key dirties the current tap."""
        self._interrupted = True
        self._last_tap = 0.0
        self._last_family = None

    def is_trigger(self, vk: int) -> bool:
        return vk in self._trigger_vks

    def set_trigger_vks(self, trigger_vks: frozenset[int]) -> None:
        """Replace the configured double-tap modifiers and reset partial state."""
        self._trigger_vks = trigger_vks
        self._last_tap = 0.0
        self._last_family = None
        self._down_family = None
        self._interrupted = True


# =============================================================================
# Caret Guard (suppresses auto-correct after navigation)
# =============================================================================


class CaretGuard:
    """
    After navigation keys (arrows, Home, End, etc.), the next word fragment
    might be editing existing text. Suppress auto-correct until word boundary.
    """

    __slots__ = ("_suppressed",)

    def __init__(self) -> None:
        self._suppressed = False

    def on_nav(self) -> None:
        self._suppressed = True

    def on_word_break(self) -> bool:
        """Returns True if suppression was active; clears it."""
        result = self._suppressed
        self._suppressed = False
        return result

    def on_focus_change(self) -> None:
        # A new focus may be an empty field or the middle of existing text.
        # The first letter can release this guard using actual caret context.
        self._suppressed = True

    @property
    def suppressed(self) -> bool:
        return self._suppressed


# =============================================================================
# Phrase Buffer (for manual multi-word conversion)
# =============================================================================


class PhraseBuffer:
    """
    Accumulates words and separators for full-phrase manual conversion.
    Survives word boundaries; cleared on auto-correct, navigation, hotkeys.
    """

    def __init__(self, max_tokens: int = 400):
        self.tokens: list[PhraseToken] = []
        self.max_tokens = max_tokens

    def add_letter(self, scan: int, shifted: bool) -> None:
        if self.tokens and self.tokens[-1][0] == "w":
            self.tokens[-1][1].append((scan, shifted))
        else:
            self.tokens.append(("w", [(scan, shifted)]))
        self._trim()

    def add_sep(self, vk: int, shifted: bool = False) -> None:
        if self.tokens:
            self.tokens.append(("s", (vk, shifted)))

    def backspace(self) -> None:
        if not self.tokens:
            return
        last = self.tokens[-1]
        if last[0] == "w":
            if last[1]:
                last[1].pop()
            if not last[1]:
                self.tokens.pop()
        else:
            self.tokens.pop()

    def clear(self) -> None:
        self.tokens.clear()

    def copy(self) -> list[PhraseToken]:
        copied: list[PhraseToken] = []
        for token in self.tokens:
            if token[0] == "w":
                copied.append(("w", list(token[1])))
            else:
                copied.append(("s", token[1]))
        return copied

    def has_words(self) -> bool:
        return any(t[0] == "w" and t[1] for t in self.tokens)

    def get_last_word_scans(self) -> list[Scan] | None:
        """Return the scans of the last word token, or None."""
        if self.tokens and self.tokens[-1][0] == "w":
            return list(self.tokens[-1][1])
        return None

    def _trim(self) -> None:
        if len(self.tokens) > self.max_tokens:
            del self.tokens[: self.max_tokens // 2]


# =============================================================================
# Correction Worker (runs off hook thread)
# =============================================================================


@dataclass
class CorrectionTask:
    """Task for background correction worker."""

    scans: list[tuple[int, bool]]
    layout: int
    sep_vk: int
    sep_shifted: bool
    seq: int
    is_manual: bool = False
    phrase: list[PhraseToken] | None = None
    input_reserved: bool = False
    context: InputContext | None = None
    history: str = ""
    generation: int = 0
    caret: int | None = None
    require_boundary: bool = False
    sep_text: str = ""


class _StaleReplacement(Exception):
    """The prepared range no longer belongs to the current input context."""


class _UnreadableReplacement(_StaleReplacement):
    """The same focused editor cannot currently expose its text."""


# (visible length, replacement text, target layout, separator vk,
#  separator shifted, visible source text, visible separator text,
#  separator text used in the replacement payload)
_PendingCorrection = tuple[int, str, int, int, bool, str, str, str]

# Characters that Ukrainian and Russian layouts type at boundary positions
# where the English tables below would report something else.  Both layouts
# share the same punctuation for these keys.  Shift+3 (``№`` on real layouts)
# is intentionally absent until it is confirmed on a live Windows layout.
_CYRILLIC_OEM = {0xBF: "."}
_CYRILLIC_SHIFTED_OEM = {0xBF: ","}
_CYRILLIC_SHIFTED_DIGITS = {0x34: ";", 0x36: ":", 0x37: "?"}

# Chromium and Electron editors publish typed text through UI Automation a
# few hundred milliseconds after the key reaches the field, and reads taken
# while the field is republishing fail inside the provider.  A correction
# task is queued on the separator's key-down, so its first snapshot can still
# miss the separator even though the editor is healthy.  Wait briefly
# (read-only) for the text to catch up instead of dropping the word.
_LAG_READ_ATTEMPTS = 25
_LAG_READ_DELAY = 0.02

# A second boundary key (``))``) can reach an Electron/Chromium field before
# the worker reads its text, leaving the caret past the range a task owns.
# Only a short run of punctuation is accepted there and re-typed verbatim.
_BOUNDARY_TAIL_LIMIT = 3


@dataclass
class _CommitRequest:
    callback: Callable[[], None]
    done: threading.Event
    error: Exception | None = None
    cancelled: bool = False
    started: bool = False
    guard: threading.Lock = field(default_factory=threading.Lock)


class CorrectionWorker:
    """
    Serializes all SendInput operations off the LL hook thread.
    Hook only enqueues tasks; worker processes them sequentially.
    """

    def __init__(
        self,
        dict_loader: DictionaryLoader,
        learning: LearningManager,
        config: Config,
        get_layout_func: Callable[[bool], int],
        statistics: StatisticsManager | None = None,
    ):
        self.dict_loader = dict_loader
        self.learning = learning
        self.config = config
        self.get_layout = get_layout_func
        self.statistics = statistics
        self._logger = logging.getLogger("qwasda.correction")

        self._queue: queue.Queue[CorrectionTask | None] = queue.Queue()
        # Correction paths update undo state while already holding this lock.
        # An RLock keeps those nested state transitions from deadlocking the
        # worker after the first batched or manual conversion.
        self._lock = threading.RLock()
        # Hook callbacks must never wait for the worker.  These events let the
        # hook request state invalidation while the worker owns its lock.
        self._clear_pending_requested = threading.Event()
        self._clear_undo_requested = threading.Event()
        self._seq_lock = threading.Lock()
        self._correcting = False
        self._input_seq = 0
        self._context_generation = 0
        self._pending_corrections: list[_PendingCorrection] = []
        # A phrase may begin with a word that is valid in both layouts (for
        # example ``ye`` in English and ``ну`` in Ukrainian).  Keep that
        # unresolved prefix until a later unambiguous correction or an actual
        # layout change supplies context, then rewrite the prefix as one batch.
        self._deferred_prefix: list[_PendingCorrection] = []
        self._deferred_source_layout: int | None = None
        self._deferred_target_layout: int | None = None
        self._deferred_has_source_mismatch = False
        self._last_autocorrect: tuple[list[Scan], int, int, str, int, bool, str, str] | None = None
        self._autocorrect_undo_available = False
        self._last_manual: tuple[list[PhraseSegment], int, int] | None = None
        self._manual_undo_available = False
        self._last_manual_visible = ""
        self._active_task: CorrectionTask | None = None
        self._keyboard_hook: KeyboardHook | None = None
        self._commit_thread_id: int | None = None
        self._commits: queue.Queue[_CommitRequest] = queue.Queue()

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def enqueue(self, task: CorrectionTask) -> None:
        self._queue.put(task)

    def increment_seq(self) -> int:
        with self._seq_lock:
            self._input_seq += 1
            return self._input_seq

    def reserve_input(self) -> None:
        """Compatibility no-op; hook callbacks must never block."""

    def release_input(self) -> None:
        """Compatibility no-op for legacy callers."""

    def get_seq(self) -> int:
        with self._seq_lock:
            return self._input_seq

    def commit_pending(self) -> None:
        """Called only by the message/hook thread; never acquire worker locks."""
        while not self._commits.empty():
            request = self._commits.get_nowait()
            try:
                with request.guard:
                    if request.cancelled:
                        continue
                    request.started = True
                request.callback()
            except Exception as error:
                request.error = error
            finally:
                request.done.set()

    def _dispatch_commit(self, callback: Callable[[], None]) -> None:
        if self._commit_thread_id is None:
            raise _StaleReplacement("No hook thread available for replacement")
        request = _CommitRequest(callback, threading.Event())
        self._commits.put(request)
        if not user32.PostThreadMessageW(self._commit_thread_id, WM_APP_COMMIT_CORRECTION, 0, 0):
            request.cancelled = True
            raise _StaleReplacement("Unable to schedule replacement")
        if not request.done.wait(1.0):
            with request.guard:
                if not request.started:
                    request.cancelled = True
                    raise _StaleReplacement("Hook thread did not accept replacement")
            # Once accepted, a commit belongs to the hook thread until it has
            # finished. Never let a timeout start another task concurrently.
            request.done.wait()
        if request.error:
            raise request.error

    def clear_autocorrect_undo(self) -> None:
        self._clear_undo_requested.set()

    def clear_pending(self) -> None:
        """Discard confirmed corrections and unresolved phrase context."""
        self._context_generation += 1
        self._clear_pending_requested.set()

    def _consume_async_controls_locked(self) -> None:
        """Apply hook-originated invalidations while the worker owns its lock."""
        if self._clear_pending_requested.is_set():
            self._clear_pending_requested.clear()
            self._pending_corrections.clear()
            self._clear_deferred_prefix()
        if self._clear_undo_requested.is_set():
            self._clear_undo_requested.clear()
            self._autocorrect_undo_available = False
            self._last_autocorrect = None
            self._manual_undo_available = False
            self._last_manual = None

    def _clear_deferred_prefix(self) -> None:
        self._deferred_prefix.clear()
        self._deferred_source_layout = None
        self._deferred_target_layout = None
        self._deferred_has_source_mismatch = False

    def _run(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:  # Shutdown sentinel
                break
            try:
                if task.is_manual:
                    self._do_manual(task)
                else:
                    self._do_auto(task)
            except _StaleReplacement as error:
                self._logger.info(
                    "Correction skipped: %s",
                    error,
                    extra={
                        "input_seq": self._input_seq,
                        "context_generation": self._context_generation,
                        "task_seq": task.seq,
                        "task_generation": task.generation,
                        "caret": task.caret,
                        "require_boundary": task.require_boundary,
                        "scan_count": len(task.scans),
                        "layout": task.layout,
                        "manual": task.is_manual,
                    },
                )
                self._pending_corrections.clear()
                self._clear_deferred_prefix()
                self.clear_autocorrect_undo()
            except Exception:
                self._logger.exception(
                    "Correction task failed",
                    extra={
                        "layout": task.layout,
                        "scan_count": len(task.scans),
                        "separator": task.sep_vk,
                        "manual": task.is_manual,
                    },
                )
            finally:
                try:
                    # A failed SendInput/dictionary operation must not leave
                    # the worker permanently rejecting all subsequent keys.
                    with self._lock:
                        self._correcting = False
                finally:
                    self._queue.task_done()

    def shutdown(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=1.0)

    # -------------------------------------------------------------------------
    # Auto-correction
    # -------------------------------------------------------------------------

    def _do_auto(self, task: CorrectionTask) -> None:
        from .conversion import autocorrect_replacement

        with self._lock:
            self._consume_async_controls_locked()
            if task.generation != self._context_generation:
                return
            if self._correcting:
                return
            self._correcting = True
            self._active_task = task

            # A task with a word is queued from the punctuation/space key-down,
            # so its separator still needs a moment to reach the target app.
            # An empty task represents a following separator (for example the
            # space after ``Здається,``); it is already visible by the time the
            # worker reaches it.  Waiting again let the second word start and
            # unnecessarily postponed correction until that word's boundary.
            if task.scans and self.get_seq() == task.seq:
                # Older tasks only accumulate a pending range; sleeping for
                # every queued word builds a backlog during fast typing for
                # no benefit.
                time.sleep(0.03)

            # Use the source layout captured by the hook at the word boundary.
            # The user can switch layouts while this task waits in the queue;
            # probing here would then reinterpret the already-visible word as
            # if it had been typed in the new layout and skip its correction.
            layout = task.layout

            converted, target = autocorrect_replacement(
                task.scans,
                layout,
                self.dict_loader,
                self.learning,
                self.config.min_autocorrect_len,
                self.config.min_en_to_uk,
                getattr(self.config, "ru_to_uk_enabled", True),
            )
            if len(task.scans) == 1 and layout == LANG_ENGLISH:
                prefix = task.history[:-len(task.scans) - 1].rstrip()
                previous = prefix.split()[-1] if prefix else ""
                if previous and self.dict_loader.contains_en(previous.lower()):
                    converted, target = None, None
            self._consume_async_controls_locked()

            if self._defer_or_confirm_prefix(task, converted, target):
                self._correcting = False
                return

            if not converted and not self._pending_corrections:
                self._correcting = False
                return

            # Race check: did user type more?
            if self._input_seq != task.seq and not self._boundary_still_owned(task):
                if converted is not None and target is not None:
                    self._pending_corrections.append(
                        (
                            len(task.scans),
                            converted,
                            target,
                            task.sep_vk,
                            task.sep_shifted,
                            self._scans_to_layout(task.scans, task.layout),
                            task.sep_text,
                            self._sep_payload_text(
                                task.sep_vk, task.sep_shifted, task.layout, target
                            ),
                        )
                    )
                elif self._pending_corrections:
                    # Keep the pending range contiguous.  Once the first word
                    # establishes the intended layout, an unknown/short word
                    # between it and the eventual pause still has to be
                    # included in the later batch replacement.  Dropping the
                    # range here used to leave text such as ``ntgth ws`` on
                    # screen and only switch the layout for the next word.
                    pending_target = self._pending_corrections[-1][2]
                    passthrough, passthrough_target = self._pending_passthrough(
                        task, pending_target
                    )
                    self._pending_corrections.append(
                        (
                            len(task.scans),
                            passthrough,
                            passthrough_target,
                            task.sep_vk,
                            task.sep_shifted,
                            self._scans_to_layout(task.scans, task.layout),
                            task.sep_text,
                            task.sep_text,
                        )
                    )
                else:
                    self._pending_corrections.clear()
                self._correcting = False
                return

            sep_len = 1 if task.sep_vk else 0
            pending = list(self._pending_corrections)
            self._pending_corrections.clear()

            # Clear phrase buffer - auto-correct "settles" the text
            # (handled by engine)

            try:
                if converted is None or target is None:
                    # Current word OK, but have pending - apply them
                    pending_target = pending[-1][2]
                    cur_text, pending_target = self._pending_passthrough(task, pending_target)
                    self._replace_batch(
                        pending,
                        len(task.scans),
                        cur_text,
                        pending_target,
                        task.sep_vk,
                        task.sep_shifted,
                        task.sep_text,
                    )
                    self.clear_autocorrect_undo()
                elif pending:
                    self._replace_batch(
                        pending,
                        len(task.scans),
                        converted,
                        target,
                        task.sep_vk,
                        task.sep_shifted,
                        self._sep_payload_text(
                            task.sep_vk, task.sep_shifted, task.layout, target
                        ),
                    )
                    self.clear_autocorrect_undo()
                    if self.statistics:
                        self.statistics.record_layout_switch()
                        self.statistics.record_autocorrection(len(pending) + 1)
                else:
                    payload_sep = self._sep_payload_text(
                        task.sep_vk, task.sep_shifted, task.layout, target
                    )
                    self._replace_single(
                        len(task.scans) + sep_len,
                        converted,
                        target,
                        task.sep_vk,
                        task.sep_shifted,
                        payload_sep,
                    )
                    # Enable undo for single auto-correct
                    if self.config.learning_enabled:
                        self._last_autocorrect = (
                            list(task.scans),
                            layout,
                            target,
                            converted,
                            task.sep_vk,
                            task.sep_shifted,
                            task.sep_text,
                            payload_sep,
                        )
                        self._autocorrect_undo_available = True
                    else:
                        self.clear_autocorrect_undo()
                    if self.statistics:
                        self.statistics.record_layout_switch()
                        self.statistics.record_autocorrection()
            except _UnreadableReplacement as error:
                # UIA can temporarily fail in an Electron input field. Keep
                # the contiguous run for the next boundary, where a fresh
                # snapshot must validate the entire suffix before replacing.
                # Enter/Tab tasks never reach this path: the hook lets their
                # physical action through without queueing a correction.
                if task.generation == self._context_generation:
                    if converted is None or target is None:
                        retained_text, retained_target = self._pending_passthrough(
                            task, pending[-1][2]
                        )
                    else:
                        retained_text, retained_target = converted, target
                    self._pending_corrections = pending + [
                        (
                            len(task.scans),
                            retained_text,
                            retained_target,
                            task.sep_vk,
                            task.sep_shifted,
                            self._scans_to_layout(task.scans, task.layout),
                            task.sep_text,
                            self._sep_payload_text(
                                task.sep_vk, task.sep_shifted, task.layout, retained_target
                            ),
                        )
                    ]
                    if len(self._pending_corrections) > 64:
                        self._pending_corrections.clear()
                self._logger.info(
                    "Correction deferred: %s",
                    error,
                    extra={
                        "input_seq": self._input_seq,
                        "task_seq": task.seq,
                        "task_generation": task.generation,
                        "require_boundary": task.require_boundary,
                        "scan_count": len(task.scans),
                        "layout": task.layout,
                        "manual": task.is_manual,
                        "pending": len(self._pending_corrections),
                    },
                )
            self._correcting = False

    def _replace_single(
        self,
        strip_len: int,
        text: str,
        target_layout: int,
        sep_vk: int,
        sep_shifted: bool,
        sep_text: str | None = None,
    ) -> None:
        self._commit_replace(
            strip_len, text, target_layout, (sep_vk, sep_shifted), sep_text=sep_text
        )

    def _replace_batch(
        self,
        pending: list[_PendingCorrection],
        cur_len: int,
        cur_text: str,
        cur_target: int,
        cur_sep_vk: int,
        cur_sep_shifted: bool,
        cur_sep_text: str | None = None,
    ) -> None:
        total_bs = (1 if cur_sep_vk else 0) + cur_len
        text_parts: list[str] = []
        source_parts: list[str] = []
        for orig_len, ptext, _, _psep_vk, _psep_shifted, psource, psep_text, psep_payload in pending:
            total_bs += orig_len + (1 if _psep_vk else 0)
            text_parts.append(ptext + psep_payload)
            source_parts.append(psource + psep_text)

        task = self._active_task
        cur_visible_len = cur_len + (1 if cur_sep_vk else 0)
        cur_source = task.history[-cur_visible_len:] if task and task.history else ""
        source_parts.append(cur_source)

        text = "".join(text_parts)
        self._commit_replace(
            total_bs,
            text + cur_text,
            cur_target,
            (cur_sep_vk, cur_sep_shifted),
            source="".join(source_parts),
            sep_text=cur_sep_text,
        )

    @staticmethod
    def _separator_text(vk: int, shifted: bool = False, layout: int = 0) -> str:
        if not vk:
            return ""
        if vk in (VK_SPACE, VK_RETURN, VK_TAB):
            return {VK_SPACE: " ", VK_RETURN: "\n", VK_TAB: "\t"}[vk]
        normal = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".",
                  0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'"}
        shifted_chars = {0xBA: ":", 0xBB: "+", 0xBC: "<", 0xBD: "_", 0xBE: ">",
                         0xBF: "?", 0xC0: "~", 0xDB: "{", 0xDC: "|", 0xDD: "}", 0xDE: '"'}
        cyrillic = layout in (LANG_UKRAINIAN, LANG_RUSSIAN)
        if 0x30 <= vk <= 0x39:
            if shifted and cyrillic and vk in _CYRILLIC_SHIFTED_DIGITS:
                return _CYRILLIC_SHIFTED_DIGITS[vk]
            return ")!@#$%^&*("[vk - 0x30] if shifted else chr(vk)
        if cyrillic:
            cyrillic_chars = _CYRILLIC_SHIFTED_OEM if shifted else _CYRILLIC_OEM
            if vk in cyrillic_chars:
                return cyrillic_chars[vk]
        return (shifted_chars if shifted else normal).get(vk, "")

    def _sep_payload_text(
        self, sep_vk: int, sep_shifted: bool, source_layout: int, target_layout: int
    ) -> str:
        """Separator text as it must appear in the replacement payload.

        The visible separator is typed by the source layout.  After an
        EN→cyrillic correction the same physical key is re-read in the
        target layout (``/`` becomes ``.``).  The resolver only re-reads
        punctuation positions, so keys that are letters in the target
        layout (``;``/``ж``, ``.``/``ю``) keep the source reading.
        """
        visible = self._separator_text(sep_vk, sep_shifted, source_layout)
        if not sep_vk or not visible or source_layout == target_layout:
            return visible
        if source_layout == LANG_ENGLISH and target_layout in (LANG_UKRAINIAN, LANG_RUSSIAN):
            target_text = self._separator_text(sep_vk, sep_shifted, target_layout)
            if target_text:
                return target_text
        return visible

    def _segments_text(self, segments: list[PhraseSegment]) -> str:
        return "".join(value if kind == "text" else self._separator_text(
            *(value if isinstance(value, tuple) else (value, False)))
            for kind, value in segments)

    @staticmethod
    def _snapshot_lags_behind(context: InputContext | None, expected: str) -> bool:
        """Whether the editor still shows only a prefix of the expected run.

        Accessibility providers publish text in batches, so a snapshot taken
        right after the boundary key can end before the separator.  Such a
        snapshot is not stale: the range is complete in the editor, but the
        provider has not exposed its tail yet.  Only a visible prefix that
        starts at a word boundary qualifies; a complete or different range
        must go through the normal freshness checks.
        """
        if (context is None or context.text is None
                or context.start is None or context.start != context.end):
            return False
        visible = context.text[:context.start]
        if visible.endswith(expected):
            return False
        for size in range(min(len(expected) - 1, len(visible)), 0, -1):
            if visible[-size:] != expected[:size]:
                continue
            before = visible[-size - 1] if len(visible) > size else ""
            if not before or not (before.isalnum() or before in "'’_"):
                return True
        return False

    @staticmethod
    def _provider_lags_behind(
        context: InputContext | None, expected: str, baseline: InputContext
    ) -> bool:
        """Whether the same focused editor still hides the typed boundary.

        Chromium and Electron republish the field while the text changes: a
        read taken during that window fails inside the provider and yields no
        text at all, and a read taken right after it may still end before the
        separator.  Both are transient and must not discard the run.  A
        different focus identity is not a lag, so the normal freshness checks
        still see it.
        """
        if context is None or context.identity != baseline.identity:
            return False
        if context.text is None:
            return True
        return CorrectionWorker._snapshot_lags_behind(context, expected)

    @staticmethod
    def _boundary_tail(
        context: InputContext | None,
        expected: str,
        strip_len: int,
        task: CorrectionTask,
    ) -> str:
        """Characters the user typed after this task's boundary, if any.

        A repeated boundary key can reach the field before the worker reads
        it, so the caret already sits past the range this task owns.  The
        visible run then ends with the expected suffix followed by typed
        punctuation.  Covering and re-typing that punctuation verbatim keeps
        the user's text intact; word characters are never accepted, so a
        partially typed next word is left untouched, and line breaks or tabs
        stay out because a character cannot replace their key action.
        """
        if not task.require_boundary or task.caret is not None:
            return ""
        if context is None or context.text is None or context.start is None:
            return ""
        if context.start != context.end or context.start < strip_len:
            return ""
        visible = context.text[:context.start]
        if visible.endswith(expected):
            return ""
        for size in range(1, _BOUNDARY_TAIL_LIMIT + 1):
            start = context.start - strip_len - size
            if start < 0:
                break
            if visible[start:start + strip_len] != expected:
                continue
            tail = visible[start + strip_len:context.start]
            if len(tail) == size and all(
                ch.isprintable() and not ch.isalnum() and ch not in "'’_" for ch in tail
            ):
                return tail
            return ""
        return ""

    def _boundary_still_owned(self, task: CorrectionTask) -> bool:
        """Whether a raced boundary task still owns an intact visible range.

        Fast typing can add punctuation after the boundary before the worker
        reads the text, which bumps the input sequence.  Such a task may keep
        the normal path because the read confirms its range; every other
        raced task keeps the older pending-batch behaviour.
        """
        if (not task.require_boundary or task.caret is not None
                or self._pending_corrections or task.context is None):
            return False
        strip_len = len(task.scans) + (1 if task.sep_vk else 0)
        if strip_len <= 0:
            return False
        expected = task.history[-strip_len:]
        if len(expected) != strip_len:
            return False
        context = get_input_context(True)
        if context is None or context.identity != task.context.identity:
            return False
        return bool(self._boundary_tail(context, expected, strip_len, task))

    def _commit_replace(
        self,
        strip_len: int,
        text: str,
        target: int,
        separator: tuple[int, bool] = (0, False),
        source: str | None = None,
        sep_text: str | None = None,
    ) -> None:
        task = self._active_task
        if task is None or task.context is None or strip_len <= 0:
            raise _StaleReplacement("Missing current input range")
        expected = source if source is not None else task.history[-strip_len:]
        if len(expected) != strip_len:
            raise _StaleReplacement("Replacement exceeds observed input")

        def validate(context: InputContext | None) -> None:
            if context is None or context.identity != task.context.identity:
                raise _StaleReplacement("Focus changed")
            if context.text is None:
                raise _UnreadableReplacement("Editor cannot confirm the replacement range")
            if context.start != context.end or context.start is None:
                raise _StaleReplacement("Selection changed")
            if task.context.element_id is not None and context.element_id != task.context.element_id:
                raise _StaleReplacement("Focused text element changed")
            if task.caret is not None and context.start != task.caret:
                raise _StaleReplacement("Caret moved outside the observed range")
            if task.caret is None and not task.require_boundary and not task.is_manual:
                raise _StaleReplacement("No observed caret position")
            if context.start < strip_len or context.text[context.start - strip_len:context.start] != expected:
                raise _StaleReplacement("Visible suffix differs from observed input")
            start = context.start - strip_len
            if task.require_boundary:
                # A transiently unreadable hook-time snapshot must not disable
                # all corrections. Confirm the complete word/run here instead.
                left = context.text[start - 1:start] if start else ""
                right = context.text[context.start:context.start + 1]
                if any(ch.isalnum() or ch in "'’_" for ch in left + right):
                    raise _StaleReplacement("Observed range is part of an existing word")
            elif not task.is_manual and start > 0:
                # A caret-known range still has to start at a word boundary:
                # untracked text left by a hook reset, a click or a dead hook
                # window must not be deleted together with the observed word.
                left = context.text[start - 1]
                if left.isalnum() or left in "'’_":
                    raise _StaleReplacement("Observed range is part of an existing word")
            if task.generation != self._context_generation:
                raise _StaleReplacement("Input changed before commit")
            if self.get_seq() != task.seq and not tail:
                # Punctuation typed after the boundary is already part of the
                # confirmed range; any other new input keeps this task stale.
                raise _StaleReplacement("Input changed before commit")

        # UIA providers may require the hook/message thread to pump messages.
        # Never wait for COM/provider replies on that thread (or in its LL
        # callback). Read and validate on the worker before scheduling input.
        context = get_input_context(True)
        if task.require_boundary and separator[0] and task.context is not None:
            for _ in range(_LAG_READ_ATTEMPTS):
                if not self._provider_lags_behind(context, expected, task.context):
                    break
                time.sleep(_LAG_READ_DELAY)
                context = get_input_context(True)
            if self._provider_lags_behind(context, expected, task.context):
                # The provider still hides the separator. Keep the contiguous
                # run for the next boundary, which must validate the whole
                # suffix again before any replacement is injected.
                raise _UnreadableReplacement(
                    "Editor text has not caught up with the typed separator")
        tail = self._boundary_tail(context, expected, strip_len, task)
        if tail:
            # The user pressed the boundary again before this snapshot. Cover
            # those characters too and re-type them verbatim after the payload.
            strip_len += len(tail)
            expected += tail
        validate(context)

        def current_context() -> InputContext | None:
            current = get_input_context(True, allow_accessibility=False)
            if current is None or current.identity != task.context.identity:
                raise _StaleReplacement("Focus changed")
            if current.text is not None:
                validate(current)
                if (context.text, context.start, context.end) != (current.text, current.start, current.end):
                    raise _StaleReplacement("Editor changed before commit")
            if task.generation != self._context_generation:
                raise _StaleReplacement("Input changed before commit")
            if self.get_seq() != task.seq and not tail:
                raise _StaleReplacement("Input changed before commit")
            return current

        def commit() -> None:
            current_context()
            previous_layout = self.get_layout(True)
            set_foreground_layout(target)
            # Layout activation can pump messages. Check focus and sequence
            # again, immediately before the single atomic input batch.
            try:
                current_context()
            except _StaleReplacement:
                current = get_input_context()
                if current is not None and current.identity == task.context.identity:
                    set_foreground_layout(previous_layout)
                raise
            vk, shifted = separator
            final_key = separator if vk in (VK_RETURN, VK_TAB) else (0, False)
            resolved_sep = sep_text
            if resolved_sep is None:
                resolved_sep = task.sep_text or self._separator_text(vk, shifted)
            payload = text if final_key[0] else text + resolved_sep
            if tail:
                payload += tail
            try:
                send_replacement(strip_len, payload, final_key)
            except Exception:
                if self._keyboard_hook is not None:
                    self._keyboard_hook.clear_typed_scans()
                    self._keyboard_hook.phrase_buffer.clear()
                    self._keyboard_hook.caret_guard.on_nav()
                self.clear_pending()
                self.clear_autocorrect_undo()
                raise
            hook = self._keyboard_hook
            if hook is not None:
                hook.clear_typed_scans()
                hook.phrase_buffer.clear()
                hook._phrase_layout = None
                if separator[0]:
                    hook.caret_guard.on_word_break()
                else:
                    hook.caret_guard.on_nav()

        self._dispatch_commit(commit)

    def _scans_to_layout(self, scans: list[tuple[int, bool]], layout: int) -> str:
        from .conversion import scans_to_eng, scans_to_ukr

        if layout == LANG_UKRAINIAN:
            return scans_to_ukr(scans)
        if layout == LANG_RUSSIAN:
            from .conversion import scans_to_rus

            return scans_to_rus(scans)
        return scans_to_eng(scans)

    def _pending_passthrough(self, task: CorrectionTask, target: int) -> tuple[str, int]:
        """A pending batch must not silently convert mixed or unknown text."""
        from .conversion import UK_SINGLE_WORDS, UKRAINIAN_OEM_LETTER_SCANS

        source = self._scans_to_layout(task.scans, task.layout)
        if not source:
            return source, target

        # Trailing OEM positions are punctuation in English (``hello.``) and
        # letters in Ukrainian/Russian (``ю``).  Split them when either layout
        # in play reads them as punctuation.
        split_tail = LANG_ENGLISH in (task.layout, target)
        core_scans = list(task.scans)
        if split_tail:
            while core_scans and core_scans[-1][0] in UKRAINIAN_OEM_LETTER_SCANS:
                core_scans.pop()
        core = self._scans_to_layout(core_scans, task.layout) if core_scans else ""

        if task.layout == LANG_ENGLISH:
            # Trailing OEM positions are punctuation in English (``hello.``),
            # so the dictionary lookup must use the word before them.  A known
            # core keeps the whole source, including the typed punctuation.
            valid_source = (
                len(task.scans) == 1
                or source.lower() in self.learning.block_en
                or any(
                    word and self.dict_loader.contains_en(word.lower()) is True
                    for word in (source, core)
                )
            )
        elif task.layout == LANG_UKRAINIAN:
            source_l = source.lower()
            # The shipped uk dictionary has no single-letter entries, while
            # the English one contains every Latin letter.  Normative
            # Ukrainian one-letter words are defined separately and must not
            # be converted just because their Latin twin is in a dictionary.
            valid_source = (
                source_l in self.learning.block_uk
                or self.dict_loader.contains_uk(source_l) is True
                or (len(task.scans) == 1 and source_l in UK_SINGLE_WORDS)
            )
        else:
            valid_source = False
        valid_source = bool(source) and valid_source
        if valid_source:
            return source, task.layout

        # M6.2: switch layouts only when the target reading is a known word.
        # Otherwise nothing proves that the user wanted a conversion, and the
        # visible text must survive unchanged.
        target_core = self._scans_to_layout(core_scans, target) if core_scans else ""
        known_target = False
        if target_core and target == LANG_UKRAINIAN:
            known_target = self.dict_loader.contains_uk(target_core.lower()) is True
        elif target_core and target == LANG_ENGLISH:
            known_target = self.dict_loader.contains_en(target_core.lower()) is True
        if known_target:
            tail_layout = LANG_ENGLISH if split_tail else task.layout
            tail = self._scans_to_layout(task.scans[len(core_scans) :], tail_layout)
            return target_core + tail, target

        # A trailing OEM key may also be a real Ukrainian letter (``люблю``).
        # Keep the letter reading only when the whole word is known and the
        # stem without that key is not; otherwise the typed punctuation wins.
        if split_tail:
            target_full = self._scans_to_layout(task.scans, target)
            known_full = False
            if target_full and target == LANG_UKRAINIAN:
                known_full = self.dict_loader.contains_uk(target_full.lower()) is True
            elif target_full and target == LANG_ENGLISH:
                known_full = self.dict_loader.contains_en(target_full.lower()) is True
            if known_full:
                return target_full, target
        return source, task.layout

    # -------------------------------------------------------------------------
    # Manual conversion
    # -------------------------------------------------------------------------

    def _do_manual(self, task: CorrectionTask) -> None:
        from .conversion import convert_phrase, manual_phrase_suffix

        with self._lock:
            self._consume_async_controls_locked()
            if self.get_seq() != task.seq or task.generation != self._context_generation:
                return
            if self._correcting:
                return
            self._correcting = True
            self._active_task = task
            self._pending_corrections.clear()
            self._clear_deferred_prefix()

            # Undo stores the actual replacement text; the hook history has
            # already been settled and cleared after the previous commit.
            if self._autocorrect_undo_available and self._last_autocorrect:
                self._undo_autocorrect()
                self._correcting = False
                return

            if self._manual_undo_available and self._last_manual:
                original_segments, strip_len, original_layout = self._last_manual
                self._replace_phrase(original_segments, strip_len, original_layout)
                self._manual_undo_available = False
                self._last_manual = None
                self._correcting = False
                return

            layout = task.layout or self.get_layout(True)
            phrase = task.phrase or []
            phrase = manual_phrase_suffix(
                phrase,
                layout,
                self.dict_loader,
                self.learning,
                self.config.min_autocorrect_len,
                self.config.min_en_to_uk,
                getattr(self.config, "ru_to_uk_enabled", True),
            )

            if phrase:
                result = convert_phrase(
                    phrase, layout, self.dict_loader, self.learning
                )
                if result[0] is not None:
                    segments, strip_len, target = result
                    original_segments = self._render_phrase(phrase, layout)
                    self._replace_phrase(segments, strip_len, target)
                    self._last_manual = (original_segments, strip_len, layout)
                    self._last_manual_visible = self._segments_text(segments)
                    self._manual_undo_available = True
                    self._autocorrect_undo_available = False
                    self._last_autocorrect = None
                    if self.statistics:
                        self.statistics.record_layout_switch()
                        self.statistics.record_manual_conversion()
                    # Learn words if enabled
                    if self.config.learning_enabled:
                        self._learn_from_phrase(phrase, layout, target)
                    self._correcting = False
                    return

            self._correcting = False

    def _render_phrase(self, phrase: list[PhraseToken], layout: int) -> list[PhraseSegment]:
        from .conversion import scans_to_eng, scans_to_rus, scans_to_ukr

        segments: list[PhraseSegment] = []
        for kind, value in phrase:
            if kind == "w":
                if layout == LANG_UKRAINIAN:
                    text = scans_to_ukr(value)
                elif layout == LANG_RUSSIAN:
                    text = scans_to_rus(value)
                else:
                    text = scans_to_eng(value)
                segments.append(("text", text))
            else:
                segments.append(("sep", value))
        return segments

    def _defer_or_confirm_prefix(
        self,
        task: CorrectionTask,
        converted: str | None,
        target: int | None,
    ) -> bool:
        """Resolve ambiguous phrase starts using later layout context.

        Returns True when the task was stored as unresolved context and needs
        no immediate replacement.  On confirmation, the stored prefix is
        promoted to the normal batch-replacement path and False is returned.
        """
        from .conversion import scans_to_eng, scans_to_ukr

        # Confirmed/race-delayed corrections already define the direction;
        # let the existing contiguous batch logic handle the current task.
        if self._pending_corrections and not self._deferred_prefix:
            return False

        if self._deferred_prefix:
            source_layout = self._deferred_source_layout
            target_layout = self._deferred_target_layout
            if source_layout is None or target_layout is None:
                self._clear_deferred_prefix()
                return False

            # A real word in the opposite layout confirms how the unresolved
            # leading fragment should be read.  An unambiguous auto-correction
            # in that same direction is equally strong evidence.
            # A layout change alone can be an intentional mixed-language
            # phrase (``hello, світ``).  Only use it as confirmation if the
            # retained prefix also contains a word invalid in its source
            # layout.  An unambiguous autocorrection is sufficient by itself.
            layout_confirms = (
                task.layout == target_layout
                and bool(task.scans)
                and self._deferred_has_source_mismatch
            )
            # A later correction alone is not enough to reinterpret an
            # otherwise-valid prefix.  Sentences such as ``це ... clanfolk``
            # may start with a word valid in both physical readings; treating
            # the final English name as confirmation rewrites the whole
            # Ukrainian sentence.  Require an actual source-language mismatch
            # inside the retained run or the confirming word itself. A forced
            # conversion of a valid source word is not language evidence.
            current_source_mismatch = False
            if (converted is not None and target == target_layout
                    and task.layout == source_layout == LANG_ENGLISH):
                # Short English dictionary abbreviations such as "yt" can
                # mean a common Ukrainian word ("не"). The next unambiguous
                # Ukrainian word confirms that reading. Do not apply this
                # inference to a Ukrainian prefix followed by an English name.
                source = scans_to_eng(task.scans).lower()
                current_source_mismatch = bool(source) and not self.dict_loader.contains_en(source)
            correction_confirms = (
                converted is not None
                and target == target_layout
                and (self._deferred_has_source_mismatch or current_source_mismatch)
            )
            if layout_confirms or correction_confirms:
                self._pending_corrections = (
                    list(self._deferred_prefix) + self._pending_corrections
                )
                self._clear_deferred_prefix()
                return False

            # Separators after a physical layout switch still lie between the
            # prefix and the confirming word, so keep them in the replacement
            # span.  The next real target-layout word will confirm it.
            if task.layout == target_layout and not task.scans and task.sep_vk:
                self._deferred_prefix.append(
                    (
                        0,
                        "",
                        target_layout,
                        task.sep_vk,
                        task.sep_shifted,
                        "",
                        task.sep_text,
                        self._sep_payload_text(
                            task.sep_vk, task.sep_shifted,
                            task.layout, target_layout,
                        ),
                    )
                )
                return True

            if task.layout == source_layout and converted is None:
                if task.sep_vk in (VK_RETURN, VK_TAB):
                    self._clear_deferred_prefix()
                    return False
                text = self._scans_to_layout(task.scans, target_layout)
                if task.scans:
                    if source_layout == LANG_ENGLISH:
                        source = scans_to_eng(task.scans).lower()
                        source_is_valid = self.dict_loader.contains_en(source)
                    else:
                        source = scans_to_ukr(task.scans).lower()
                        source_is_valid = self.dict_loader.contains_uk(source)
                    # A valid word in the current layout resolves the earlier
                    # ambiguity in favour of that layout.  Do not retain it,
                    # or a much later foreign/proper name could convert the
                    # entire correct sentence as one pending batch.
                    if source_is_valid:
                        self._clear_deferred_prefix()
                        return False
                    self._deferred_has_source_mismatch = True
                self._deferred_prefix.append(
                    (
                        len(task.scans),
                        text,
                        target_layout,
                        task.sep_vk,
                        task.sep_shifted,
                        self._scans_to_layout(task.scans, task.layout),
                        task.sep_text,
                        self._sep_payload_text(
                            task.sep_vk, task.sep_shifted, source_layout, target_layout
                        ),
                    )
                )
                # Bound both retained text and eventual backspace range.
                if len(self._deferred_prefix) > 64:
                    self._clear_deferred_prefix()
                return True

            self._clear_deferred_prefix()
            return False

        if converted is not None or not task.scans or task.sep_vk in (VK_RETURN, VK_TAB):
            return False
        if not self.dict_loader.dicts_loaded:
            return False

        if task.layout == LANG_ENGLISH:
            source = scans_to_eng(task.scans).lower()
            alternative = scans_to_ukr(task.scans).lower()
            if source in self.learning.block_en:
                return False
            ambiguous = self.dict_loader.contains_en(source) and self.dict_loader.contains_uk(
                alternative
            )
            target_layout = LANG_UKRAINIAN
        elif task.layout == LANG_UKRAINIAN:
            source = scans_to_ukr(task.scans).lower()
            alternative = scans_to_eng(task.scans).lower()
            if source in self.learning.block_uk:
                return False
            ambiguous = self.dict_loader.contains_uk(source) and self.dict_loader.contains_en(
                alternative
            )
            target_layout = LANG_ENGLISH
        else:
            return False

        if not ambiguous:
            return False

        self._deferred_source_layout = task.layout
        self._deferred_target_layout = target_layout
        self._deferred_prefix.append(
            (
                len(task.scans),
                self._scans_to_layout(task.scans, target_layout),
                target_layout,
                task.sep_vk,
                task.sep_shifted,
                self._scans_to_layout(task.scans, task.layout),
                task.sep_text,
                self._sep_payload_text(
                    task.sep_vk, task.sep_shifted, task.layout, target_layout
                ),
            )
        )
        return True

    def _replace_phrase(self, segments: list[PhraseSegment], strip_len: int, target: int) -> None:
        source = self._last_manual_visible if self._manual_undo_available else None
        self._commit_replace(strip_len, self._segments_text(segments), target, source=source)

    def _learn_from_phrase(
        self, phrase: list[PhraseToken], from_layout: int, to_layout: int
    ) -> None:
        from .conversion import manual_word_learnable, manual_word_text, scans_to_eng

        changed = False
        for tok in phrase:
            if tok[0] != "w" or len(tok[1]) < self.config.min_autocorrect_len:
                continue
            scans = tok[1]
            if from_layout == LANG_UKRAINIAN:
                tgt = scans_to_eng(scans).lower()
            else:
                # Never persist an ambiguous OEM fallback.  Such a result may
                # be punctuation that merely looks like Ukrainian letters, and
                # once learned it would override later, correct conversions.
                if not manual_word_learnable(scans, from_layout, self.dict_loader):
                    continue
                tgt = manual_word_text(
                    scans, from_layout, self.dict_loader, self.learning
                ).lower()
            from .conversion import is_word_text

            if not is_word_text(tgt):
                continue
            if self.learning.learn_valid_word(tgt, to_layout):
                changed = True
        if changed:
            self.learning.save()

    def _undo_autocorrect(self) -> None:
        info = self._last_autocorrect
        if not info:
            return
        (
            orig_scans,
            from_layout,
            to_layout,
            converted,
            sep_vk,
            sep_shifted,
            sep_text,
            payload_sep_text,
        ) = info
        from .conversion import scans_to_eng, scans_to_ukr

        if from_layout == LANG_UKRAINIAN:
            orig_text = scans_to_ukr(orig_scans)
        elif from_layout == LANG_RUSSIAN:
            from .conversion import scans_to_rus

            orig_text = scans_to_rus(orig_scans)
        else:
            orig_text = scans_to_eng(orig_scans)

        suffix = converted + payload_sep_text
        self._commit_replace(
            len(suffix),
            orig_text,
            from_layout,
            (sep_vk, sep_shifted),
            suffix,
            sep_text=sep_text,
        )

        if self.config.learning_enabled:
            self.learning.learn_block_word(orig_text.lower(), from_layout)

        self.clear_autocorrect_undo()


# =============================================================================
# Keyboard Hook
# =============================================================================


class KeyboardHook:
    """
    Low-level keyboard hook (WH_KEYBOARD_LL).
    Runs on dedicated thread; must return quickly.
    """

    def __init__(
        self,
        worker: CorrectionWorker,
        phrase_buffer: PhraseBuffer,
        caret_guard: CaretGuard,
        double_tap: DoubleTapDetector,
        config: Config,
        enabled_flag: threading.Event,
        get_layout_func: Callable[[bool], int],
    ):
        self.worker = worker
        self.phrase_buffer = phrase_buffer
        self.caret_guard = caret_guard
        self.double_tap = double_tap
        self.config = config
        self.enabled_flag = enabled_flag
        self.get_layout = get_layout_func

        self._hook: ctypes.c_void_p | None = None
        self._callback: Any = None
        self._typed_scans: list[Scan] = []
        self._last_hwnd: int | None = None
        self._cached_layout = LANG_ENGLISH
        self._cached_layout_time = 0.0
        self._word_layout: int | None = None
        self._phrase_layout: int | None = None
        self._word_context_unknown = False
        self._restore_layout_on_next_letter = False
        self._shortcut_modifiers_down: set[str] = set()
        self._last_event_time = 0.0
        self._last_event_tick: int | None = None
        self._callback_seen = False
        self._callback_count = 0
        self._install_last_error: int | None = None
        self._install_generation = 0
        self.worker._keyboard_hook = self

    def install(self, hinst: int) -> bool:
        self.worker._commit_thread_id = int(kernel32.GetCurrentThreadId())
        self._callback = HOOKPROC(self._hook_proc)
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._callback, hinst, 0)
        self._install_last_error = None if self._hook is not None else int(kernel32.GetLastError())
        if self._hook is not None:
            self._install_generation += 1
            self._last_event_time = time.monotonic()
            self._last_event_tick = None
            self._callback_seen = False
            self._callback_count = 0
        logging.getLogger("qwasda.hooks").info(
            "Keyboard hook install result",
            extra={
                "registered": self._hook is not None,
                "generation": self._install_generation,
                "win32_error": self._install_last_error,
            },
        )
        return self._hook is not None

    def uninstall(self) -> None:
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None
        self._callback = None

    def is_installed(self) -> bool:
        """Check if hook is installed."""
        return self._hook is not None

    def health_snapshot(self) -> dict[str, object]:
        """Expose registration and callback telemetry for diagnostics."""
        return {
            "registered": self.is_installed(),
            "generation": self._install_generation,
            "last_event_tick": self._last_event_tick,
            "callback_seen": self._callback_seen,
            "callback_count": self._callback_count,
            "install_last_error": self._install_last_error,
            "last_event_monotonic": self._last_event_time if self._callback_seen else None,
            "last_event_age": (
                round(time.monotonic() - self._last_event_time, 1)
                if self._callback_seen and self._last_event_time
                else None
            ),
        }

    def clear_typed_scans(self) -> None:
        """Discard the partial word when the caret moves outside this hook."""
        self._typed_scans.clear()
        self._word_layout = None
        self._restore_layout_on_next_letter = False
        self._word_context_unknown = False

    def reset_runtime_state(self) -> None:
        """Clear state that can straddle a suspend/resume boundary."""
        self.clear_typed_scans()
        self._last_hwnd = None
        self._shortcut_modifiers_down.clear()
        self.double_tap.on_other_key()

    def _restore_partial_word_layout(self) -> None:
        """Keep an edited word in the layout captured by its first letter.

        A background correction can finish between physical key events and
        leave its target layout active.  If that happens while Backspace is
        editing the current word, the unchanged prefix and the newly typed
        suffix would otherwise be produced in different layouts.
        """
        if not self._typed_scans or self._word_layout is None:
            return
        if self.get_layout(True) != self._word_layout:
            set_foreground_layout(self._word_layout)

    def _enqueue_auto(
        self,
        scans: list[Scan],
        layout: int,
        sep_vk: int,
        sep_shifted: bool,
        require_boundary: bool = False,
    ) -> None:
        """Queue a boundary check without blocking the low-level callback."""
        current_seq = getattr(self.worker, "_input_seq", None)
        if isinstance(current_seq, int):
            seq = current_seq
        else:
            get_seq = getattr(self.worker, "get_seq", None)
            seq = get_seq() if callable(get_seq) else 0
        context = get_input_context(True, allow_accessibility=False)
        source = self.worker._scans_to_layout(scans, layout)
        snapshot_current = (context is not None and context.text is not None
                            and context.start is not None and context.start == context.end)
        if snapshot_current and isinstance(source, str):
            snapshot_current = context.text[:context.end].endswith(source)
        caret = context.end if snapshot_current else None
        require_boundary = require_boundary or not snapshot_current
        # The separator character is produced by the layout that types it, so
        # resolve it from the foreground layout instead of the English vk table.
        sep_text = self.worker._separator_text(sep_vk, sep_shifted, self.get_layout(True) or layout)
        if caret is not None and sep_vk:
            caret += 1
        self.worker.enqueue(
            CorrectionTask(
                scans=scans,
                layout=layout,
                sep_vk=sep_vk,
                sep_shifted=sep_shifted,
                seq=seq,
                is_manual=False,
                input_reserved=False,
                context=context,
                history=self.worker._segments_text(
                    self.worker._render_phrase(self.phrase_buffer.copy(), layout)
                )
                + sep_text,
                generation=self.worker._context_generation,
                caret=caret,
                require_boundary=require_boundary,
                sep_text=sep_text,
            )
        )

    def manual_task(self) -> CorrectionTask:
        layout = self._phrase_layout or self.get_layout(True)
        phrase = self.phrase_buffer.copy()
        context = get_input_context(True, allow_accessibility=False)
        return CorrectionTask([], layout, 0, False, self.worker.get_seq(), is_manual=True,
                              phrase=phrase, context=context,
                              history=self.worker._segments_text(self.worker._render_phrase(phrase, layout)),
                              generation=self.worker._context_generation,
                              caret=context.end if context is not None else None)

    def _hook_proc(self, nCode: int, wParam: int, lParam: int) -> int:
        if nCode < 0:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        is_down = wParam in DOWN_MSGS
        is_up = wParam in UP_MSGS
        if not (is_down or is_up):
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        flags = kb.flags
        vk = kb.vkCode
        sc = kb.scanCode
        self._last_event_tick = int(kb.time)
        self._callback_seen = True
        self._callback_count += 1
        self._last_event_time = time.monotonic()

        # Ignore injected events (our own SendInput)
        if flags & LLKHF_INJECTED:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        modifier_family = _shortcut_modifier_family(vk)
        if is_down and modifier_family:
            self._shortcut_modifiers_down.add(modifier_family)
        elif is_up and modifier_family:
            self._shortcut_modifiers_down.discard(modifier_family)

        # Key UP handling
        if (
            is_up
            and self.double_tap.is_trigger(vk)
            and self.double_tap.on_trigger_up(time.time(), self.config.double_tap_window, vk)
            and self.enabled_flag.is_set()
        ):
            self.worker.enqueue(self.manual_task())
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        if is_up:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Key DOWN - real input
        self.worker.increment_seq()

        # Window change detection
        if self._foreground_changed():
            self._typed_scans.clear()
            self._word_layout = None
            self.worker.clear_pending()
            self.worker.clear_autocorrect_undo()
            self.phrase_buffer.clear()
            self._phrase_layout = None
            self.caret_guard.on_focus_change()

        # Trigger key (Ctrl) down
        if self.double_tap.is_trigger(vk):
            self.double_tap.on_trigger_down(vk)
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Any other key dirties the tap
        self.double_tap.on_other_key()

        # Real typing clears undo availability
        self.worker.clear_autocorrect_undo()

        # Modifiers only - don't process
        if vk in MODIFIER_VKS:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Other modifiers down (Ctrl/Alt/Win) - hotkey, don't process
        if self._shortcut_modifiers_down:
            is_layout_switch_hotkey = vk == VK_SPACE and "win" in self._shortcut_modifiers_down
            self._typed_scans.clear()
            self._word_layout = None
            self.phrase_buffer.clear()
            self._phrase_layout = None
            if not is_layout_switch_hotkey:
                self.worker.clear_pending()
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        if not self.enabled_flag.is_set():
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Backspace
        if vk == VK_BACK:
            if not self._typed_scans:
                # Backspace crossed a boundary; the remaining token may be
                # only the tail of an existing word, in a different layout.
                self.phrase_buffer.clear()
                self._phrase_layout = None
                self.caret_guard.on_nav()
            if self._typed_scans:
                self._typed_scans.pop()
            self.phrase_buffer.backspace()
            self.worker.clear_pending()
            if not self._typed_scans:
                self._word_layout = None
                self._restore_layout_on_next_letter = False
            else:
                self._restore_layout_on_next_letter = True
                self._restore_partial_word_layout()
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Navigation keys - clear buffers, set caret guard
        if vk in NAV_CLEAR_VKS:
            self._typed_scans.clear()
            self._word_layout = None
            self.phrase_buffer.clear()
            self.worker.clear_pending()
            self.caret_guard.on_nav()
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Word break (Space, Enter, Tab)
        if vk in WORD_BREAK_VKS:
            suppressed = self.caret_guard.on_word_break()

            if vk in (VK_RETURN, VK_TAB):
                # Enter and Tab perform target-specific actions: newline,
                # send message, confirm a dialog, close a menu or move focus.
                # A character inserted later is not equivalent, and replaying
                # the physical key after the correction would reorder events
                # and may hit a different window.  Let the real key act now
                # and skip autocorrection for this boundary instead.
                self.worker.clear_pending()
                self.phrase_buffer.clear()
                self._typed_scans.clear()
                self._word_layout = None
                return _call_next_hook(self._hook, nCode, wParam, lParam)

            check_unknown = self._word_context_unknown
            if self.config.auto_correct_enabled and (not suppressed or check_unknown):
                scans = list(self._typed_scans)
                layout = self._word_layout or self.get_layout(True)
                self._enqueue_auto(
                    scans, layout, vk, False,
                    require_boundary=self._word_context_unknown)
            self.phrase_buffer.add_sep(vk)
            self._typed_scans.clear()
            self._word_layout = None
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Letter keys (by scan code)
        if sc in LETTER_SCANS:
            if (self._typed_scans and not self._restore_layout_on_next_letter
                    and self.get_layout(True) != self._word_layout):
                # A physical layout switch inside a word creates a fragment
                # with different provenance; never reinterpret the old prefix.
                self.clear_typed_scans()
                self.phrase_buffer.clear()
                self.worker.clear_pending()
                self.caret_guard.on_nav()
            if not self._typed_scans:
                self._word_layout = self.get_layout(True)
                context = get_input_context(True, allow_accessibility=False)
                self._word_context_unknown = context is None or context.text is None
                if (context is not None and context.text is not None
                        and context.start is not None and context.start == context.end):
                    pos = context.start
                    left = context.text[pos - 1:pos] if pos else ""
                    right = context.text[pos:pos + 1]
                    if not any(ch.isalnum() or ch in "'’_" for ch in left + right):
                        self.caret_guard.on_word_break()
                    else:
                        self.caret_guard.on_nav()
                else:
                    self.caret_guard.on_nav()
                if self._phrase_layout is not None and self._phrase_layout != self._word_layout:
                    self.phrase_buffer.clear()
                    self.worker.clear_pending()
                self._phrase_layout = self._word_layout
                self._restore_layout_on_next_letter = False
            elif self._restore_layout_on_next_letter:
                self._restore_partial_word_layout()
                self._restore_layout_on_next_letter = False
            shifted = bool(user32.GetKeyState(VK_SHIFT) & 0x8000) ^ bool(
                user32.GetKeyState(VK_CAPITAL) & 0x0001
            )
            self._typed_scans.append((sc, shifted))
            if len(self._typed_scans) > 100:
                del self._typed_scans[:-50]
                self.caret_guard.on_nav()
            self.phrase_buffer.add_letter(sc, shifted)
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        # Punctuation / other - word boundary
        term_shifted = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
        from .conversion import is_word_terminator

        if (
            self.config.auto_correct_enabled
            and self._typed_scans
            and is_word_terminator(vk, term_shifted)
            and (not self.caret_guard.on_word_break() or self._word_context_unknown)
        ):
            scans = list(self._typed_scans)
            layout = self._word_layout or self.get_layout(True)
            self._enqueue_auto(scans, layout, vk, term_shifted,
                               require_boundary=self._word_context_unknown)
        else:
            self.caret_guard.on_word_break()

        self._typed_scans.clear()
        self._word_layout = None
        if is_word_terminator(vk, term_shifted):
            self.phrase_buffer.add_sep(vk, term_shifted)
        else:
            self.phrase_buffer.clear()
            self.worker.clear_pending()
        return _call_next_hook(self._hook, nCode, wParam, lParam)

    def _foreground_changed(self) -> bool:
        hwnd = user32.GetForegroundWindow()
        if hwnd != self._last_hwnd:
            self._last_hwnd = hwnd
            return True
        return False


# =============================================================================
# Mouse Hook
# =============================================================================


class MouseHook:
    """Low-level mouse hook to clear buffers on click."""

    def __init__(
        self,
        phrase_buffer: PhraseBuffer,
        worker: CorrectionWorker,
        keyboard_hook: KeyboardHook,
        caret_guard: CaretGuard,
    ):
        self.phrase_buffer = phrase_buffer
        self.worker = worker
        self.keyboard_hook = keyboard_hook
        self.caret_guard = caret_guard
        self._hook: ctypes.c_void_p | None = None
        self._callback: Any = None
        self._install_generation = 0
        self._last_event_time = 0.0
        self._last_event_tick: int | None = None
        self._callback_seen = False
        self._callback_count = 0
        self._install_last_error: int | None = None

    def install(self, hinst: int) -> bool:
        self._callback = HOOKPROC(self._hook_proc)
        self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._callback, hinst, 0)
        self._install_last_error = None if self._hook is not None else int(kernel32.GetLastError())
        if self._hook is not None:
            self._install_generation += 1
            self._last_event_time = time.monotonic()
            self._last_event_tick = None
            self._callback_seen = False
            self._callback_count = 0
        logging.getLogger("qwasda.hooks").info(
            "Mouse hook install result",
            extra={
                "registered": self._hook is not None,
                "generation": self._install_generation,
                "win32_error": self._install_last_error,
            },
        )
        return self._hook is not None

    def uninstall(self) -> None:
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None
        self._callback = None

    def is_installed(self) -> bool:
        """Check if hook is installed."""
        return self._hook is not None

    def health_snapshot(self) -> dict[str, object]:
        """Expose registration and callback telemetry for diagnostics."""
        return {
            "registered": self.is_installed(),
            "generation": self._install_generation,
            "last_event_tick": self._last_event_tick,
            "callback_seen": self._callback_seen,
            "callback_count": self._callback_count,
            "install_last_error": self._install_last_error,
            "last_event_monotonic": self._last_event_time if self._callback_seen else None,
            "last_event_age": (
                round(time.monotonic() - self._last_event_time, 1)
                if self._callback_seen and self._last_event_time
                else None
            ),
        }

    def _hook_proc(self, nCode: int, wParam: int, lParam: int) -> int:
        if nCode < 0:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
        self._last_event_tick = int(ms.time)
        self._callback_seen = True
        self._callback_count += 1
        self._last_event_time = time.monotonic()
        if wParam not in MOUSE_DOWN_MSGS:
            return _call_next_hook(self._hook, nCode, wParam, lParam)
        if ms.flags & LLMHF_INJECTED:
            return _call_next_hook(self._hook, nCode, wParam, lParam)

        self._reset_input_context()
        return _call_next_hook(self._hook, nCode, wParam, lParam)

    def _reset_input_context(self) -> None:
        """Invalidate buffered text after a real click moves the caret."""
        self.worker.increment_seq()
        self.keyboard_hook.clear_typed_scans()
        self.phrase_buffer.clear()
        self.worker.clear_pending()
        self.worker.clear_autocorrect_undo()
        # The destination may be an existing word. The next letter can release
        # suppression only if the editor confirms a genuine word boundary.
        self.keyboard_hook._phrase_layout = None
        self.caret_guard.on_nav()
