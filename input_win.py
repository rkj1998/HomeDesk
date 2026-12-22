"""Win32 SendInput & clipboard injection helpers for HomeDesk."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from typing import Any, Callable

logger = logging.getLogger("homedesk.input")

# ---------------------------------------------------------------------------
# DPI awareness (per-monitor v2 with legacy fallback)
# ---------------------------------------------------------------------------

def enable_dpi_awareness() -> bool:
    """Enable per-monitor DPI awareness so coordinates match physical pixels."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
    except Exception:
        return False

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_int
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except (AttributeError, OSError):
        pass

    try:
        user32.SetProcessDPIAware.restype = ctypes.c_int
        return bool(user32.SetProcessDPIAware())
    except (AttributeError, OSError):
        return False


enable_dpi_awareness()

# ---------------------------------------------------------------------------
# Win32 constants & ctypes structs
# ---------------------------------------------------------------------------

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

# Pointer-sized unsigned int (8 bytes on 64-bit Windows, 4 bytes on 32-bit).
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("u", _INPUT_UNION),
    ]


# ---------------------------------------------------------------------------
# Browser KeyboardEvent.code -> Windows Set-1 hardware scancode
# Value tuple: (scancode, is_extended_0xE0)
# ---------------------------------------------------------------------------

CODE_TO_SCANCODE: dict[str, tuple[int, bool]] = {
    # Letters
    "KeyA": (0x1E, False),
    "KeyB": (0x30, False),
    "KeyC": (0x2E, False),
    "KeyD": (0x20, False),
    "KeyE": (0x12, False),
    "KeyF": (0x21, False),
    "KeyG": (0x22, False),
    "KeyH": (0x23, False),
    "KeyI": (0x17, False),
    "KeyJ": (0x24, False),
    "KeyK": (0x25, False),
    "KeyL": (0x26, False),
    "KeyM": (0x32, False),
    "KeyN": (0x31, False),
    "KeyO": (0x18, False),
    "KeyP": (0x19, False),
    "KeyQ": (0x10, False),
    "KeyR": (0x13, False),
    "KeyS": (0x1F, False),
    "KeyT": (0x14, False),
    "KeyU": (0x16, False),
    "KeyV": (0x2F, False),
    "KeyW": (0x11, False),
    "KeyX": (0x2D, False),
    "KeyY": (0x15, False),
    "KeyZ": (0x2C, False),
    # Top-row digits
    "Digit1": (0x02, False),
    "Digit2": (0x03, False),
    "Digit3": (0x04, False),
    "Digit4": (0x05, False),
    "Digit5": (0x06, False),
    "Digit6": (0x07, False),
    "Digit7": (0x08, False),
    "Digit8": (0x09, False),
    "Digit9": (0x0A, False),
    "Digit0": (0x0B, False),
    # Function keys
    "F1": (0x3B, False),
    "F2": (0x3C, False),
    "F3": (0x3D, False),
    "F4": (0x3E, False),
    "F5": (0x3F, False),
    "F6": (0x40, False),
    "F7": (0x41, False),
    "F8": (0x42, False),
    "F9": (0x43, False),
    "F10": (0x44, False),
    "F11": (0x57, False),
    "F12": (0x58, False),
    # Modifiers
    "ShiftLeft": (0x2A, False),
    "ShiftRight": (0x36, False),
    "ControlLeft": (0x1D, False),
    "ControlRight": (0x1D, True),
    "AltLeft": (0x38, False),
    "AltRight": (0x38, True),
    "MetaLeft": (0x5B, True),
    "MetaRight": (0x5C, True),
    "ContextMenu": (0x5D, True),
    # Navigation
    "ArrowUp": (0x48, True),
    "ArrowDown": (0x50, True),
    "ArrowLeft": (0x4B, True),
    "ArrowRight": (0x4D, True),
    "Home": (0x47, True),
    "End": (0x4F, True),
    "PageUp": (0x49, True),
    "PageDown": (0x51, True),
    "Insert": (0x52, True),
    "Delete": (0x53, True),
    # Control / whitespace
    "Enter": (0x1C, False),
    "Escape": (0x01, False),
    "Backspace": (0x0E, False),
    "Tab": (0x0F, False),
    "Space": (0x39, False),
    "CapsLock": (0x3A, False),
    "ScrollLock": (0x46, False),
    "PrintScreen": (0x37, True),
    # Punctuation
    "Minus": (0x0C, False),
    "Equal": (0x0D, False),
    "BracketLeft": (0x1A, False),
    "BracketRight": (0x1B, False),
    "Backslash": (0x2B, False),
    "Semicolon": (0x27, False),
    "Quote": (0x28, False),
    "Backquote": (0x29, False),
    "Comma": (0x33, False),
    "Period": (0x34, False),
    "Slash": (0x35, False),
    "IntlBackslash": (0x56, False),
    # Numpad
    "NumLock": (0x45, False),
    "NumpadDivide": (0x35, True),
    "NumpadMultiply": (0x37, False),
    "NumpadSubtract": (0x4A, False),
    "NumpadAdd": (0x4E, False),
    "NumpadEnter": (0x1C, True),
    "NumpadDecimal": (0x53, False),
    "Numpad0": (0x52, False),
    "Numpad1": (0x4F, False),
    "Numpad2": (0x50, False),
    "Numpad3": (0x51, False),
    "Numpad4": (0x4B, False),
    "Numpad5": (0x4C, False),
    "Numpad6": (0x4D, False),
    "Numpad7": (0x47, False),
    "Numpad8": (0x48, False),
    "Numpad9": (0x49, False),
}

