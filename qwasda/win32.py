"""
Win32 constants, structures, and low-level helpers for Qwasda.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from .uia_context import read_accessible_text

# =============================================================================
# Virtual Key Codes
# =============================================================================
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21  # Page Up
VK_NEXT = 0x22  # Page Down
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_DELETE = 0x2E
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5

# Language IDs
LANG_ENGLISH = 0x0409
LANG_UKRAINIAN = 0x0422
LANG_RUSSIAN = 0x0419

# Hook constants
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_POWERBROADCAST = 0x0218
WM_APP = 0x8000
WM_APP_REARM_HOOKS = WM_APP + 0x51
WM_APP_COMMIT_CORRECTION = WM_APP + 0x52
WM_INPUTLANGCHANGEREQUEST = 0x0050

WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_XBUTTONDOWN = 0x020B

DOWN_MSGS = frozenset({WM_KEYDOWN, WM_SYSKEYDOWN})
UP_MSGS = frozenset({WM_KEYUP, WM_SYSKEYUP})
MOUSE_DOWN_MSGS = frozenset({WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN})

# LLKHF_INJECTED flag (bit 4) - event was injected via SendInput
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01

KLF_ACTIVATE = 0x00000001
ERROR_ALREADY_EXISTS = 183

# Power notification values (RegisterSuspendResumeNotification).
DEVICE_NOTIFY_CALLBACK = 0x00000002
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012

# Modifier key sets
CTRL_VKS = frozenset({VK_CONTROL, VK_LCONTROL, VK_RCONTROL})
SHIFT_VKS = frozenset({VK_SHIFT, VK_LSHIFT, VK_RSHIFT})
ALT_VKS = frozenset({VK_MENU, VK_LMENU, VK_RMENU})
WIN_VKS = frozenset({VK_LWIN, VK_RWIN})
MODIFIER_VKS = frozenset(
    {
        VK_SHIFT,
        VK_CONTROL,
        VK_MENU,
        VK_CAPITAL,
        VK_LSHIFT,
        VK_RSHIFT,
        VK_LCONTROL,
        VK_RCONTROL,
        VK_LMENU,
        VK_RMENU,
        VK_LWIN,
        VK_RWIN,
    }
)

# Word break keys (Space, Enter, Tab)
WORD_BREAK_VKS = frozenset({VK_SPACE, VK_RETURN, VK_TAB})

# Navigation keys that clear buffers
NAV_CLEAR_VKS = frozenset(
    {
        VK_LEFT,
        VK_UP,
        VK_RIGHT,
        VK_DOWN,
        VK_ESCAPE,
        VK_HOME,
        VK_END,
        VK_PRIOR,
        VK_NEXT,
        VK_DELETE,
    }
)

# OEM punctuation keys that act as word terminators
OEM_PUNCT_VKS = frozenset(
    {
        0xBA,  # ; :
        0xBB,  # = +
        0xBC,  # , <
        0xBD,  # - _
        0xBE,  # . >
        0xBF,  # / ?
        0xC0,  # ` ~
        0xDB,  # [ {
        0xDC,  # \ |
        0xDD,  # ] }
        0xDE,  # ' "
    }
)

# =============================================================================
# Win32 Structures
# =============================================================================


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]


# Verify INPUT size (40 bytes on x64, 28 on x86)
if ctypes.sizeof(INPUT) not in (28, 40):
    raise RuntimeError(f"INPUT struct size mismatch: {ctypes.sizeof(INPUT)} bytes")


# =============================================================================
# Win32 Function Bindings
# =============================================================================

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# LRESULT is a signed pointer-sized value (LONG_PTR), not C ``long``.
# Using c_long here truncates hook return values in 64-bit builds and can
# corrupt the low-level hook chain with a native access violation.
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]

user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]

user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetKeyboardLayout.restype = wintypes.HKL
user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]

user32.LoadKeyboardLayoutW.restype = wintypes.HKL
user32.LoadKeyboardLayoutW.argtypes = [wintypes.LPCWSTR, wintypes.UINT]

user32.PostMessageW.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

user32.PostThreadMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]

user32.SendInput.restype = wintypes.UINT
user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]

user32.GetKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes = [ctypes.c_int]

user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]

user32.AttachThreadInput.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]

user32.ActivateKeyboardLayout.restype = wintypes.HKL
user32.ActivateKeyboardLayout.argtypes = [wintypes.HKL, wintypes.UINT]

user32.GetClassNameW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

user32.GetGUIThreadInfo.restype = wintypes.BOOL
user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.c_void_p]

user32.SendMessageTimeoutW.restype = LRESULT
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]

user32.GetKeyboardLayoutList.restype = ctypes.c_int
user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.c_void_p]
user32.GetLastInputInfo.restype = wintypes.BOOL
user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]

kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.ReleaseMutex.restype = wintypes.BOOL
kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetLastError.restype = wintypes.DWORD
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

user32.RegisterHotKey.restype = wintypes.BOOL
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]

# Power callbacks are delivered on a system worker thread.  The callback
# must therefore only signal the application's message thread; it must never
# manipulate hooks directly.
_POWER_CALLBACK = ctypes.WINFUNCTYPE(
    wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p
)
user32.RegisterSuspendResumeNotification.restype = ctypes.c_void_p
user32.RegisterSuspendResumeNotification.argtypes = [ctypes.c_void_p, wintypes.DWORD]
user32.UnregisterSuspendResumeNotification.restype = wintypes.BOOL
user32.UnregisterSuspendResumeNotification.argtypes = [ctypes.c_void_p]


class SuspendResumeRegistration:
    """Keep the callback and subscription alive until explicit cleanup."""

    def __init__(self, callback: Callable[[int], None]):
        # Callable is imported lazily to keep this low-level module lightweight.
        self._callback_fn = _POWER_CALLBACK(self._dispatch)
        self._callback = callback
        self._params = _DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS(
            self._callback_fn, None
        )
        self.handle = user32.RegisterSuspendResumeNotification(
            ctypes.byref(self._params), DEVICE_NOTIFY_CALLBACK
        )

    def _dispatch(self, _context: object, event_type: int, _setting: object) -> int:
        try:
            self._callback(int(event_type))
        except Exception:
            # Never let an exception escape a ctypes callback into Windows.
            return 0
        return 0

    def close(self) -> None:
        if self.handle:
            user32.UnregisterSuspendResumeNotification(self.handle)
            self.handle = None
        self._callback = lambda _event: None
        self._callback_fn = None


class _DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS(ctypes.Structure):
    _fields_ = [("Callback", _POWER_CALLBACK), ("Context", ctypes.c_void_p)]


# =============================================================================
# Low-level Helpers
# =============================================================================

_seen_hkl: dict[int, int] = {}  # lang_id -> last used full HKL
_hkl_fallback: dict[int, int] = {}  # lang_id -> fallback HKL from installed list


def pick_installed_hkl(lang_id: int) -> int:
    """
    Get HKL of already-installed layout for language WITHOUT calling
    LoadKeyboardLayoutW (which would add a duplicate layout).
    Prefers non-default sublayout (e.g., "Ukrainian (Enhanced)") over default.
    """
    n = user32.GetKeyboardLayoutList(0, None)
    best = 0
    if n > 0:
        arr = (ctypes.c_void_p * n)()
        user32.GetKeyboardLayoutList(n, arr)
        for h in arr:
            if h and (h & 0xFFFF) == lang_id:
                if best == 0:
                    best = h
                if ((h >> 16) & 0xFFFF) != lang_id:  # non-default sublayout
                    return int(h)
    if best:
        return int(best)
    # Fallback: load default layout
    return int(user32.LoadKeyboardLayoutW(f"{lang_id:08x}", KLF_ACTIVATE))


def hkl_for(lang_id: int) -> int:
    """Get full HKL for layout switching, preferring user's active one."""
    h = _seen_hkl.get(lang_id)
    if h:
        return h
    h = _hkl_fallback.get(lang_id)
    if h is None:
        h = pick_installed_hkl(lang_id)
        _hkl_fallback[lang_id] = h
    return h


