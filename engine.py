# -*- coding: utf-8 -*-
"""Input injection / sequence runner / global hotkeys.

Talks to the Windows API through ctypes only, with no third-party dependency:
  * SendInput                   — inject keys and mouse events (scan codes, so it
                                  works with game windows)
  * RegisterHotKey + message loop — global hotkeys (still fire while a game is
                                  in the foreground)
"""

import ctypes
import random
import threading
import time
from ctypes import wintypes

import keys

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    winmm = ctypes.WinDLL("winmm")
except OSError:  # pragma: no cover
    winmm = None

# ------------------------------------------------------------------ structures
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTunion(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTunion)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

WHEEL_DELTA = 120

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000


def _send(inp: INPUT):
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ------------------------------------------------------------------ injection
def key_down(vk: int):
    flags = KEYEVENTF_SCANCODE
    if vk in keys.EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=0, wScan=user32.MapVirtualKeyW(vk, 0),
                          dwFlags=flags, time=0, dwExtraInfo=0)
    _send(inp)


def key_up(vk: int):
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP
    if vk in keys.EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=0, wScan=user32.MapVirtualKeyW(vk, 0),
                          dwFlags=flags, time=0, dwExtraInfo=0)
    _send(inp)


def mouse_action(kind: str):
    data = 0
    if kind == "left":
        flags = MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP
    elif kind == "right":
        flags = MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP
    elif kind == "middle":
        flags = MOUSEEVENTF_MIDDLEDOWN | MOUSEEVENTF_MIDDLEUP
    elif kind == "wheel_up":
        flags, data = MOUSEEVENTF_WHEEL, WHEEL_DELTA
    elif kind == "wheel_down":
        flags, data = MOUSEEVENTF_WHEEL, -WHEEL_DELTA
    else:
        return
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=data & 0xFFFFFFFF,
                          dwFlags=flags, time=0, dwExtraInfo=0)
    _send(inp)


def press_step(step: dict):
    """Press one step (modifiers included)."""
    mods = keys.MOD_COMBOS.get(step.get("mods", "None"), [])
    name = step.get("key", "")
    try:
        for m in mods:
            key_down(m)
        if keys.is_mouse(name):
            mouse_action(keys.MOUSE_MAP[name])
            hold = max(0, int(step.get("hold_ms", 40))) / 1000.0
            if hold:
                time.sleep(hold)
        else:
            vk = keys.vk_of(name)
            if vk is not None:
                key_down(vk)
                hold = max(0, int(step.get("hold_ms", 40))) / 1000.0
                if hold:
                    time.sleep(hold)
                key_up(vk)
    finally:
        for m in reversed(mods):
            key_up(m)


# ------------------------------------------------------------------ runner
class Runner(threading.Thread):
    """Run the whole sequence on a background thread."""

    def __init__(self, steps, rounds=1, loop_gap_ms=0, start_delay_ms=0,
                 on_log=None, on_state=None, on_step=None):
        super().__init__(daemon=True)
        self._steps = [dict(s) for s in steps]
        self._rounds = max(1, int(rounds))
        self._loop_gap = max(0, int(loop_gap_ms)) / 1000.0
        self._start_delay = max(0, int(start_delay_ms)) / 1000.0
        self._on_log = on_log or (lambda msg: None)
        self._on_state = on_state or (lambda running: None)
        self._on_step = on_step or (lambda rnd, idx: None)
        # NB: never name this `_stop` — threading.Thread already has a private
        # `_stop()` method, and shadowing it breaks is_alive()/join() once the
        # thread has finished ("TypeError: 'Event' object is not callable").
        self._stop_event = threading.Event()
        self.current_round = 0

    # ---- interruptible wait
    def _wait(self, seconds: float) -> bool:
        end = time.perf_counter() + seconds
        while True:
            if self._stop_event.is_set():
                return False
            remain = end - time.perf_counter()
            if remain <= 0:
                return True
            time.sleep(min(remain, 0.004))

    def stop(self):
        self._stop_event.set()

    def run(self):
        if winmm:
            try:
                winmm.timeBeginPeriod(1)   # ~1 ms timer resolution
            except Exception:
                pass
        self._on_state(True)
        try:
            if self._start_delay > 0:
                self._on_log(f"Starting in {int(self._start_delay * 1000)} ms — "
                             f"switch to the game window now...")
                if not self._wait(self._start_delay):
                    self._on_log("Cancelled.")
                    return
            for r in range(1, self._rounds + 1):
                if self._stop_event.is_set():
                    break
                self.current_round = r
                if self._rounds > 1:
                    self._on_log(f"-- Round {r}/{self._rounds} --")
                for i, step in enumerate(self._steps):
                    if self._stop_event.is_set():
                        break
                    self._on_step(r, i)
                    press_step(step)
                    label = step.get("key", "")
                    mod = step.get("mods", "None")
                    prefix = f"{mod}+" if mod and mod != "None" else ""
                    wait_ms = max(0, int(step.get("wait_ms", 0)))
                    jitter = max(0, int(step.get("jitter_ms", 0)))
                    extra = random.randint(0, jitter) if jitter else 0
                    if jitter:
                        self._on_log(f"  {i + 1}. {prefix}{label}"
                                     f"  ·  wait {wait_ms} + {extra} ms (random 0~{jitter})")
                    else:
                        self._on_log(f"  {i + 1}. {prefix}{label}"
                                     f"  ·  wait {wait_ms} ms")
                    if not self._wait((wait_ms + extra) / 1000.0):
                        break
                if self._stop_event.is_set():
                    break
                if r < self._rounds and self._loop_gap > 0:
                    if not self._wait(self._loop_gap):
                        break
        except Exception as exc:  # pragma: no cover
            self._on_log(f"Run error: {exc}")
        finally:
            if winmm:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            stopped = self._stop_event.is_set()
            self._on_step(0, -1)
            self._on_log("Stopped." if stopped else "Finished.")
            self._on_state(False)
