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
import re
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

MAX_STEP_REPEAT = 10000     # how many times one step is sent before the next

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


# ------------------------------------------------------------------ windows
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL


def window_title(hwnd: int) -> str:
    """Title of a window, or "" when it has none / no longer exists."""
    if not hwnd:
        return ""
    n = user32.GetWindowTextLengthW(wintypes.HWND(int(hwnd)))
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wintypes.HWND(int(hwnd)), buf, n + 1)
    return buf.value


def is_window(hwnd: int) -> bool:
    if not hwnd:
        return False
    return bool(user32.IsWindow(wintypes.HWND(int(hwnd))))


def foreground_hwnd() -> int:
    return int(user32.GetForegroundWindow() or 0)


def foreground_title() -> str:
    return window_title(foreground_hwnd())


def title_matches(title: str, pattern: str) -> bool:
    """Match a window title against a persisted title pattern.

    Only ``*`` is special (any run of characters, including none); everything
    else — ``[``, ``?``, brackets, punctuation — is literal, so real window
    titles never need escaping. Matching is case-insensitive, like Windows.
    An empty pattern matches nothing: callers treat that as "no binding".
    """
    pattern = str(pattern or "").strip()
    if not pattern:
        return False
    regex = "".join(".*" if ch == "*" else re.escape(ch)
                    for ch in pattern.casefold())
    return bool(re.fullmatch(regex, str(title or "").casefold(), re.DOTALL))


def find_window(pattern: str):
    """First visible window whose title matches *pattern*, or 0."""
    for hwnd, title in list_windows():
        if title_matches(title, pattern):
            return hwnd
    return 0