def fg_class(hwnd: wintypes.HWND) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def get_foreground_layout() -> int:
    """
    Get keyboard layout of the window that actually receives keystrokes.
    Uses GetGUIThreadInfo to find focused control's thread.
    """
    hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(hwnd, None)

    target_tid = fg_tid
    gui = GUITHREADINFO()
    gui.cbSize = ctypes.sizeof(GUITHREADINFO)
    if user32.GetGUIThreadInfo(fg_tid, ctypes.byref(gui)) and gui.hwndFocus:
        ft = user32.GetWindowThreadProcessId(gui.hwndFocus, None)
        if ft:
            target_tid = ft

    hkl = user32.GetKeyboardLayout(target_tid)
    lang = hkl & 0xFFFF
    if hkl:
        _seen_hkl[lang] = hkl
    return int(lang)


def get_last_input_tick() -> int | None:
    """Return the last user-input tick for the current interactive session."""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    return int(info.dwTime)


@dataclass(frozen=True)
class InputContext:
    foreground: int
    focus: int
    text: str | None = None
    start: int | None = None
    end: int | None = None
    element_id: tuple[int, ...] | None = None

    @property
    def identity(self) -> tuple[int, int]:
        return self.foreground, self.focus


def get_input_context(read_text: bool = False, *, allow_accessibility: bool = True) -> InputContext | None:
    """Read focus identity and, for native Edit controls, text and selection.

    Unknown controls never masquerade as empty fields. Bounded synchronous
    messages avoid hanging the hook on an unresponsive application.
    """
    hwnd = user32.GetForegroundWindow()
    gui = GUITHREADINFO()
    gui.cbSize = ctypes.sizeof(gui)
    tid = user32.GetWindowThreadProcessId(hwnd, None)
    if not hwnd or not user32.GetGUIThreadInfo(tid, ctypes.byref(gui)) or not gui.hwndFocus:
        return None
    focus = gui.hwndFocus
    context = InputContext(int(hwnd), int(focus))
    name = fg_class(focus).lower()
    if not read_text:
        return context
    if not (name == "edit" or name.startswith("richedit")):
        return _accessible_input_context(context) if allow_accessibility else context
    # Password controls must never contribute text to the conversion history.
    if user32.GetWindowLongW(focus, -16) & 0x20:  # GWL_STYLE / ES_PASSWORD
        return context

    def message(msg: int, wp: int = 0, lp: int = 0) -> int | None:
        result = ctypes.c_size_t()
        if not user32.SendMessageTimeoutW(focus, msg, wp, lp, 0x0002, 10, ctypes.byref(result)):
            return None
        return result.value

    length = message(0x000E)  # WM_GETTEXTLENGTH
    if length is None or length > 65536:
        return _accessible_input_context(context) if allow_accessibility else context
    buf = ctypes.create_unicode_buffer(length + 1)
    count = message(0x000D, length + 1, ctypes.addressof(buf))  # WM_GETTEXT
    start, end = wintypes.DWORD(), wintypes.DWORD()
    selection = message(0x00B0, ctypes.addressof(start), ctypes.addressof(end))  # EM_GETSEL
    if count != length or selection is None or max(start.value, end.value) > length:
        return _accessible_input_context(context) if allow_accessibility else context
    # Edit offsets count UTF-16 units, whereas Python indexes code points.
    raw = buf.value.encode("utf-16-le")
    a = len(raw[:start.value * 2].decode("utf-16-le", errors="surrogatepass"))
    b = len(raw[:end.value * 2].decode("utf-16-le", errors="surrogatepass"))
    return InputContext(int(hwnd), int(focus), buf.value, a, b)


