"""Unit tests for HomeDesk input_win module."""

from __future__ import annotations

import ctypes
import sys
import unittest
from unittest.mock import patch

import input_win
from input_win import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    KEYEVENTF_UNICODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    MODIFIER_CODES,
    CODE_TO_SCANCODE,
    WHEEL_DELTA,
    WinInputInjector,
)


def _signed_32(val: int) -> int:
    val &= 0xFFFFFFFF
    return val - 0x100000000 if val >= 0x80000000 else val


class RecordingSender:
    def __init__(self) -> None:
        self.calls: list[tuple[int, list[INPUT], int]] = []

    def __call__(self, count: int, inputs_array, size: int) -> int:
        copied = [inputs_array[i] for i in range(count)]
        self.calls.append((count, copied, size))
        return count

    @property
    def events(self) -> list[INPUT]:
        out: list[INPUT] = []
        for _, batch, _ in self.calls:
            out.extend(batch)
        return out


class TestInputWinStructs(unittest.TestCase):
    def test_input_sizeof_is_40_on_64bit(self) -> None:
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(INPUT), 40)
        else:
            self.assertEqual(ctypes.sizeof(INPUT), 28)


class TestWinInputInjector(unittest.TestCase):
    def setUp(self) -> None:
        self.sender = RecordingSender()
        self.injector = WinInputInjector(send_input_fn=self.sender)

    def test_move_mouse_scaling_and_clamping(self) -> None:
        expected_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

        self.injector.move_mouse(0.5, 0.25)
        self.injector.move_mouse(-0.5, 2.5)
        self.injector.move_mouse(0.0, 1.0)

        events = self.sender.events
        self.assertEqual(len(events), 3)
        for ev in events:
            self.assertEqual(ev.type, INPUT_MOUSE)
            self.assertEqual(ev.mi.dwFlags, expected_flags)

        self.assertEqual(events[0].mi.dx, round(0.5 * 65535))
        self.assertEqual(events[0].mi.dy, round(0.25 * 65535))
        self.assertEqual(events[1].mi.dx, 0)
        self.assertEqual(events[1].mi.dy, 65535)
        self.assertEqual(events[2].mi.dx, 0)
        self.assertEqual(events[2].mi.dy, 65535)

    def test_mouse_button_flags(self) -> None:
        cases = [
            ("left", True, MOUSEEVENTF_LEFTDOWN),
            ("left", False, MOUSEEVENTF_LEFTUP),
            (0, True, MOUSEEVENTF_LEFTDOWN),
            ("middle", True, MOUSEEVENTF_MIDDLEDOWN),
            (1, False, MOUSEEVENTF_MIDDLEUP),
            ("right", True, MOUSEEVENTF_RIGHTDOWN),
            (2, False, MOUSEEVENTF_RIGHTUP),
        ]
        for button, down, expected_flag in cases:
            self.sender.calls.clear()
            result = self.injector.mouse_button(button, down)
            self.assertEqual(result, 1)
            ev = self.sender.events[0]
            self.assertEqual(ev.type, INPUT_MOUSE)
            self.assertEqual(ev.mi.dwFlags, expected_flag)

        self.sender.calls.clear()
        self.assertEqual(self.injector.mouse_button("unknown", True), 0)
        self.assertEqual(self.sender.events, [])

    def test_mouse_wheel_vertical_and_horizontal(self) -> None:
        self.injector.mouse_wheel(dx=2, dy=-1)
        events = self.sender.events
        self.assertEqual(len(events), 2)

        self.assertEqual(events[0].mi.dwFlags, MOUSEEVENTF_WHEEL)
        self.assertEqual(_signed_32(events[0].mi.mouseData), -WHEEL_DELTA)

        self.assertEqual(events[1].mi.dwFlags, MOUSEEVENTF_HWHEEL)
        self.assertEqual(_signed_32(events[1].mi.mouseData), 2 * WHEEL_DELTA)

        self.sender.calls.clear()
        self.assertEqual(self.injector.mouse_wheel(0, 0), 0)
        self.assertEqual(self.sender.events, [])

    def test_key_event_scancode_standard_and_extended(self) -> None:
        self.injector.key_event("KeyA", True)
        self.injector.key_event("KeyA", False)
        self.injector.key_event("ArrowRight", True)
        self.injector.key_event("ArrowRight", False)
        self.injector.key_event("MetaLeft", True)
        self.injector.key_event("UnknownKey", True)

        events = self.sender.events
        self.assertEqual(len(events), 5)

        self.assertEqual(events[0].type, INPUT_KEYBOARD)
        self.assertEqual(events[0].ki.wVk, 0)
        self.assertEqual(events[0].ki.wScan, 0x1E)
        self.assertEqual(events[0].ki.dwFlags, KEYEVENTF_SCANCODE)

        self.assertEqual(events[1].ki.wScan, 0x1E)
        self.assertEqual(events[1].ki.dwFlags, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP)

        self.assertEqual(events[2].ki.wScan, 0x4D)
        self.assertEqual(events[2].ki.dwFlags, KEYEVENTF_SCANCODE | KEYEVENTF_EXTENDEDKEY)

        self.assertEqual(events[3].ki.wScan, 0x4D)
        self.assertEqual(
            events[3].ki.dwFlags,
            KEYEVENTF_SCANCODE | KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP,
        )

        self.assertEqual(events[4].ki.wScan, 0x5B)
        self.assertEqual(events[4].ki.dwFlags, KEYEVENTF_SCANCODE | KEYEVENTF_EXTENDEDKEY)

    def test_type_text_unicode(self) -> None:
        self.injector.type_text("Hi😀")
        events = self.sender.events
        # 'H', 'i' = 1 UTF-16 code unit each; '😀' = 2 UTF-16 code units => 4 * 2 events
        self.assertEqual(len(events), 8)

        self.assertEqual(events[0].ki.wScan, ord("H"))
        self.assertEqual(events[0].ki.dwFlags, KEYEVENTF_UNICODE)
        self.assertEqual(events[1].ki.wScan, ord("H"))
        self.assertEqual(events[1].ki.dwFlags, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)

        self.assertEqual(events[2].ki.wScan, ord("i"))
        self.assertEqual(events[3].ki.wScan, ord("i"))

        # Verify surrogate pair matches UTF-16LE encoding
        pair = "😀".encode("utf-16-le")
        hi_sur = int.from_bytes(pair[0:2], "little")
        lo_sur = int.from_bytes(pair[2:4], "little")
        self.assertEqual(events[4].ki.wScan, hi_sur)
        self.assertEqual(events[5].ki.wScan, hi_sur)
        self.assertEqual(events[6].ki.wScan, lo_sur)
        self.assertEqual(events[7].ki.wScan, lo_sur)

    def test_send_combo_ctrl_alt_del_fallback_and_alt_tab(self) -> None:
        with self.assertLogs("homedesk.input", level="INFO") as cm:
            self.injector.send_combo("ctrl_alt_del")
        self.assertTrue(any("Ctrl+Shift+Esc" in msg for msg in cm.output))

        events = self.sender.events
        # Ctrl, Shift, Esc down + Esc, Shift, Ctrl up = 6 events
        self.assertEqual(len(events), 6)
        self.assertEqual(
            [(e.ki.wScan, bool(e.ki.dwFlags & KEYEVENTF_KEYUP)) for e in events],
            [
                (0x1D, False),
                (0x2A, False),
                (0x01, False),
                (0x01, True),
                (0x2A, True),
                (0x1D, True),
            ],
        )

        self.sender.calls.clear()
        self.injector.send_combo("alt_tab")
        events = self.sender.events
        self.assertEqual(len(events), 4)
        self.assertEqual(
            [(e.ki.wScan, bool(e.ki.dwFlags & KEYEVENTF_KEYUP)) for e in events],
            [
                (0x38, False),
                (0x0F, False),
                (0x0F, True),
                (0x38, True),
            ],
        )

    def test_handle_event_dispatch(self) -> None:
        self.injector.handle_event({"type": "move", "x": 0.25, "y": 0.75})
        self.injector.handle_event({"type": "mouse", "x": 0.5, "y": 0.5, "button": "left", "down": True})
        self.injector.handle_event({"type": "button", "button": 2, "down": False})
        self.injector.handle_event({"type": "wheel", "dx": 0, "dy": 1})
        self.injector.handle_event({"type": "key", "code": "Enter", "down": True})
        self.injector.handle_event({"type": "text", "text": "a"})
        self.injector.handle_event({"type": "combo", "combo": "win_l"})

        events = self.sender.events
        # move(1) + mouse(2: move+down) + button(1) + wheel(1) + key(1) + text(2) + win_l(4) = 12
        self.assertEqual(len(events), 12)

        with patch.object(self.injector, "set_clipboard", return_value=True) as mock_set:
            res = self.injector.handle_event({"type": "clipboard_set", "text": "hello"})
            mock_set.assert_called_once_with("hello")
            self.assertEqual(res, {"type": "clipboard_ack", "ok": True})

        with patch.object(self.injector, "get_clipboard", return_value="world") as mock_get:
            res = self.injector.handle_event({"type": "clipboard_get"})
            mock_get.assert_called_once()
            self.assertEqual(res, {"type": "clipboard", "text": "world"})

        self.assertIsNone(self.injector.handle_event({"type": "unknown_event"}))

    def test_duplicate_modifier_keydown_deduplicated(self) -> None:
        self.assertEqual(self.injector.key_event("ControlLeft", True), 1)
        self.assertEqual(self.injector.key_event("ControlLeft", True), 0)
        self.assertEqual(len(self.sender.events), 1)

        # Releasing allows pressing again.
        self.assertEqual(self.injector.key_event("ControlLeft", False), 1)
        self.assertEqual(self.injector.key_event("ControlLeft", True), 1)
        self.assertEqual(len(self.sender.events), 3)

        # Non-modifier key repeat is still sent.
        self.assertEqual(self.injector.key_event("KeyA", True), 1)
        self.assertEqual(self.injector.key_event("KeyA", True), 1)
        self.assertEqual(len(self.sender.events), 5)

    def test_release_all_releases_held_keys_buttons_and_all_modifiers(self) -> None:
        self.injector.key_event("KeyA", True)
        self.injector.key_event("ShiftLeft", True)
        self.injector.mouse_button("left", True)
        self.injector.mouse_button("right", True)
        self.sender.calls.clear()

        sent = self.injector.release_all()
        # KeyA + 8 modifiers + left button + right button = 11 events
        self.assertEqual(sent, 11)
        events = self.sender.events
        self.assertEqual(len(events), 11)

        kb_events = [e for e in events if e.type == INPUT_KEYBOARD]
        mouse_events = [e for e in events if e.type == INPUT_MOUSE]

        self.assertEqual(len(kb_events), 9)
        for ev in kb_events:
            self.assertTrue(ev.ki.dwFlags & KEYEVENTF_KEYUP)

        released_keys = {
            (ev.ki.wScan, bool(ev.ki.dwFlags & KEYEVENTF_EXTENDEDKEY))
            for ev in kb_events
        }
        expected_keys = {CODE_TO_SCANCODE["KeyA"]} | {
            CODE_TO_SCANCODE[code] for code in MODIFIER_CODES
        }
        self.assertEqual(released_keys, expected_keys)

        mouse_flags = {ev.mi.dwFlags for ev in mouse_events}
        self.assertEqual(mouse_flags, {MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP})

        # Tracked state must be cleared: a second release_all only sends the 8 modifiers.
        self.sender.calls.clear()
        sent_second = self.injector.release_all()
        self.assertEqual(sent_second, len(MODIFIER_CODES))
        self.assertEqual(len(self.sender.events), len(MODIFIER_CODES))
        self.assertEqual(self.injector._pressed_keys, set())
        self.assertEqual(self.injector._pressed_buttons, set())

    def test_handle_event_release_all_returns_ack(self) -> None:
        self.injector.key_event("AltLeft", True)
        self.sender.calls.clear()

        res = self.injector.handle_event({"type": "release_all"})
        self.assertEqual(res, {"type": "release_all_ack", "ok": True})
        self.assertEqual(len(self.sender.events), len(MODIFIER_CODES))
        for ev in self.sender.events:
            self.assertEqual(ev.type, INPUT_KEYBOARD)
            self.assertTrue(ev.ki.dwFlags & KEYEVENTF_KEYUP)


if __name__ == "__main__":
    unittest.main()