def list_windows(skip_prefix: str = ""):
    """Visible top-level windows with a title, in z-order (front first).

    `skip_prefix` drops windows whose title starts with it — used to keep the
    tool's own windows out of the binding list.
    """
    # The callback type is registered right here: gui.py may have set argtypes
    # first, and ctypes rejects a callback created from a different (even
    # structurally identical) WINFUNCTYPE.
    user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    found = []

    def _cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            title = window_title(int(hwnd))
            if title and not (skip_prefix and title.startswith(skip_prefix)):
                found.append((int(hwnd), title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found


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
    """Run the whole sequence on a background thread.

    With `target_title` set, it is a window-title pattern (``*`` = any
    characters): input is only injected while a window whose title matches is
    in the foreground. Switching to another window pauses the run (the step's
    remaining wait time is frozen too) and switching back resumes it in place.
    A closed window therefore needs no rebinding — reopening it with a matching
    title simply resumes the run. An empty pattern sends keys to whatever
    window has focus. `target_hwnd` is accepted for old callers only: without a
    title it is resolved to that window's current title once, at construction.
    """

    def __init__(self, steps, rounds=1, loop_gap_ms=0, start_delay_ms=0,
                 target_hwnd=0, target_title="", label="",
                 on_log=None, on_state=None, on_step=None, on_pause=None):
        super().__init__(daemon=True)
        self._steps = [dict(s) for s in steps]
        # Shown in front of every log line: several sequences share one log pane.
        self._label = label
        # 0 rounds = unlimited: keep looping until stop is requested.
        self._rounds = max(0, int(rounds))
        self._loop_gap = max(0, int(loop_gap_ms)) / 1000.0
        self._start_delay = max(0, int(start_delay_ms)) / 1000.0
        pattern = str(target_title or "").strip()
        hwnd = int(target_hwnd or 0)
        if not pattern and hwnd and is_window(hwnd):
            pattern = window_title(hwnd)      # legacy: handle-only binding
        self._target_pattern = pattern
        self._target_label = pattern or "the bound window"
        self._on_log = on_log or (lambda msg: None)
        self._on_state = on_state or (lambda running: None)
        self._on_step = on_step or (lambda rnd, idx: None)
        self._on_pause = on_pause or (lambda paused: None)
        self.paused = False
        # NB: never name this `_stop` — threading.Thread already has a private
        # `_stop()` method, and shadowing it breaks is_alive()/join() once the
        # thread has finished ("TypeError: 'Event' object is not callable").
        self._stop_event = threading.Event()
        self.current_round = 0

    # ---- window gate
    def _gate_ok(self) -> bool:
        """True when input may be injected right now."""
        if not self._target_pattern:
            return True
        return title_matches(foreground_title(), self._target_pattern)

    def _say(self, text: str):
        """Log line prefixed with the sequence label (several run one log pane)."""
        self._on_log(f"[{self._label}] {text}" if self._label else text)

    def _notify_pause(self, paused: bool):
        if paused == self.paused:
            return
        self.paused = paused
        if not self._target_pattern:
            return
        if paused:
            if find_window(self._target_pattern):
                self._say(f"Paused — “{self._target_label}” is not in the "
                             f"foreground; switch back to it to continue...")
            else:
                self._say(f"Paused — no open window matches “{self._target_label}”. "
                             f"The run will resume when one appears.")
        else:
            self._say(f"Resumed — “{self._target_label}” is in the foreground.")
        self._on_pause(paused)

    def _await_gate(self) -> bool:
        """Block while the bound window is not focused. False = run was stopped."""
        while True:
            if self._stop_event.is_set():
                return False
            if self._gate_ok():
                self._notify_pause(False)
                return True
            self._notify_pause(True)
            if self._stop_event.wait(0.12):
                return False

    # ---- interruptible wait
    def _wait(self, seconds: float) -> bool:
        # While paused the clock stops, so a step's wait time is not consumed by
        # the time spent in another window.
        remain = seconds
        last = time.perf_counter()
        while True:
            if self._stop_event.is_set():
                return False
            if not self._gate_ok():
                if not self._await_gate():
                    return False
                last = time.perf_counter()
                continue
            if remain <= 0:
                return True
            time.sleep(min(remain, 0.004))
            now = time.perf_counter()
            remain -= now - last
            last = now

    def stop(self):
        self._stop_event.set()

    def is_running(self):
        """Alive and not already stopping — a quick second toggle starts fresh."""
        return self.is_alive() and not self._stop_event.is_set()

    def run(self):
        if winmm:
            try:
                winmm.timeBeginPeriod(1)   # ~1 ms timer resolution
            except Exception:
                pass
        self._on_state(True)
        try:
            if self._start_delay > 0:
                self._say(f"Starting in {int(self._start_delay * 1000)} ms — "
                             f"switch to the game window now...")
                if not self._wait(self._start_delay):
                    self._say("Cancelled.")
                    return
            r = 0
            while not self._stop_event.is_set():
                if self._rounds and r >= self._rounds:
                    break
                r += 1
                self.current_round = r
                if self._rounds != 1:
                    self._say(f"-- Round {r}/{self._rounds or '∞'} --")
                for i, step in enumerate(self._steps):
                    try:
                        repeat = max(1, min(MAX_STEP_REPEAT,
                                            int(step.get("repeat", 1) or 1)))
                    except (TypeError, ValueError):
                        repeat = 1
                    label = step.get("key", "")
                    mod = step.get("mods", "None")
                    prefix = f"{mod}+" if mod and mod != "None" else ""
                    wait_ms = max(0, int(step.get("wait_ms", 0)))
                    jitter = max(0, int(step.get("jitter_ms", 0)))
                    stopped = False
                    # One step can be sent several times before moving on. Each
                    # iteration is a full step (press + wait) and stays
                    # interruptible by the stop key / target-window gate.
                    for rep in range(repeat):
                        if not self._await_gate():
                            stopped = True
                            break
                        self._on_step(r, i)
                        press_step(step)
                        extra = random.randint(0, jitter) if jitter else 0
                        where = f" {rep + 1}/{repeat}" if repeat > 1 else ""
                        if jitter:
                            self._say(f"  {i + 1}. {prefix}{label}{where}"
                                         f"  ·  wait {wait_ms} + {extra} ms (random 0~{jitter})")
                        else:
                            self._say(f"  {i + 1}. {prefix}{label}{where}"
                                         f"  ·  wait {wait_ms} ms")
                        if not self._wait((wait_ms + extra) / 1000.0):
                            stopped = True
                            break
                    if stopped:
                        break
                if self._stop_event.is_set():
                    break
                if (not self._rounds or r < self._rounds) and self._loop_gap > 0:
                    if not self._wait(self._loop_gap):
                        break
        except Exception as exc:  # pragma: no cover
            self._say(f"Run error: {exc}")
        finally:
            if winmm:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            stopped = self._stop_event.is_set()
            self._on_step(0, -1)
            self._say("Stopped." if stopped else "Finished.")
            self._on_state(False)