def _accessible_input_context(context: InputContext) -> InputContext:
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId(context.foreground, ctypes.byref(process_id))
    if not process_id.value:
        return context
    snapshot = read_accessible_text(process_id.value)
    current = get_input_context()
    if snapshot is None or current is None or current.identity != context.identity:
        return context
    return InputContext(context.foreground, context.focus, snapshot.text,
                        snapshot.start, snapshot.end, snapshot.element_id)


def set_foreground_layout(lang_id: int) -> None:
    """
    Switch active window's keyboard layout using two methods:
    1. WM_INPUTLANGCHANGEREQUEST (classic Win32)
    2. AttachThreadInput + ActivateKeyboardLayout (Chrome, Electron, UWP)
    """
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return

    hkl = hkl_for(lang_id)

    # Method 1
    user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, hkl)

    # Method 2
    fg_tid = user32.GetWindowThreadProcessId(hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = user32.AttachThreadInput(cur_tid, fg_tid, True)
    try:
        user32.ActivateKeyboardLayout(hkl, KLF_ACTIVATE)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def any_modifier_down() -> bool:
    """Check if Ctrl, Alt, or Win is currently pressed."""
    for vk in (VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN):
        if user32.GetKeyState(vk) & 0x8000:
            return True
    return False


def make_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = 1  # INPUT_KEYBOARD
    inp.union.ki.wVk = vk
    inp.union.ki.wScan = scan
    inp.union.ki.dwFlags = flags
    inp.union.ki.time = 0
    inp.union.ki.dwExtraInfo = None
    return inp


def send_backspaces(n: int) -> None:
    if n <= 0:
        return
    evts = []
    for _ in range(n):
        evts.append(make_key_input(vk=VK_BACK, flags=0))
        evts.append(make_key_input(vk=VK_BACK, flags=2))  # KEYUP
    arr = (INPUT * len(evts))(*evts)
    user32.SendInput(len(evts), ctypes.byref(arr), ctypes.sizeof(INPUT))


def send_key(vk: int) -> None:
    arr = (INPUT * 2)(make_key_input(vk=vk, flags=0), make_key_input(vk=vk, flags=2))
    user32.SendInput(2, ctypes.byref(arr), ctypes.sizeof(INPUT))


def send_key_shifted(vk: int, shifted: bool) -> None:
    """Send key with optional Shift (for punctuation)."""
    evts = []
    if shifted:
        evts.append(make_key_input(vk=VK_SHIFT, flags=0))
    evts.append(make_key_input(vk=vk, flags=0))
    evts.append(make_key_input(vk=vk, flags=2))
    if shifted:
        evts.append(make_key_input(vk=VK_SHIFT, flags=2))
    arr = (INPUT * len(evts))(*evts)
    user32.SendInput(len(evts), ctypes.byref(arr), ctypes.sizeof(INPUT))


def send_unicode_string(text: str) -> None:
    if not text:
        return
    evts = []
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            continue
        evts.append(make_key_input(scan=code, flags=0x0004))  # UNICODE down
        evts.append(make_key_input(scan=code, flags=0x0004 | 0x0002))  # UNICODE up
    arr = (INPUT * len(evts))(*evts)
    user32.SendInput(len(evts), ctypes.byref(arr), ctypes.sizeof(INPUT))


def send_replacement(strip_len: int, text: str, separator: tuple[int, bool] = (0, False)) -> None:
    """Delete and insert in one SendInput array, without interleaved user input."""
    evts = []
    for _ in range(strip_len):
        evts.extend((make_key_input(vk=VK_BACK), make_key_input(vk=VK_BACK, flags=2)))
    encoded = text.encode("utf-16-le")
    for offset in range(0, len(encoded), 2):
        code = int.from_bytes(encoded[offset:offset + 2], "little")
        evts.extend((make_key_input(scan=code, flags=4), make_key_input(scan=code, flags=6)))
    vk, shifted = separator
    if vk:
        if shifted:
            evts.append(make_key_input(vk=VK_SHIFT))
        evts.extend((make_key_input(vk=vk), make_key_input(vk=vk, flags=2)))
        if shifted:
            evts.append(make_key_input(vk=VK_SHIFT, flags=2))
    if evts:
        arr = (INPUT * len(evts))(*evts)
        sent = user32.SendInput(len(evts), ctypes.byref(arr), ctypes.sizeof(INPUT))
        if sent != len(evts):
            raise OSError("SendInput did not insert the complete replacement")