_BUTTON_FLAGS: dict[int, tuple[int, int]] = {
    0: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    1: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    2: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
}

_BUTTON_NAMES: dict[str, int] = {
    "left": 0,
    "middle": 1,
    "right": 2,
}

MODIFIER_CODES: tuple[str, ...] = (
    "ShiftLeft",
    "ShiftRight",
    "ControlLeft",
    "ControlRight",
    "AltLeft",
    "AltRight",
    "MetaLeft",
    "MetaRight",
)


def _default_send_input() -> Callable[[int, Any, int], int]:
    """Return ctypes.windll.user32.SendInput on Windows, else a no-op stub."""
    if sys.platform == "win32":
        try:
            send_input = ctypes.windll.user32.SendInput
            send_input.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
            send_input.restype = ctypes.c_uint
            return send_input
        except Exception as exc:
            logger.warning("Failed to bind user32.SendInput: %s", exc)

    def _noop_send_input(count: int, _inputs: Any, _size: int) -> int:
        logger.debug("Ignoring %d input event(s) (SendInput unavailable)", count)
        return 0

    return _noop_send_input


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def _signed_dword(value: int) -> int:
    return value & 0xFFFFFFFF


def _configure_clipboard_apis() -> tuple[Any, Any]:
    """Configure argtypes/restype for Win32 clipboard & global memory APIs."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    return user32, kernel32


class WinInputInjector:
    """Inject mouse, keyboard, text, hotkey combos, and clipboard on Windows."""

    def __init__(
        self,
        send_input_fn: Callable[[int, Any, int], int] | None = None,
    ) -> None:
        self._send_input_fn = send_input_fn if send_input_fn is not None else _default_send_input()
        self._state_lock = threading.Lock()
        self._pressed_keys: set[str] = set()
        self._pressed_buttons: set[int] = set()

    def _send(self, inputs: list[INPUT]) -> int:
        if not inputs:
            return 0
        array_type = INPUT * len(inputs)
        arr = array_type(*inputs)
        return int(self._send_input_fn(len(inputs), arr, ctypes.sizeof(INPUT)))

    def move_mouse(self, nx: float, ny: float) -> int:
        """Move cursor to normalized [0.0, 1.0] coordinates on the virtual desktop."""
        cx = round(_clamp01(nx) * 65535)
        cy = round(_clamp01(ny) * 65535)
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(
            dx=cx,
            dy=cy,
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0,
            dwExtraInfo=0,
        )
        return self._send([inp])

    def mouse_button(self, button: str | int, down: bool) -> int:
        """Send mouse button down/up for left (0), middle (1), or right (2)."""
        if isinstance(button, str):
            btn_idx = _BUTTON_NAMES.get(button.strip().lower())
        else:
            btn_idx = int(button)

        if btn_idx not in _BUTTON_FLAGS:
            logger.debug("Ignoring unsupported mouse button: %r", button)
            return 0

        down_flag, up_flag = _BUTTON_FLAGS[btn_idx]
        with self._state_lock:
            if down:
                self._pressed_buttons.add(btn_idx)
            else:
                self._pressed_buttons.discard(btn_idx)
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=0,
            dwFlags=down_flag if down else up_flag,
            time=0,
            dwExtraInfo=0,
        )
        return self._send([inp])

    def mouse_wheel(self, dx: int | float = 0, dy: int | float = 0) -> int:
        """Send vertical (dy) and horizontal (dx) wheel events in notch units."""
        events: list[INPUT] = []
        v_delta = int(round(float(dy) * WHEEL_DELTA))
        h_delta = int(round(float(dx) * WHEEL_DELTA))

        if v_delta != 0:
            inp_v = INPUT(type=INPUT_MOUSE)
            inp_v.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=_signed_dword(v_delta),
                dwFlags=MOUSEEVENTF_WHEEL,
                time=0,
                dwExtraInfo=0,
            )
            events.append(inp_v)

        if h_delta != 0:
            inp_h = INPUT(type=INPUT_MOUSE)
            inp_h.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=_signed_dword(h_delta),
                dwFlags=MOUSEEVENTF_HWHEEL,
                time=0,
                dwExtraInfo=0,
            )
            events.append(inp_h)

        return self._send(events)

    def _make_key_input(self, code: str, down: bool) -> INPUT | None:
        mapping = CODE_TO_SCANCODE.get(code)
        if mapping is None:
            logger.debug("Unmapped keyboard code: %r", code)
            return None
        scancode, is_extended = mapping
        flags = KEYEVENTF_SCANCODE
        if is_extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        if not down:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.ki = KEYBDINPUT(
            wVk=0,
            wScan=scancode,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        )
        return inp

    def key_event(self, code: str, down: bool) -> int:
        """Send a single key down/up using Windows Set-1 hardware scancodes."""
        with self._state_lock:
            if down:
                if code in MODIFIER_CODES and code in self._pressed_keys:
                    return 0
                if code in CODE_TO_SCANCODE:
                    self._pressed_keys.add(code)
            else:
                self._pressed_keys.discard(code)
        inp = self._make_key_input(code, down)
        if inp is None:
            return 0
        return self._send([inp])

    def release_all(self) -> int:
        """Release all tracked keys/buttons and unconditionally release all modifiers."""
        with self._state_lock:
            pressed_keys = set(self._pressed_keys)
            pressed_buttons = set(self._pressed_buttons)
            self._pressed_keys.clear()
            self._pressed_buttons.clear()

        events: list[INPUT] = []
        # Release non-modifier held keys first, then unconditionally release all modifiers.
        for code in sorted(pressed_keys - set(MODIFIER_CODES)):
            inp = self._make_key_input(code, False)
            if inp is not None:
                events.append(inp)
        for code in MODIFIER_CODES:
            inp = self._make_key_input(code, False)
            if inp is not None:
                events.append(inp)
        for btn_idx in sorted(pressed_buttons):
            flags = _BUTTON_FLAGS.get(btn_idx)
            if flags is not None:
                inp = INPUT(type=INPUT_MOUSE)
                inp.mi = MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=0,
                    dwFlags=flags[1],
                    time=0,
                    dwExtraInfo=0,
                )
                events.append(inp)
        return self._send(events)

    def type_text(self, text: str) -> int:
        """Type Unicode text via KEYEVENTF_UNICODE (soft-keyboard fallback)."""
        if not text:
            return 0
        raw = text.encode("utf-16-le")
        events: list[INPUT] = []
        for idx in range(0, len(raw), 2):
            code_unit = int.from_bytes(raw[idx : idx + 2], byteorder="little")
            down_inp = INPUT(type=INPUT_KEYBOARD)
            down_inp.ki = KEYBDINPUT(
                wVk=0,
                wScan=code_unit,
                dwFlags=KEYEVENTF_UNICODE,
                time=0,
                dwExtraInfo=0,
            )
            up_inp = INPUT(type=INPUT_KEYBOARD)
            up_inp.ki = KEYBDINPUT(
                wVk=0,
                wScan=code_unit,
                dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                time=0,
                dwExtraInfo=0,
            )
            events.append(down_inp)
            events.append(up_inp)
        return self._send(events)

    def send_combo(self, combo: str) -> int:
        """Send a predefined hotkey combination."""
        name = combo.strip().lower()
        if name == "ctrl_alt_del":
            logger.info(
                "Windows restricts non-SYSTEM SendInput for Ctrl+Alt+Del (SAS); "
                "sending Ctrl+Shift+Esc (Task Manager) fallback instead."
            )
            name = "ctrl_shift_esc"

        combos: dict[str, list[str]] = {
            "ctrl_shift_esc": ["ControlLeft", "ShiftLeft", "Escape"],
            "win_l": ["MetaLeft", "KeyL"],
            "alt_tab": ["AltLeft", "Tab"],
        }
        keys = combos.get(name)
        if not keys:
            logger.warning("Unknown hotkey combo: %r", combo)
            return 0

        events: list[INPUT] = []
        for code in keys:
            inp = self._make_key_input(code, True)
            if inp is not None:
                events.append(inp)
        for code in reversed(keys):
            inp = self._make_key_input(code, False)
            if inp is not None:
                events.append(inp)
        return self._send(events)

    def set_clipboard(self, text: str) -> bool:
        """Write Unicode text to the Windows clipboard."""
        if sys.platform != "win32":
            logger.debug("set_clipboard ignored on non-Windows platform")
            return False

        user32, kernel32 = _configure_clipboard_apis()
        encoded = (text + "\0").encode("utf-16-le")
        byte_len = len(encoded)

        if not user32.OpenClipboard(None):
            logger.warning("Failed to open Windows clipboard for write")
            return False

        h_mem = None
        try:
            user32.EmptyClipboard()
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, byte_len)
            if not h_mem:
                logger.warning("GlobalAlloc failed for clipboard (%d bytes)", byte_len)
                return False

            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                logger.warning("GlobalLock failed for clipboard")
                kernel32.GlobalFree(h_mem)
                h_mem = None
                return False

            try:
                ctypes.memmove(ptr, encoded, byte_len)
            finally:
                kernel32.GlobalUnlock(h_mem)

            if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                logger.warning("SetClipboardData failed")
                kernel32.GlobalFree(h_mem)
                h_mem = None
                return False

            # Ownership transferred to the OS on success.
            h_mem = None
            return True
        finally:
            if h_mem is not None:
                kernel32.GlobalFree(h_mem)
            user32.CloseClipboard()

    def get_clipboard(self) -> str:
        """Read Unicode text from the Windows clipboard."""
        if sys.platform != "win32":
            return ""

        user32, kernel32 = _configure_clipboard_apis()
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not user32.OpenClipboard(None):
            logger.warning("Failed to open Windows clipboard for read")
            return ""

        try:
            h_mem = user32.GetClipboardData(CF_UNICODETEXT)
            if not h_mem:
                return ""
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h_mem)
        finally:
            user32.CloseClipboard()

    def handle_event(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Dispatch a JSON input event dict from the WebRTC DataChannel."""
        if not isinstance(payload, dict):
            return None

        event_type = payload.get("type")
        if event_type == "move":
            if "x" in payload and "y" in payload:
                self.move_mouse(float(payload["x"]), float(payload["y"]))
            return None

        if event_type in ("mouse", "button"):
            if "x" in payload and "y" in payload:
                self.move_mouse(float(payload["x"]), float(payload["y"]))
            if "button" in payload:
                self.mouse_button(payload["button"], bool(payload.get("down", True)))
            return None

        if event_type == "wheel":
            self.mouse_wheel(
                dx=float(payload.get("dx", 0)),
                dy=float(payload.get("dy", 0)),
            )
            return None

        if event_type == "key":
            code = payload.get("code")
            if isinstance(code, str) and code:
                self.key_event(code, bool(payload.get("down", True)))
            return None

        if event_type == "text":
            text = payload.get("text")
            if isinstance(text, str):
                self.type_text(text)
            return None

        if event_type == "combo":
            combo = payload.get("combo")
            if isinstance(combo, str) and combo:
                self.send_combo(combo)
            return None

        if event_type == "clipboard_set":
            text = payload.get("text")
            if isinstance(text, str):
                ok = self.set_clipboard(text)
                return {"type": "clipboard_ack", "ok": ok}
            return None

        if event_type == "clipboard_get":
            return {"type": "clipboard", "text": self.get_clipboard()}

        if event_type == "release_all":
            self.release_all()
            return {"type": "release_all_ack", "ok": True}

        logger.debug("Ignoring unknown input event type: %r", event_type)
        return None
