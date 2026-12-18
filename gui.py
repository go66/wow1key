# -*- coding: utf-8 -*-
"""WoW Key Sequence — CustomTkinter interface.

The UI is built with customtkinter (CTk) and follows the system light/dark
theme; input injection, global hotkeys and the mouse hook still call the
Windows API directly, with no extra runtime dependency.

Features:
  * Groups → sequences: a group is the top level (its own target window and
    stop key); only the selected group is live, so groups may reuse keys, while
    inside a group every sequence has its own start hotkey and its own run
    timing (rounds / loop gap / start delay)
  * Step list: keys are sent in order; each step has key, modifiers, hold time,
    wait time, jitter, a repeat count (1–10000) and a note; steps can be
    dragged between sequences, with a ghost chip and drop-position line
  * Add / edit steps and sequences in the UI; the config is saved to
    profiles.json automatically
  * Global hotkeys: a start key and a stop key per profile, each picked as
    key + modifier from two drop-downs (never a “press a key” recorder); a run
    repeats the sequence Rounds times (0 = ∞, loop until the stop hotkey)
  * Optional target window: keys go to the foreground window, or only while a
    window whose title matches the saved pattern (``*`` allowed) is in front —
    reopening the window keeps the binding; a bound run pauses while another
    window is in front and resumes when it comes back
  * Translucent key HUD: a tiny always-on-top overlay shows the last key sent
    and the stop key while a run is active. A single click toggles Start / Stop
    (last run's sequence on start); clicking to Stop pins the HUD on screen as
    a persistent button until the next click starts again, while a hotkey stop
    lets it fade after a few seconds. Dragging moves it and never steals focus

Managed with uv: `uv sync` to install, `uv run wow1key` to start (see README.md).
"""

import ctypes
import json
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from ctypes import wintypes
from tkinter import font as tkfont
from tkinter import messagebox

import customtkinter as ctk

import engine
import keys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

APP_TITLE = "WoW Key Sequence"

# Design size in logical pixels; the window is opened at this size x DPI scale.
DESIGN_W, DESIGN_H = 1140, 820


def _data_dir():
    """Directory holding the config files.

    The program directory is preferred, so profiles.json stays next to the
    code; if that directory is read-only (for example when installed into
    site-packages) it falls back to %APPDATA%\\wow1key. The WOW1KEY_HOME
    environment variable overrides both.
    """
    env = os.environ.get("WOW1KEY_HOME", "").strip()
    if env:
        candidates = [os.path.abspath(env)]
    else:
        candidates = [
            BASE_DIR,
            os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "wow1key"),
        ]
    for path in candidates:
        try:
            os.makedirs(path, exist_ok=True)
            probe = os.path.join(path, ".write-test")
            with open(probe, "w", encoding="utf-8"):
                pass
            os.remove(probe)
            return path
        except OSError:
            continue
    return BASE_DIR


DATA_DIR = _data_dir()
PROFILE_PATH = os.path.join(DATA_DIR, "profiles.json")     # groups → sequences
UI_PATH = os.path.join(DATA_DIR, "ui.json")                # UI preferences (theme)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ------------------------------------------------------------------ DPI awareness
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # PER_MONITOR_AWARE_V2
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

# ------------------------------------------------------------------ constants
WM_CLOSE, WM_HOTKEY = 0x0010, 0x0312
SW_RESTORE = 9

# Placing and dragging our own toplevels: Tk reports widget sizes in physical
# pixels but takes the offsets in geometry("+x+y") in its own units, which
# drifts under DPI scaling — plain Win32 calls have no such ambiguity.
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE, SPI_GETWORKAREA = 0x0001, 0x0004, 0x0010, 0x0030
try:
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
except Exception:
    pass

# Low-level mouse hook (RegisterHotKey cannot handle mouse buttons)
WH_MOUSE_LL = 14
WM_LBUTTONDOWN, WM_RBUTTONDOWN = 0x0201, 0x0204
WM_MBUTTONDOWN, WM_XBUTTONDOWN = 0x0207, 0x020B

MOUSE_LABELS = {"middle": "Mouse Middle", "x1": "Mouse X1", "x2": "Mouse X2"}
MOUSE_BY_NAME = {name: button for button, name in MOUSE_LABELS.items()}

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM,
                              wintypes.LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


def _argtypes():
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = ctypes.c_short
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    # Window enumeration / titles live in engine.py (single place, single argtypes
    # registration — ctypes rejects callbacks built from another WINFUNCTYPE).
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user32.MessageBoxW.restype = ctypes.c_int


_argtypes()


def _msgbox(text, title=APP_TITLE, flags=0x10):
    user32.MessageBoxW(None, text, title, flags)


def _find_main_window():
    """Find an already running instance by window title (Tk uses a common class name)."""
    for hwnd, title in engine.list_windows():
        if title.startswith(APP_TITLE):
            return hwnd
    return None


def _plain(color):
    """Resolve a (light, dark) colour pair to the one the current mode uses.

    Plain tk widgets (Listbox, ...) cannot take CTk's colour tuples.
    """
    if isinstance(color, (tuple, list)):
        return color[1] if ctk.get_appearance_mode() == "Dark" else color[0]
    return color


def _short_title(title, limit=22):
    """Trim a window title to what fits the run bar."""
    title = (title or "").strip() or "(untitled)"
    return title if len(title) <= limit else title[: limit - 1] + "…"


# ------------------------------------------------------------------ defaults
DEFAULT_STOP_HOTKEY = {"type": "key", "mods": 0, "vk": 121, "label": "F10"}
DEFAULT_START_HOTKEY = {"type": "key", "mods": 0, "vk": 112, "label": "F1"}

# Shape version written to profiles.json on every save.
STORE_VERSION = 6

# Run timing is configured per sequence.
MAX_ROUNDS = 99999999
MAX_STEP_REPEAT = engine.MAX_STEP_REPEAT   # per-step repeat; 1 = send it once
MAX_TIMING_MS = 600000

DEFAULT_SETTINGS = {
    # Empty = no binding: keys go to whatever window is in the foreground.
    # Otherwise a window-title pattern; '*' matches any run of characters.
    "target_title": "",
    # One stop key per group: it stops whichever sequence is running.
    "hotkey_stop": dict(DEFAULT_STOP_HOTKEY),
}

VK_TO_NAME = {}
for _name, _vk in keys.VK_MAP.items():
    VK_TO_NAME.setdefault(_vk, _name)


def clone(data):
    """Deep copy for the plain dict / list store."""
    return json.loads(json.dumps(data))


def unique_id(used, prefix):
    """Short stable id ("s3") that is not taken yet."""
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def new_step(ref=None):
    ref = ref or {"hold_ms": 40, "wait_ms": 300, "jitter_ms": 0, "repeat": 1}
    try:
        return {"key": "1", "mods": "None",
                "hold_ms": int(ref.get("hold_ms", 40) or 0),
                "wait_ms": int(ref.get("wait_ms", 300) or 0),
                "jitter_ms": int(ref.get("jitter_ms", 0) or 0),
                "repeat": _step_repeat(ref),
                "note": ""}
    except (AttributeError, TypeError, ValueError):
        return {"key": "1", "mods": "None", "hold_ms": 40, "wait_ms": 300,
                "jitter_ms": 0, "repeat": 1, "note": ""}


def _int_field(raw, key, default, hi):
    """Clamp *raw[key]* into 0..hi; missing or non-numeric falls back to *default*."""
    try:
        return max(0, min(hi, int(raw.get(key, default))))
    except (AttributeError, TypeError, ValueError):
        return default


def _step_repeat(raw):
    """Clamp a step's repeat count into 1..10000."""
    try:
        return max(1, min(MAX_STEP_REPEAT, int(raw.get("repeat", 1) or 1)))
    except (AttributeError, TypeError, ValueError):
        return 1


def sequence_timing(seq):
    """(rounds, loop gap ms, start delay ms) of one sequence; 0 rounds = ∞."""
    seq = seq if isinstance(seq, dict) else {}
    return (_int_field(seq, "rounds", 1, MAX_ROUNDS),
            _int_field(seq, "loop_gap_ms", 0, MAX_TIMING_MS),
            _int_field(seq, "start_delay_ms", 0, MAX_TIMING_MS))


def new_sequence(name, hotkey, seq_id, steps=None):
    return {"id": seq_id, "name": name,
            "hotkey_start": dict(hotkey) if hotkey else None,
            # 0 rounds = ∞, loop until the stop key
            "rounds": 1,
            "loop_gap_ms": 0,
            "start_delay_ms": 0,
            "steps": clone(steps) if steps is not None else [new_step()]}


def hk_item(hk):
    """{type, vk, mods} or {type, button} for RegisterHotKey, or None."""
    if not isinstance(hk, dict):
        return None
    if hk.get("type") == "mouse":
        button = hk.get("button")
        return {"type": "mouse", "button": button} if button else None
    vk = hk.get("vk")
    if isinstance(vk, int) and vk > 0:
        return {"type": "key", "vk": vk, "mods": int(hk.get("mods", 0))}
    return None


def hk_sig(hk):
    """Two hotkeys clash when their signatures are equal."""
    item = hk_item(hk)
    if item is None:
        return None
    if item["type"] == "mouse":
        return ("mouse", item["button"])
    return ("key", item["mods"], item["vk"])


def hk_text(hk):
    if not hk:
        return "Not set"
    if hk.get("type") == "mouse":
        return hk.get("label") or "Mouse button"
    parts = []
    mods = int(hk.get("mods", 0))
    if mods & engine.MOD_CONTROL:
        parts.append("Ctrl")
    if mods & engine.MOD_ALT:
        parts.append("Alt")
    if mods & engine.MOD_SHIFT:
        parts.append("Shift")
    if mods & engine.MOD_WIN:
        parts.append("Win")
    return " + ".join(parts + [hk.get("label") or "Not set"])


# ------------------------------------------------------------------ hotkey pickers
# A hotkey is edited as a *modifier + key* pair (the step editor still uses
# key + modifier): two drop-downs instead of a “press a key” recorder.
# The key list is the step
# editor's one minus the mouse entries a global hook cannot see (left / right /
# wheel would swallow ordinary clicking and scrolling), plus the three buttons
# the mouse hook does report and the two lock keys a step has no use for but a
# hotkey may well be bound to.
NOT_SET = "Not set"
MOUSE_HOTKEY_NAMES = tuple(MOUSE_LABELS.values())          # Mouse Middle / X1 / X2
HOTKEY_KEY_NAMES = ((NOT_SET,)
                    + tuple(name for name in keys.KEY_NAMES if name not in keys.MOUSE_MAP)
                    + ("CapsLock", "NumLock")
                    + MOUSE_HOTKEY_NAMES)

# Modifier combinations a hotkey may carry — Win included, which a step never
# needs (the step editor therefore keeps the shorter ``keys.MOD_COMBOS``).
HK_MOD_NAMES = ("None", "Ctrl", "Alt", "Shift", "Win",
                "Ctrl+Alt", "Ctrl+Shift", "Ctrl+Win", "Alt+Shift", "Alt+Win",
                "Shift+Win", "Ctrl+Alt+Shift", "Ctrl+Alt+Win", "Ctrl+Shift+Win",
                "Alt+Shift+Win", "Ctrl+Alt+Shift+Win")

_MOD_BITS = {"Ctrl": engine.MOD_CONTROL, "Alt": engine.MOD_ALT,
             "Shift": engine.MOD_SHIFT, "Win": engine.MOD_WIN}


def mods_label(mods):
    """The ``HK_MOD_NAMES`` label for a stored hotkey's modifier bits."""
    mods = int(mods or 0)
    return "+".join(name for name in ("Ctrl", "Alt", "Shift", "Win")
                    if mods & _MOD_BITS[name]) or "None"


def mods_bits(label):
    """Modifier bits for a label from ``HK_MOD_NAMES``."""
    bits = 0
    for part in str(label or "").split("+"):
        bits |= _MOD_BITS.get(part.strip(), 0)
    return bits


def hk_choice(hk):
    """The ``(key, modifier)`` pair the pickers show, or None when unset."""
    if not isinstance(hk, dict):
        return None
    if hk.get("type") == "mouse":
        name = hk.get("label") or MOUSE_LABELS.get(hk.get("button"), "")
        return (name, "None") if name in MOUSE_HOTKEY_NAMES else None
    name = hk.get("label")
    if name not in HOTKEY_KEY_NAMES:
        return None
    return name, mods_label(hk.get("mods", 0))


def hk_from_choice(key_name, label):
    """The stored hotkey for one picker pair — None for *Not set*."""
    if key_name in MOUSE_HOTKEY_NAMES:
        return {"type": "mouse", "button": MOUSE_BY_NAME[key_name], "label": key_name}
    vk = keys.VK_MAP.get(key_name)
    if not isinstance(vk, int):
        return None
    return {"type": "key", "mods": mods_bits(label), "vk": vk, "label": key_name}


# ------------------------------------------------------------------ store normalisation
def normalize_step(raw):
    if not isinstance(raw, dict):
        return None
    key = str(raw.get("key", "1"))
    mods = raw.get("mods", "None")
    return {"key": key if key in keys.KEY_NAMES else "1",
            "mods": mods if mods in keys.MOD_COMBOS else "None",
            "hold_ms": _int_field(raw, "hold_ms", 40, 5000),
            "wait_ms": _int_field(raw, "wait_ms", 300, 600000),
            "jitter_ms": _int_field(raw, "jitter_ms", 0, 60000),
            "repeat": _step_repeat(raw),
            "note": str(raw.get("note", ""))[:60]}


def normalize_hk(hk, fallback=None):
    if isinstance(hk, dict):
        if hk.get("type") == "mouse" or "button" in hk:
            btn = hk.get("button")
            if btn in MOUSE_LABELS:
                return {"type": "mouse", "button": btn, "label": MOUSE_LABELS[btn]}
        elif isinstance(hk.get("vk"), int) and hk["vk"] > 0:
            return {"type": "key", "mods": int(hk.get("mods", 0)),
                    "vk": int(hk["vk"]),
                    "label": str(hk.get("label") or VK_TO_NAME.get(hk["vk"], "?"))}
    return dict(fallback) if fallback else None


def normalize_settings(raw):
    """Group settings: target window title pattern and stop key.

    v4 stored a window handle plus its title. The handle is not persisted any
    more: an old binding migrates to the same title (exact match), so a
    reopened window no longer needs rebinding. If an old file had a handle but
    no title, try to read the title once while the window is still open.
    """
    settings = clone(DEFAULT_SETTINGS)
    us = raw if isinstance(raw, dict) else {}
    pattern = str(us.get("target_title", "") or "").strip()[:200]
    if not pattern:
        try:
            hwnd = max(0, int(us.get("target_hwnd", 0) or 0))
        except (TypeError, ValueError):
            hwnd = 0
        if hwnd:
            pattern = engine.window_title(hwnd)[:200]
    settings["target_title"] = pattern
    settings["hotkey_stop"] = normalize_hk(us.get("hotkey_stop"), DEFAULT_STOP_HOTKEY)
    return settings


def normalize_sequence(raw, index, used_ids=None):
    """One sequence: name, start key, its own run timing and its steps."""
    raw = raw if isinstance(raw, dict) else {}
    steps = [x for x in (normalize_step(s) for s in (raw.get("steps") or [])) if x]
    used_ids = used_ids if used_ids is not None else set()
    sid = str(raw.get("id") or "")
    if not sid or sid in used_ids:
        sid = unique_id(used_ids, "s")
    used_ids.add(sid)
    return {"id": sid,
            "name": str(raw.get("name") or f"Sequence {index + 1}")[:24],
            "hotkey_start": normalize_hk(raw.get("hotkey_start"), None),
            "rounds": _int_field(raw, "rounds", 1, MAX_ROUNDS),
            "loop_gap_ms": _int_field(raw, "loop_gap_ms", 0, MAX_TIMING_MS),
            "start_delay_ms": _int_field(raw, "start_delay_ms", 0, MAX_TIMING_MS),
            "steps": steps}


# Hint under the name field in Profile Settings; replaced by the error text
# when a name is rejected, so the two share one line.
NAME_HINT = "Up to 24 characters — applied as soon as this field loses focus."


def normalize_group(raw, index, used_ids=None):
    """One group: its own sequences plus its own settings (target window, stop key)."""
    raw = raw if isinstance(raw, dict) else {}
    used_ids = used_ids if used_ids is not None else set()
    gid = str(raw.get("id") or "")
    if not gid or gid in used_ids:
        gid = unique_id(used_ids, "g")
    used_ids.add(gid)
    sequences = [normalize_sequence(s, j, used_ids)
                 for j, s in enumerate(raw.get("sequences") or []) if isinstance(s, dict)]
    if not sequences:
        sequences = [new_sequence("Sequence 1", DEFAULT_START_HOTKEY,
                                  unique_id(used_ids, "s"))]
    return {"id": gid,
            "name": str(raw.get("name") or f"Group {index + 1}")[:24],
            "settings": normalize_settings(raw.get("settings")),
            "sequences": sequences}


def default_group(used_ids=None):
    """The group a fresh store starts with."""
    used_ids = used_ids if used_ids is not None else set()
    return {"id": unique_id(used_ids, "g"), "name": "Default",
            "settings": clone(DEFAULT_SETTINGS),
            "sequences": [new_sequence("Sequence 1", DEFAULT_START_HOTKEY,
                                       unique_id(used_ids, "s"))]}


def normalize_store(store):
    """profiles.json → (groups, id of the current group)."""
    store = store if isinstance(store, dict) else {}
    used = set()
    groups = [normalize_group(raw, i, used)
              for i, raw in enumerate(store.get("groups") or []) if isinstance(raw, dict)]
    if not groups:
        groups = [default_group(used)]

    cid = store.get("current")
    if not any(g["id"] == cid for g in groups):
        cid = groups[0]["id"]
    return groups, cid


# ------------------------------------------------------------------ theme
FONT_FAMILY = "Microsoft YaHei UI"

COL_CARD = ("#ffffff", "#1b1e25")
COL_CARD_LINE = ("#e4e7ec", "#2b303b")
COL_ROW = ("#f6f7f9", "#22262f")
COL_ROW_SEL = ("#e8f0ff", "#22344d")
COL_MUTED = ("#6b7280", "#8d97a6")
COL_ACCENT = ("#2563eb", "#4b8bf5")
COL_ACCENT_HOVER = ("#1d4ed8", "#3f7ae6")
COL_GHOST_HOVER = ("#eef1f6", "#2a3040")
COL_TEXT = ("#1f2329", "#e6e9ef")
COL_DANGER = ("#dc2626", "#f87171")
COL_DANGER_HOVER = ("#fdeaea", "#3a2226")
COL_GO = ("#16a34a", "#22c55e")
COL_WARN = ("#b45309", "#f0b34a")


def ok_button(master, command):
    """The OK button style used by the *Bind target window* picker."""
    return ctk.CTkButton(master, text="OK", width=88, height=32, corner_radius=9,
                         fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                         text_color="#ffffff", font=(FONT_FAMILY, 12, "bold"),
                         command=command)


APPEARANCE_LABELS = {"system": "System", "light": "Light", "dark": "Dark"}


def _load_ui():
    try:
        with open(UI_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_ui(data):
    try:
        with open(UI_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _bind_tree(widget, sequence, func, add=None):
    """Bind an event to a widget and all of its children (CTk widgets wrap a tk one)."""
    try:
        widget.bind(sequence, func, add=add) if add else widget.bind(sequence, func)
    except Exception:
        pass
    for child in widget.winfo_children():
        _bind_tree(child, sequence, func, add=add)


# ------------------------------------------------------------------ hotkey thread
class HotkeyManager:
    """Register global hotkeys and install the low-level mouse hook on a thread.

    RegisterHotKey(hWnd=None) posts WM_HOTKEY to the thread that registered it,
    so this needs its own message pump; a low-level mouse hook also requires the
    installing thread to keep pumping messages.
    """

    def __init__(self, events):
        self.events = events
        self._cmds = queue.Queue()
        self._hook = None
        self._mouse_map = {}
        self._ids = []
        self._proc = HOOKPROC(self._hook_cb)
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="hotkeys")
        self._thread.start()
        self._ready.wait(2.0)

    # ---- called from the main thread
    def set_hotkeys(self, items):
        self._cmds.put(("hotkeys", list(items)))

    def set_mouse_hook(self, want):
        self._cmds.put(("hook", bool(want)))

    def stop(self):
        self._cmds.put(("quit", None))

    # ---- inside the thread
    def _loop(self):
        msg = wintypes.MSG()
        self._ready.set()
        while True:
            if not self._apply_cmds():
                return
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY:
                    self.events.put(("hotkey", int(msg.wParam)))
                else:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.004)

    def _apply_cmds(self):
        while True:
            try:
                cmd = self._cmds.get_nowait()
            except queue.Empty:
                return True
            if cmd[0] == "quit":
                self._unregister_all()
                self._sync_hook(False)
                return False
            if cmd[0] == "hotkeys":
                self._register(cmd[1])
            elif cmd[0] == "hook":
                self._sync_hook(cmd[1])

    def _unregister_all(self):
        # Every id this manager registered — the group can have any number of
        # sequence hotkeys, so the list cannot be hard-coded.
        for hid in self._ids:
            user32.UnregisterHotKey(None, hid)
        self._ids = []

    def _register(self, items):
        """Replace the entire key set: release what we hold, then claim the new one.

        Windows refuses a key that is already registered — even by the same
        thread under another id — so the release has to happen first. That is
        what lets two profiles carry the same key: only the live profile's set
        is ever held.
        """
        self._unregister_all()
        self._mouse_map = {}
        failed = []
        self._ids = []
        for it in items:
            hid = it.get("id")
            if it.get("type") == "mouse":
                button = it.get("button")
                if button:
                    self._mouse_map[button] = hid
                continue
            vk = it.get("vk")
            if not isinstance(vk, int) or vk <= 0:
                continue
            mods = int(it.get("mods", 0)) | engine.MOD_NOREPEAT
            if user32.RegisterHotKey(None, hid, mods, vk):
                self._ids.append(hid)
            else:
                failed.append(hid)
        if failed:
            self.events.put(("hotkey_failed", failed))

    def _sync_hook(self, want):
        if want and not self._hook:
            self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, None, 0)
            if not self._hook:
                self.events.put(("hook_failed", None))
        elif not want and self._hook:
            user32.UnhookWindowsHookEx(ctypes.c_void_p(self._hook))
            self._hook = None

    def _hook_cb(self, ncode, wparam, lparam):
        if ncode != 0:
            return user32.CallNextHookEx(None, ncode, wparam, lparam)
        msg = int(wparam)
        if msg not in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN):
            return user32.CallNextHookEx(None, ncode, wparam, lparam)
        try:
            if msg == WM_MBUTTONDOWN:
                button = "middle"
            elif msg == WM_XBUTTONDOWN:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                hi = (int(data.mouseData) >> 16) & 0xFFFF
                button = "x1" if hi == 1 else ("x2" if hi == 2 else None)
            else:
                button = None
            if not button:
                return user32.CallNextHookEx(None, ncode, wparam, lparam)
            hid = self._mouse_map.get(button)
            if hid:
                self.events.put(("hotkey", hid))
                return 1                                   # hotkey hit: swallow the click
        except Exception:
            pass
        return user32.CallNextHookEx(None, ncode, wparam, lparam)


# ------------------------------------------------------------------ list row
class StepRow(ctk.CTkFrame):
    def __init__(self, master, index, step, on_click, fonts, on_open=None):
        super().__init__(master, corner_radius=10, fg_color=COL_ROW, cursor="hand2")
        self.grid_columnconfigure(2, weight=1)
        self.index = index
        self._on_click = on_click
        self._on_open = on_open

        self.lbl_idx = ctk.CTkLabel(self, text="", font=fonts["small"], width=32,
                                    text_color=COL_MUTED, anchor="w")
        self.lbl_idx.grid(row=0, column=0, padx=(8, 2), pady=11, sticky="w")

        self.lbl_key = ctk.CTkLabel(self, text="", font=fonts["key"], width=84, anchor="w",
                                    text_color=COL_TEXT)
        self.lbl_key.grid(row=0, column=1, padx=(0, 4), sticky="w")

        self.lbl_detail = ctk.CTkLabel(self, text="", font=fonts["small"], anchor="w",
                                       text_color=COL_MUTED)
        self.lbl_detail.grid(row=0, column=2, sticky="ew")

        self.lbl_note = ctk.CTkLabel(self, text="", font=fonts["small"], anchor="e",
                                     text_color=COL_MUTED, width=132)
        self.lbl_note.grid(row=0, column=3, padx=(8, 12), sticky="e")

        self.set_step(index, step)
        _bind_tree(self, "<Button-1>", self._clicked)
        _bind_tree(self, "<Double-Button-1>", self._double_clicked)

    def _clicked(self, _event):
        self._on_click(self.index)

    def _double_clicked(self, _event):
        if self._on_open is not None:
            self._on_open(self.index)
        return "break"

    def set_step(self, index, step):
        self.index = index
        self.lbl_idx.configure(text=f"{index + 1:02d}")
        mods = step.get("mods", "None")
        prefix = f"{mods} + " if mods and mods != "None" else ""
        self.lbl_key.configure(text=f"{prefix}{step.get('key', '')}")

        parts = [f"×{_step_repeat(step)}",
                 f"hold {int(step.get('hold_ms', 0) or 0)} ms",
                 f"wait {int(step.get('wait_ms', 0) or 0)} ms"]
        jitter = int(step.get("jitter_ms", 0) or 0)
        if jitter:
            parts.append(f"±{jitter} ms")
        self.lbl_detail.configure(text="  ·  ".join(parts))

        note = step.get("note") or ""
        if len(note) > 18:
            note = note[:18] + "…"
        self.lbl_note.configure(text=note)


class DragGhost:
    """Chip drawn inside the main window that follows the pointer while dragging.

    A separate always-on-top toplevel is fragile on Windows (Tk's HWND nesting
    and DPI scaling make z-order / placement unreliable). Drawing on a Canvas
    child of the main window is deterministic, never takes focus, and stays
    above the step rows. The chip is clipped at the window edge, which is fine:
    every valid drop target is inside the window anyway.
    """

    def __init__(self, parent, scale):
        self.parent = parent
        self.scale = max(1.0, scale)
        self.w = int(340 * self.scale)
        self.h = int(54 * self.scale)
        self.canvas = tk.Canvas(parent, width=self.w, height=self.h, bd=0,
                                highlightthickness=0, bg=_plain(COL_CARD))
        self.canvas.bindtags(())           # never intercept the row's pointer grab
        self.hide()

    @staticmethod
    def _round_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
        """Smooth polygon with rounded corners, drawn on a plain Canvas."""
        points = []
        for cx, cy, start in ((x2 - radius, y1 + radius, -90),
                              (x2 - radius, y2 - radius, 0),
                              (x1 + radius, y2 - radius, 90),
                              (x1 + radius, y1 + radius, 180)):
            for angle in range(start, start + 91, 15):
                rad = math.radians(angle)
                points.extend((cx + radius * math.cos(rad),
                               cy + radius * math.sin(rad)))
        return canvas.create_polygon(points, smooth=True, **kwargs)

    def show(self, row, x_root, y_root):
        """Redraw from the source row's labels, then place next to the pointer."""
        s = self.scale
        dark = ctk.get_appearance_mode() == "Dark"
        card = _plain(COL_CARD)
        shadow = "#080a0f" if dark else "#b9bfcb"
        border = _plain(COL_ACCENT)
        text = _plain(COL_TEXT)
        muted = _plain(COL_MUTED)
        cv = self.canvas
        cv.configure(bg=card)
        cv.delete("all")
        r = int(12 * s)
        self._round_rect(cv, 2 * s, 4 * s, self.w - 2 * s, self.h - 2 * s, r,
                         fill=shadow, outline="")
        self._round_rect(cv, s, s, self.w - 3 * s, self.h - 4 * s, r,
                         fill=card, outline=border, width=max(1, int(1.5 * s)))

        idx = row.lbl_idx.cget("text")
        key = row.lbl_key.cget("text")
        detail = row.lbl_detail.cget("text")
        note = row.lbl_note.cget("text")
        key = key if len(key) <= 26 else key[:25] + "…"
        line2 = detail + (f"  ·  {note}" if note else "")
        line2 = line2 if len(line2) <= 46 else line2[:45] + "…"
        pad = int(13 * s)
        # Font sizes are in points: Tk already scales them with the screen DPI,
        # so they must NOT be multiplied by ``scale`` a second time.
        cv.create_text((pad, int(7 * s)), anchor="nw", text=idx,
                       font=tkfont.Font(family=FONT_FAMILY, size=9), fill=muted)
        cv.create_text((pad + int(34 * s), int(4 * s)), anchor="nw", text=key,
                       font=tkfont.Font(family=FONT_FAMILY, size=14, weight="bold"),
                       fill=text)
        cv.create_text((pad + int(34 * s), int(27 * s)), anchor="nw", text=line2,
                       font=tkfont.Font(family=FONT_FAMILY, size=9), fill=muted)
        self.canvas.tk.call("raise", str(self.canvas))
        self.move(x_root, y_root)

    def move(self, x_root, y_root):
        """Offset from the pointer, clamped to the main window."""
        x = int(x_root - self.parent.winfo_rootx() + 18 * self.scale)
        y = int(y_root - self.parent.winfo_rooty() + 20 * self.scale)
        x = max(0, min(x, self.parent.winfo_width() - self.w - 4))
        y = max(0, min(y, self.parent.winfo_height() - self.h - 4))
        self.canvas.place(x=x, y=y)

    def hide(self):
        try:
            self.canvas.place_forget()
        except tk.TclError:
            pass

    def destroy(self):
        try:
            self.canvas.destroy()
        except tk.TclError:
            pass


class SequenceHeader(ctk.CTkFrame):
    """One sequence above its steps: start-key chip, name, count, step actions.

    ``set_state`` refreshes the texts in place, so the list can be updated
    without rebuilding every row (CTk label creation / destruction is slow).
    Renaming and the start key live in *Sequence Settings*, not here — the chip
    only reports the key that is bound, it is not a recorder any more.
    """

    def __init__(self, master, seq, fonts, running, on_add_step, on_del_step):
        super().__init__(master, fg_color="transparent")
        self.lbl_hk = ctk.CTkLabel(self, text="", height=27, corner_radius=7,
                                   font=fonts["small"], fg_color="transparent",
                                   text_color=COL_MUTED)
        self.lbl_hk.pack(side="left")

        self.lbl_name = ctk.CTkLabel(self, text="", font=fonts["body"],
                                     text_color=COL_TEXT, anchor="w")
        self.lbl_name.pack(side="left", padx=(10, 8))
        self.lbl_count = ctk.CTkLabel(self, text="", font=fonts["small"],
                                      text_color=COL_MUTED)
        self.lbl_count.pack(side="left")
        self.lbl_run = ctk.CTkLabel(self, text="", font=fonts["small"], text_color=COL_GO)
        self.lbl_run.pack(side="left", padx=(10, 0))

        # Packed right-to-left: Delete Step sits at the far right, then Add Step
        # (accent, same look as “+ Add Sequence”), then its double-click hint.
        ctk.CTkButton(self, text="Delete Step", width=92, height=27, corner_radius=7,
                      font=fonts["small"], fg_color="transparent", border_width=1,
                      border_color=COL_CARD_LINE, text_color=COL_DANGER,
                      hover_color=COL_DANGER_HOVER,
                      command=on_del_step).pack(side="right")
        ctk.CTkButton(self, text="+ Add Step", width=88, height=27, corner_radius=7,
                      font=fonts["small"], fg_color=COL_ACCENT,
                      hover_color=COL_ACCENT_HOVER, text_color="#ffffff",
                      command=on_add_step).pack(side="right", padx=(0, 6))
        ctk.CTkLabel(self, text="Double-click a step to edit",
                     font=fonts["small"], text_color=COL_MUTED).pack(
                         side="right", padx=(0, 8))
        self.set_state(seq, running)

    def set_state(self, seq, running):
        hk = seq.get("hotkey_start")
        label = hk_text(hk) if hk else "No key"
        self.lbl_hk.configure(text=label,
                              width=max(56, min(150, int(len(label) * 7.6) + 20)),
                              fg_color=("#e8f0ff", "#22344d") if hk else "transparent",
                              text_color=COL_ACCENT if hk else COL_MUTED)
        self.lbl_name.configure(text=seq.get("name") or "Sequence")
        n = len(seq.get("steps") or [])
        rounds, gap, delay = sequence_timing(seq)
        parts = [f"{n} step{'' if n == 1 else 's'}",
                 "∞" if rounds <= 0 else f"×{rounds}"]
        if gap:
            parts.append(f"gap {gap} ms")
        if delay:
            parts.append(f"delay {delay} ms")
        self.lbl_count.configure(text=" · ".join(parts))
        self.lbl_run.configure(text="\u25cf running" if running else "")


def _top_hwnd(widget):
    """Win32 handle of a Tk toplevel (the wrapper frame Windows actually moves)."""
    try:
        return user32.GetParent(widget.winfo_id()) or widget.winfo_id()
    except Exception:
        return 0


def _work_area():
    """Usable desktop rectangle, i.e. without the taskbar."""
    rect = wintypes.RECT()
    try:
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def centre_window(window, parent=None):
    """Centre *window* over *parent* (or the work area) and keep it on screen."""
    try:
        window.update_idletasks()
        hwnd = _top_hwnd(window)
        box = wintypes.RECT()
        if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(box)):
            return
        w, h = box.right - box.left, box.bottom - box.top
        if w <= 1 or h <= 1:            # not mapped yet: fall back to the request
            w, h = window.winfo_reqwidth(), window.winfo_reqheight()

        wl, wt, wr, wb = _work_area()
        area = wintypes.RECT()
        if parent is not None and user32.GetWindowRect(_top_hwnd(parent), ctypes.byref(area)):
            left, top, right, bottom = area.left, area.top, area.right, area.bottom
        else:
            left, top, right, bottom = wl, wt, wr, wb

        x = left + (right - left - w) // 2
        y = top + (bottom - top - h) // 2
        x = max(wl, min(x, wr - w))     # never off the usable desktop
        y = max(wt, min(y, wb - h))
        user32.SetWindowPos(hwnd, 0, x, y, 0, 0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
    except Exception:
        pass


class WindowDrag:
    """Press-and-drag on plain parts of a toplevel (the title bar also works).

    Only bound to non-interactive areas — a frame, a caption, the message of a
    prompt — so dragging never fights with text selection in an entry.
    """

    def __init__(self, window):
        self.window = window
        self.hwnd = 0
        self.origin = (0, 0)
        self.press = (0, 0)

    def bind(self, *widgets):
        for widget in widgets:
            widget.bind("<Button-1>", self._start, add="+")
            widget.bind("<B1-Motion>", self._move, add="+")
            widget.bind("<ButtonRelease-1>", self._end, add="+")
        return self

    def _start(self, event):
        box = wintypes.RECT()
        self.hwnd = _top_hwnd(self.window)
        if not self.hwnd or not user32.GetWindowRect(self.hwnd, ctypes.byref(box)):
            self.hwnd = 0
            return
        self.origin = (box.left, box.top)
        self.press = (event.x_root, event.y_root)

    def _move(self, event):
        if not self.hwnd:
            return
        user32.SetWindowPos(self.hwnd, 0,
                            self.origin[0] + event.x_root - self.press[0],
                            self.origin[1] + event.y_root - self.press[1],
                            0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def _end(self, _event=None):
        self.hwnd = 0


# ------------------------------------------------------------------ key HUD overlay
HWND_TOPMOST = wintypes.HWND(-1)
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
LWA_ALPHA = 0x00000002
SWP_NOMOVE, SWP_NOOWNERZORDER = 0x0002, 0x0200
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

try:
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _get_long, _set_long = user32.GetWindowLongPtrW, user32.SetWindowLongPtrW
except AttributeError:  # pragma: no cover - 32-bit Python
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _get_long, _set_long = user32.GetWindowLongW, user32.SetWindowLongW

user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF,
                                              ctypes.c_ubyte, wintypes.DWORD]
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL


class KeyOverlay:
    """Small translucent HUD showing the last key and the stop hotkey.

    The window is borderless, layered, ``WS_EX_NOACTIVATE`` and topmost, so it
    draws over fullscreen game windows without stealing their focus. Games that
    claim the topmost z-order themselves are handled by re-pinning the window
    every 200 ms while it is visible. Each new step replaces the key text and
    restarts a 5-second timer; a timeout hides the window again. A single click
    toggles the run (stop the active sequence / start the last one again) and
    never takes the game's focus. A click that stops a run pins the STOPPED HUD
    on screen with no timer, so it stays until the next click starts a run; a
    hotkey stop instead shows STOPPED for one 5-second window, then hides.

    Dragging is handled by :class:`WindowDrag`; the last position is kept in
    ``ui.json`` so the HUD stays where the user put it across runs. A click is
    told apart from a drag by how far the pointer travels while held.
    """

    WIDTH, HEIGHT = 196, 60       # logical pixels; scaled to physical below
    # Tk font sizes are points and Windows already scales them for DPI. Passing
    # a DPI-multiplied size here makes the text ~3x too large (the stop key was
    # pushed out of the window entirely). Keep them small and fixed.
    KEY_FONT_PT, STOP_FONT_PT = 14, 8
    VISIBLE_MS = 5000       # grace period: time to click the HUD before it hides
    PIN_MS = 200
    ALPHA = 220                   # 0..255 (about 86% opaque)

    def __init__(self, master, ui, on_toggle=None):
        self.ui = ui
        self._on_toggle = on_toggle
        self._hwnd = 0
        self._visible = False
        self._hide_id = None
        self._pin_id = None
        self._dragging = False
        self._press_pos = None
        self._moved = False
        self._stop_text = "Not set"

        # A plain Toplevel, not CTkToplevel: CTk asynchronously re-applies its
        # titlebar colour and can force the window back to "withdrawn" just
        # after we show it. The HUD needs exact, immediate show/hide control.
        try:
            scale = max(1.0, float(master.winfo_fpixels("1i")) / 96.0)
        except Exception:
            scale = 1.0
        self._scale = scale
        w, h = int(self.WIDTH * scale), int(self.HEIGHT * scale)
        self._phys = (w, h)
        self._minimum_w = int(60 * scale)
        self._font_key = tkfont.Font(family=FONT_FAMILY, size=self.KEY_FONT_PT,
                                     weight="bold")
        self._font_stop = tkfont.Font(family=FONT_FAMILY, size=self.STOP_FONT_PT)

        self.win = tk.Toplevel(master, bg="#111722")
        self.win.title("")
        self.win.overrideredirect(True)
        self.win.resizable(False, False)
        self.win.geometry(f"{w}x{h}+0+0")
        self.win.attributes("-topmost", True)
        self.win.withdraw()
        self._style()

        self.lbl_key = tk.Label(
            self.win, text="", anchor="w", bg="#111722", fg="#ffffff",
            font=self._font_key, cursor="hand2")
        self.lbl_key.grid(row=0, column=0, sticky="w",
                          padx=(int(9 * scale), int(6 * scale)),
                          pady=(int(4 * scale), 0))
        self.lbl_stop = tk.Label(
            self.win, text="", anchor="w", bg="#111722", fg="#9fb3cd",
            font=self._font_stop, cursor="hand2")
        self.lbl_stop.grid(row=1, column=0, sticky="w",
                           padx=(int(9 * scale), int(6 * scale)),
                           pady=(0, int(5 * scale)))

        # Tk's bindtags make events on the labels reach the toplevel too, so one
        # binding on the window is enough (and avoids moving twice per drag).
        WindowDrag(self.win).bind(self.win)
        self.win.bind("<Button-1>", self._start_drag, add="+")
        self.win.bind("<B1-Motion>", self._motion, add="+")
        self.win.bind("<ButtonRelease-1>", self._end_drag, add="+")

    def _style(self):
        """Layered + no-activate + tool window, once we have a real HWND."""
        try:
            hwnd = _top_hwnd(self.win)
            if not hwnd:
                return
            self._hwnd = hwnd
            flags = (int(_get_long(hwnd, GWL_EXSTYLE))
                     | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            _set_long(hwnd, GWL_EXSTYLE, flags)
            user32.SetLayeredWindowAttributes(hwnd, 0, self.ALPHA, LWA_ALPHA)
        except Exception:
            pass

    def _target_pos(self):
        """Saved position, or the top-right corner of the work area by default."""
        try:
            _wl, wt, wr, _wb = _work_area()
            vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
            vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
            vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
            w, h = self._phys
            pos = self.ui.get("overlay_pos")
            if pos and len(pos) == 2:
                x, y = int(pos[0]), int(pos[1])
            else:
                x, y = wr - w - 12, wt + 12
            return (max(vx, min(x, vx + vw - w)),
                    max(vy, min(y, vy + vh - h)))
        except Exception:
            return 0, 0

    def _place(self):
        """Win32 placement (Tk's geometry offsets drift under DPI scaling)."""
        try:
            x, y = self._target_pos()
            user32.SetWindowPos(self._hwnd, 0, x, y, 0, 0,
                                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass

    def _pin(self):
        """Keep the HUD above the foreground window, fullscreen games included."""
        if not self._visible or not self._hwnd:
            return
        try:
            user32.SetWindowPos(self._hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                                | SWP_NOOWNERZORDER)
            self._pin_id = self.win.after(self.PIN_MS, self._pin)
        except Exception:
            self._pin_id = None

    def _fit_width(self):
        """Shrink/grow the HUD to the widest line plus the grid padding."""
        if not self._hwnd or not self._visible:
            return
        try:
            pad = int(15 * self._scale)   # padx 9 + 6 logical px
            w = max(self._font_key.measure(self.lbl_key.cget("text")),
                    self._font_stop.measure(self.lbl_stop.cget("text"))) + pad
            w = max(self._minimum_w, int(w))
            h = self._phys[1]
            user32.SetWindowPos(self._hwnd, 0, 0, 0, w, h,
                                SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)
            self._phys = (w, h)
        except Exception:
            pass

    def _first_show_ready(self):
        """Tk has finished mapping: size, place and show the HUD."""
        if not self._visible:
            return
        self._fit_width()
        self._place()
        try:
            user32.SetLayeredWindowAttributes(self._hwnd, 0, self.ALPHA, LWA_ALPHA)
        except Exception:
            pass

    def _start_drag(self, event=None):
        self._dragging = True
        self._moved = False
        self._press_pos = (event.x_root, event.y_root) if event is not None else None

    def _motion(self, event=None):
        """Flag a real drag so the matching release does not count as a click."""
        if event is not None and self._press_pos:
            dx = abs(event.x_root - self._press_pos[0])
            dy = abs(event.y_root - self._press_pos[1])
            if dx + dy > 4:
                self._moved = True

    def _end_drag(self, _event=None):
        self._dragging = False
        clicked = self._press_pos is not None and not self._moved
        self._press_pos = None
        if clicked and self._on_toggle is not None:
            try:
                self._on_toggle()
            except Exception:
                pass
        else:
            self._save_pos()

    def _hide_timeout(self):
        # A drag must not be cut short by the 5-second timer.
        if self._dragging:
            self._arm_hide()
        else:
            self.hide()

    def _cancel_hide(self):
        if self._hide_id is not None:
            try:
                self.win.after_cancel(self._hide_id)
            except Exception:
                pass
            self._hide_id = None

    def _arm_hide(self):
        self._cancel_hide()
        self._hide_id = self.win.after(self.VISIBLE_MS, self._hide_timeout)

    def _present(self, key_text, stop_line, timeout=True):
        """Show (or refresh) the HUD. With timeout=False it stays until hidden."""
        try:
            self.lbl_key.configure(text=key_text or "…")
            self.lbl_stop.configure(text=stop_line)
            self._fit_width()
            if not self._visible:
                self.win.deiconify()
                self._visible = True
                self._style()          # HWND is only final once the window is mapped
                # Tk applies its own geometry while mapping. Stay transparent
                # until that happens, then place exactly with Win32 and fade in.
                try:
                    user32.SetLayeredWindowAttributes(self._hwnd, 0, 0, LWA_ALPHA)
                except Exception:
                    pass
                self.win.after(30, self._first_show_ready)
                self._pin()
            if timeout:
                self._arm_hide()
            else:
                self._cancel_hide()    # pinned: no auto-hide countdown
        except tk.TclError:
            pass

    def show(self, key_text, stop_text=None):
        """Show the key being sent (or … while a run starts) and restart the timer."""
        if stop_text is not None:
            self._stop_text = stop_text
        self._present(key_text, f"Stop  {self._stop_text or 'Not set'}")

    def show_stopped(self, stop_text=None, pin=False):
        """Show STOPPED. Pinned stays on screen; otherwise hides after 5 s."""
        if stop_text is not None:
            self._stop_text = stop_text
        self._present("STOPPED", "Click to Start / Stop", timeout=not pin)

    def is_visible(self):
        """True while the HUD is on screen (running, resting or pinned)."""
        return bool(self._visible)

    def hide(self):
        """Cancel the countdown / pin loop and withdraw the HUD."""
        for attr in ("_hide_id", "_pin_id"):
            timer = getattr(self, attr)
            if timer is not None:
                try:
                    self.win.after_cancel(timer)
                except Exception:
                    pass
                setattr(self, attr, None)
        if self._visible:
            self._visible = False
            try:
                self.win.withdraw()
            except tk.TclError:
                pass

    def _save_pos(self, _event=None):
        try:
            box = wintypes.RECT()
            if self._hwnd and user32.GetWindowRect(self._hwnd, ctypes.byref(box)):
                self.ui["overlay_pos"] = [box.left, box.top]
                _save_ui(self.ui)
        except Exception:
            pass

    def destroy(self):
        self.hide()
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def ask_text(parent, title, prompt, initial=""):
    """Small input dialog (CTk ships no prompt dialog with a default value)."""
    dlg = ctk.CTkToplevel(parent)
    dlg.title(title)
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.grid_columnconfigure(0, weight=1)

    dlg.geometry("380x168")             # size only: centred once it is laid out
    dlg.after(60, lambda: centre_window(dlg, parent))

    lbl_prompt = ctk.CTkLabel(dlg, text=prompt, font=(FONT_FAMILY, 13), anchor="w",
                              text_color=COL_TEXT)
    lbl_prompt.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 6))
    WindowDrag(dlg).bind(lbl_prompt)
    var = tk.StringVar(value=initial)
    entry = ctk.CTkEntry(dlg, textvariable=var, height=32, font=(FONT_FAMILY, 13))
    entry.grid(row=1, column=0, sticky="ew", padx=20)
    out = {"value": None}

    def _ok(*_args):
        name = var.get().strip()
        if not name:
            dlg.bell()
            return
        out["value"] = name
        dlg.destroy()

    bar = ctk.CTkFrame(dlg, fg_color="transparent")
    bar.grid(row=2, column=0, sticky="e", padx=20, pady=16)
    ctk.CTkButton(bar, text="Cancel", width=82, height=30, font=(FONT_FAMILY, 13),
                  corner_radius=8, fg_color="transparent", border_width=1,
                  border_color=COL_CARD_LINE, text_color=COL_TEXT, hover_color=COL_GHOST_HOVER,
                  command=dlg.destroy).pack(side="left", padx=(0, 8))
    ctk.CTkButton(bar, text="OK", width=82, height=30, font=(FONT_FAMILY, 13),
                  corner_radius=8, fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                  text_color="#ffffff", command=_ok).pack(side="left")

    dlg.bind("<Return>", _ok)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _grab():
        try:
            dlg.grab_set()
            entry.focus_set()
            entry.select_range(0, "end")
        except Exception:
            pass

    dlg.after(120, _grab)
    dlg.wait_window()
    return out["value"]


def ask_confirm(parent, title, message, ok_text="OK", danger=True):
    """Yes/no dialog drawn in the app style (the native box ignores the theme)."""
    dlg = ctk.CTkToplevel(parent)
    dlg.title(title)
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.configure(fg_color=("#f2f4f7", "#101218"))
    dlg.grid_columnconfigure(0, weight=1)
    dlg.withdraw()          # shown only once it has been centred, so it never
                            # flashes at the default corner first

    lbl_msg = ctk.CTkLabel(dlg, text=message, font=(FONT_FAMILY, 13), text_color=COL_TEXT,
                           justify="left", anchor="w", wraplength=300)
    lbl_msg.grid(row=0, column=0, sticky="ew", padx=22, pady=(20, 14))
    WindowDrag(dlg).bind(lbl_msg)

    out = {"ok": False}

    def _yes(*_args):
        out["ok"] = True
        dlg.destroy()

    bar = ctk.CTkFrame(dlg, fg_color="transparent")
    bar.grid(row=1, column=0, sticky="e", padx=20, pady=(0, 16))
    ctk.CTkButton(bar, text=ok_text, width=88, height=32, font=(FONT_FAMILY, 13),
                  corner_radius=8,
                  fg_color=COL_DANGER if danger else COL_ACCENT,
                  hover_color=("#b91c1c", "#ef4444") if danger else COL_ACCENT_HOVER,
                  text_color="#ffffff", command=_yes).pack(side="left", padx=(0, 8))
    ctk.CTkButton(bar, text="Cancel", width=88, height=32, font=(FONT_FAMILY, 13),
                  corner_radius=8, fg_color="transparent", border_width=1,
                  border_color=COL_CARD_LINE, text_color=COL_TEXT,
                  hover_color=COL_GHOST_HOVER, command=dlg.destroy).pack(side="left")

    dlg.bind("<Return>", _yes)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _place():
        try:
            dlg.deiconify()
        except tk.TclError:
            return
        centre_window(dlg, parent)
        try:
            dlg.grab_set()
            dlg.focus_set()
        except tk.TclError:
            pass

    dlg.after(60, _place)
    dlg.wait_window()
    return out["ok"]


# ------------------------------------------------------------------ hotkey picker
class HotkeyPicker(ctk.CTkFrame):
    """Modifier + Key — the one way a hotkey is set anywhere in the app.

    It is the step editor's pair of drop-downs applied to a global hotkey (in
    the opposite order: modifier first, key second), so binding a key never
    depends on pressing it at the right moment: no recording state, no
    keyboard hook, no “Esc cancels”, and the list of names is the same one the
    steps use. Each drop-down has its own label. ``on_change()`` fires when the
    pair changes; the caller validates it and calls ``set`` again to put the
    old pair back when the key is already taken.
    """

    def __init__(self, master, font, initial=None, on_change=None,
                 key_width=132, mod_width=132, label_font=None):
        super().__init__(master, fg_color="transparent")
        self._on_change = on_change
        self._syncing = False
        lbl_font = label_font or font
        ctk.CTkLabel(self, text="Modifier", font=lbl_font, text_color=COL_MUTED,
                     anchor="w").pack(side="left", padx=(0, 6))
        self.cb_mod = ScrollCombo(self, values=list(HK_MOD_NAMES), width=mod_width,
                                  height=32, font=font, dropdown_font=font)
        self.cb_mod.pack(side="left")
        ctk.CTkLabel(self, text="Key", font=lbl_font, text_color=COL_MUTED,
                     anchor="w").pack(side="left", padx=(6, 6))
        self.cb_key = ScrollCombo(self, values=list(HOTKEY_KEY_NAMES), width=key_width,
                                  height=32, font=font, dropdown_font=font)
        self.cb_key.pack(side="left")
        self.set(initial)
        self.cb_key.configure(command=self._changed)
        self.cb_mod.configure(command=self._changed)

    def get(self):
        """The hotkey the pair stands for — None for *Not set*."""
        return hk_from_choice(self.cb_key.get(), self.cb_mod.get())

    def set(self, hk):
        """Show *hk* without firing ``on_change`` (CTk-style silent update)."""
        key, mod = hk_choice(hk) or (NOT_SET, "None")
        was = self._syncing
        self._syncing = True
        try:
            self.cb_key.set(key)
            self.cb_mod.set(mod)
        finally:
            self._syncing = was

    def _changed(self, _value=None):
        # ScrollCombo._select() passes the picked value to its command.
        if self._syncing or self._on_change is None:
            return
        self._on_change()


def edit_step_dialog(parent, sequences, index, fonts, on_sync=None):
    """Popup editor for one step, in the context of the whole group.

    The sequence shown in the list is the flattened one (every sequence, in
    order), so Prev / Next walks straight across sequence borders. The
    *Sequence* drop-down moves the step being edited into another sequence —
    the same move the drag in the main list performs.

    Editing is live: leaving a field or picking a drop-down value writes the
    step straight away, so OK simply closes the window.

    ``on_sync(flat_index)`` is called on every change so the caller's list can
    follow along while the dialog is still open.

    Returns ``{"changed": bool, "index": int, "messages": [str]}``.
    """

    def flat():
        out = []
        for seq in sequences:
            for j in range(len(seq.get("steps") or [])):
                out.append((seq, j))
        return out

    def index_of(seq, j):
        """Flat index of (sequence, position) — identity, not equality."""
        n = 0
        for s in sequences:
            if s is seq:
                return n + j
            n += len(s.get("steps") or [])
        return 0

    def seq_name(seq):
        return seq.get("name") or "Sequence"

    state = {"i": 0, "changed": False, "messages": []}
    syncing = {"on": False}
    started = flat()
    state["i"] = max(0, min(index, len(started) - 1)) if started else 0

    def _notify():
        if on_sync is not None:
            try:
                on_sync(state["i"])
            except Exception:
                pass

    dlg = ctk.CTkToplevel(parent)
    dlg.title("Edit Step")
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.configure(fg_color=("#f2f4f7", "#101218"))
    dlg.grid_columnconfigure(0, weight=1)
    dlg.withdraw()

    head = ctk.CTkFrame(dlg, fg_color="transparent")
    head.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
    head.grid_columnconfigure(1, weight=1)
    lbl_head = ctk.CTkLabel(head, text="", font=fonts["key"], text_color=COL_TEXT,
                            anchor="w")
    lbl_head.grid(row=0, column=0, sticky="w")
    lbl_hint = ctk.CTkLabel(head, text="Alt+\u2190 / Alt+\u2192 switches steps",
                            font=fonts["small"], text_color=COL_MUTED, anchor="e")
    lbl_hint.grid(row=0, column=1, sticky="e")

    # ---- which sequence the step belongs to
    seqrow = ctk.CTkFrame(dlg, fg_color="transparent")
    seqrow.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 8))
    ctk.CTkLabel(seqrow, text="Sequence", font=fonts["small"], text_color=COL_MUTED,
                 anchor="w").pack(side="left", padx=(0, 8))
    cb_seq = ScrollCombo(seqrow, values=[seq_name(s) for s in sequences],
                         width=196, height=32, font=fonts["body"],
                         dropdown_font=fonts["body"], corner_radius=8,
                         fg_color=("#ffffff", "#22262f"), border_color=COL_CARD_LINE,
                         button_color=("#e8ebf0", "#2f3542"),
                         button_hover_color=("#dde2ea", "#3a4152"),
                         text_color=COL_TEXT)
    cb_seq.pack(side="left")
    ctk.CTkLabel(seqrow, text="moving it here changes the sequence",
                 font=fonts["small"], text_color=COL_MUTED).pack(side="left", padx=(10, 0))

    card = ctk.CTkFrame(dlg, corner_radius=14, fg_color=COL_CARD,
                        border_width=1, border_color=COL_CARD_LINE)
    card.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
    for col in range(3):
        card.grid_columnconfigure(col, weight=1, uniform="step")

    def label(text, row, col, colspan=1):
        ctk.CTkLabel(card, text=text, font=fonts["small"], text_color=COL_MUTED,
                     anchor="w").grid(row=row, column=col, columnspan=colspan,
                                      sticky="ew", padx=(10, 4), pady=(8, 2))

    def pad(col):
        return (10, 4) if col == 0 else ((5, 4) if col == 1 else (5, 10))

    field_kw = {"height": 32, "font": fonts["body"], "corner_radius": 8,
                "border_color": COL_CARD_LINE, "fg_color": ("#ffffff", "#22262f")}

    label("Key", 0, 0)
    label("Modifier", 0, 1)
    label("Hold ms", 0, 2)
    cb_key = ScrollCombo(card, values=keys.KEY_NAMES, width=130, height=32,
                         font=fonts["body"], dropdown_font=fonts["body"])
    cb_key.grid(row=1, column=0, sticky="ew", padx=pad(col=0))
    cb_mod = ScrollCombo(card, values=list(keys.MOD_COMBOS), width=130, height=32,
                         font=fonts["body"], dropdown_font=fonts["body"])
    cb_mod.grid(row=1, column=1, sticky="ew", padx=pad(col=1))
    e_hold = ctk.CTkEntry(card, **field_kw)
    e_hold.grid(row=1, column=2, sticky="ew", padx=pad(col=2))

    label("Wait ms", 2, 0)
    label("Jitter ± ms", 2, 1)
    label("Repeat × (1–10000)", 2, 2)
    e_wait = ctk.CTkEntry(card, **field_kw)
    e_wait.grid(row=3, column=0, sticky="ew", padx=pad(col=0))
    e_jitter = ctk.CTkEntry(card, **field_kw)
    e_jitter.grid(row=3, column=1, sticky="ew", padx=pad(col=1))
    e_repeat = ctk.CTkEntry(card, **field_kw)
    e_repeat.grid(row=3, column=2, sticky="ew", padx=pad(col=2))
    label("Note", 4, 0)
    e_note = ctk.CTkEntry(card, **field_kw)
    e_note.grid(row=5, column=0, columnspan=3, sticky="ew", padx=(10, 10), pady=(0, 8))

    def _num(entry, default, lo, hi):
        try:
            value = int(str(entry.get()).strip() or default)
        except (ValueError, tk.TclError):
            value = default
        return max(lo, min(hi, value))

    def _collect():
        return {
            "key": cb_key.get() if cb_key.get() in keys.KEY_NAMES else keys.KEY_NAMES[0],
            "mods": cb_mod.get() if cb_mod.get() in keys.MOD_COMBOS else "None",
            "hold_ms": _num(e_hold, 40, 0, 5000),
            "wait_ms": _num(e_wait, 300, 0, 600000),
            "jitter_ms": _num(e_jitter, 0, 0, 60000),
            "repeat": _num(e_repeat, 1, 1, MAX_STEP_REPEAT),
            "note": e_note.get().strip()[:60],
        }

    def _current():
        entries = flat()
        if not entries:
            return None, 0
        state["i"] = max(0, min(state["i"], len(entries) - 1))
        return entries[state["i"]]

    def _commit(live=False):
        seq, j = _current()
        if seq is None:
            return
        step = _collect()
        if step != seq["steps"][j]:
            seq["steps"][j] = step
            state["changed"] = True
            if not live:
                state["messages"].append(
                    f"{seq_name(seq)} · step {j + 1} updated — {step['key']}, "
                    f"×{step['repeat']}, hold {step['hold_ms']} ms, "
                    f"wait {step['wait_ms']} ms")
            _notify()

    def _commit_now(_event=None):
        try:
            _commit(live=True)
        except tk.TclError:
            pass
        return None

    cb_key.configure(command=_commit_now)
    cb_mod.configure(command=_commit_now)
    for _entry in (e_hold, e_wait, e_jitter, e_repeat, e_note):
        _entry.bind("<FocusOut>", _commit_now, add="+")

    def _load(i, focus=True):
        entries = flat()
        if not entries:
            return
        i = max(0, min(i, len(entries) - 1))
        state["i"] = i
        seq, j = entries[i]
        lbl_head.configure(text=f"{seq_name(seq)} · step {j + 1} / {len(seq['steps'])}")
        syncing["on"] = True
        try:
            cb_seq.set(seq_name(seq))
        finally:
            syncing["on"] = False
        step = seq["steps"][j]
        key = step.get("key")
        cb_key.set(key if key in keys.KEY_NAMES else keys.KEY_NAMES[0])
        mods = step.get("mods")
        cb_mod.set(mods if mods in keys.MOD_COMBOS else "None")
        for entry, value in ((e_hold, step.get("hold_ms", 40)),
                             (e_wait, step.get("wait_ms", 0)),
                             (e_jitter, step.get("jitter_ms", 0)),
                             (e_repeat, _step_repeat(step))):
            entry.delete(0, "end")
            entry.insert(0, str(int(value or 0)))
        e_note.delete(0, "end")
        e_note.insert(0, step.get("note", ""))
        btn_prev.configure(state="normal" if i > 0 else "disabled")
        btn_next.configure(state="normal" if i < len(entries) - 1 else "disabled")
        if focus:
            try:
                e_hold.focus_set()
                e_hold.select_range(0, "end")
            except tk.TclError:
                pass
        _notify()

    def _go(delta):
        _commit()
        target = state["i"] + delta
        if not (0 <= target < len(flat())):
            dlg.bell()
            return
        _load(target)

    def _move_to(name):
        if syncing["on"]:
            return
        _commit(live=True)
        seq, j = _current()
        if seq is None:
            return
        target = next((s for s in sequences if seq_name(s) == name), None)
        if target is None or target is seq:
            return
        step = seq["steps"].pop(j)
        target["steps"].append(step)
        state["changed"] = True
        state["messages"].append(f"Moved a step from “{seq_name(seq)}” into “{name}”")
        state["i"] = index_of(target, len(target["steps"]) - 1)
        _load(state["i"], focus=False)

    cb_seq.configure(command=_move_to)

    def _new():
        _commit()
        seq, j = _current()
        if seq is None:
            seq, at = sequences[0], 0
        else:
            at = j + 1
        ref = seq["steps"][at - 1] if at > 0 else None
        seq["steps"].insert(at, new_step(ref))
        state["changed"] = True
        state["messages"].append(f"Inserted a step into “{seq_name(seq)}”")
        _load(index_of(seq, at))

    def _delete():
        seq, j = _current()
        if seq is None:
            return
        step = seq["steps"][j]
        mods = step.get("mods", "None")
        name = f"{mods} + {step.get('key', '')}" if mods and mods != "None" else step.get("key", "")
        if not ask_confirm(dlg, "Delete Step",
                           f"Delete step {j + 1} of “{seq_name(seq)}” ({name})?\n\n"
                           f"This cannot be undone.", ok_text="Delete"):
            try:
                dlg.grab_set()
            except tk.TclError:
                pass
            return
        seq["steps"].pop(j)
        state["changed"] = True
        state["messages"].append(f"Deleted a step from “{seq_name(seq)}” ({step.get('key')})")
        if not flat():
            _notify()
            dlg.destroy()
            return
        _load(min(state["i"], len(flat()) - 1))

    def _close(*_args):
        _commit(live=True)
        dlg.destroy()

    def ghost(master, text, cmd, width=68, text_color=COL_TEXT):
        return ctk.CTkButton(master, text=text, command=cmd, width=width, height=32,
                             font=fonts["body"], corner_radius=8, fg_color="transparent",
                             border_width=1, border_color=COL_CARD_LINE,
                             text_color=text_color, hover_color=COL_GHOST_HOVER)

    bar = ctk.CTkFrame(dlg, fg_color="transparent")
    bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))
    bar.grid_columnconfigure(0, weight=1)   # spacer: keep the whole bar right-aligned

    nav = ctk.CTkFrame(bar, fg_color="transparent")
    nav.grid(row=0, column=0, sticky="e")
    btn_prev = ghost(nav, "\u2190 Prev", lambda: _go(-1), 74)
    btn_prev.pack(side="left")
    btn_next = ghost(nav, "Next \u2192", lambda: _go(1), 74)
    btn_next.pack(side="left", padx=(8, 0))
    ghost(nav, "New", _new, 58).pack(side="left", padx=(18, 0))
    ghost(nav, "Delete", _delete, 66, text_color=COL_DANGER).pack(side="left", padx=(8, 0))
    ok_button(bar, _close).grid(row=0, column=1, padx=(8, 0))

    dlg.protocol("WM_DELETE_WINDOW", _close)
    dlg.bind("<Return>", _close)
    dlg.bind("<Escape>", _close)
    dlg.bind("<Alt-Left>", lambda _e: _go(-1))
    dlg.bind("<Alt-Right>", lambda _e: _go(1))

    _load(state["i"], focus=False)

    drag = WindowDrag(dlg)
    drag.bind(head, lbl_head, lbl_hint, seqrow, card)
    drag.bind(*[w for w in card.winfo_children() if isinstance(w, ctk.CTkLabel)])

    def _place():
        try:
            dlg.deiconify()
        except tk.TclError:
            return
        centre_window(dlg, parent)
        try:
            dlg.grab_set()
            e_hold.focus_set()
            e_hold.select_range(0, "end")
        except tk.TclError:
            pass

    dlg.after(80, _place)
    dlg.wait_window()
    return {"changed": state["changed"], "index": state["i"],
            "messages": state["messages"]}


def sequence_settings_dialog(parent, sequences, index, fonts,
                             check_name=None, check_hotkey=None, check_delete=None,
                             on_sync=None, on_hotkey=None):
    """Name, start key and run timing of the sequences in one group.

    It walks the group the way the step editor walks its steps: *← Prev* /
    *Next →* (or ``Alt+←`` / ``Alt+→``) switch sequences without closing the
    window, *New* inserts a sequence right after the current one and *Delete*
    removes it (only after a confirm). Every field is written as soon as it
    changes, so OK simply closes the window and moving on never loses an
    edit.

    Timing is per sequence: ``rounds`` (0 = ∞, loop until the stop key),
    ``loop_gap_ms`` (pause between two rounds) and ``start_delay_ms`` (time to
    switch back to the game before the first key).

    ``check_name(name, seq)`` / ``check_hotkey(hk, seq)`` return an error
    message or None; ``check_delete(seq)`` vetoes dropping a running sequence.
    ``on_sync(index)`` is called on every change so the caller's list can
    follow along while the dialog is still open — the same live mirror the
    step editor gets. ``on_hotkey()`` lets the caller register / persist a
    freshly picked start key without waiting for the dialog to close.

    Returns ``{"changed": bool, "index": int, "messages": [str]}``.
    """
    if not sequences:
        return {"changed": False, "index": 0, "messages": []}

    def seq_name(seq):
        return seq.get("name") or "Sequence"

    state = {"i": max(0, min(index, len(sequences) - 1)), "changed": False,
             "messages": [], "summarised": False}
    syncing = {"on": False}
    # Identity + snapshot of every sequence as it was on open: the log lines
    # are derived from this diff at close time instead of one line per
    # keystroke. The tuples keep the original objects alive, so ``is`` stays a
    # safe test even after a sequence has been dropped.
    fields = ("name", "hotkey_start", "rounds", "loop_gap_ms", "start_delay_ms")
    original = [(seq, {key: clone(seq.get(key)) for key in fields})
                for seq in sequences]

    dlg = ctk.CTkToplevel(parent)
    dlg.title("Sequence Settings")
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.configure(fg_color=("#f2f4f7", "#101218"))
    dlg.grid_columnconfigure(0, weight=1)
    dlg.withdraw()

    head = ctk.CTkFrame(dlg, fg_color="transparent")
    head.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 6))
    head.grid_columnconfigure(1, weight=1)
    lbl_head = ctk.CTkLabel(head, text="Sequence Settings", font=fonts["key"],
                            text_color=COL_TEXT, anchor="w")
    lbl_head.grid(row=0, column=0, sticky="w")
    lbl_hint = ctk.CTkLabel(head, text="Alt+\u2190 / Alt+\u2192 switches sequences",
                            font=fonts["small"], text_color=COL_MUTED, anchor="e")
    lbl_hint.grid(row=0, column=1, sticky="e", padx=(14, 0))

    card = ctk.CTkFrame(dlg, corner_radius=14, fg_color=COL_CARD,
                        border_width=1, border_color=COL_CARD_LINE)
    card.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))
    card.grid_columnconfigure(1, weight=1)

    def _cur():
        if not sequences:
            return None
        state["i"] = max(0, min(state["i"], len(sequences) - 1))
        return sequences[state["i"]]

    def _notify():
        """Let the caller's list follow the sequence being edited, live."""
        if on_sync is None:
            return
        try:
            on_sync(state["i"])
        except Exception:
            pass

    def _report(text):
        lbl_err.configure(text=text)

    def _check_hk(hk):
        seq = _cur()
        if check_hotkey is None or seq is None:
            return None
        return check_hotkey(hk, seq)

    def _hotkey_changed():
        """A freshly picked key is written into the sequence right away."""
        if syncing["on"]:
            return
        seq = _cur()
        if seq is None:
            return
        hk = pick.get()
        if hk_sig(hk) == hk_sig(seq.get("hotkey_start")):
            return
        err = _check_hk(hk)
        if err:                          # taken: keep the bound key on screen
            _report(err)
            pick.set(seq.get("hotkey_start"))
            return
        seq["hotkey_start"] = hk
        state["changed"] = True
        _report("")
        _notify()
        if on_hotkey is not None:        # the new key is live before closing
            on_hotkey()

    def label(text, row):
        ctk.CTkLabel(card, text=text, font=fonts["small"], text_color=COL_MUTED,
                     anchor="w").grid(row=row, column=0, sticky="w", padx=(14, 10),
                                      pady=(14 if row == 0 else 8, 4))

    seq0 = sequences[state["i"]]
    label("Name", 0)
    e_name = ctk.CTkEntry(card, height=32, font=fonts["body"], corner_radius=8,
                          border_color=COL_CARD_LINE, fg_color=("#ffffff", "#22262f"))
    e_name.grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=(14, 4))
    e_name.insert(0, seq0.get("name") or "Sequence")

    label("Start key", 1)
    pick = HotkeyPicker(card, fonts["body"], initial=seq0.get("hotkey_start"),
                        on_change=_hotkey_changed, label_font=fonts["small"])
    pick.grid(row=1, column=1, sticky="w", padx=(0, 14), pady=(8, 4))

    def entry(row, width=None):
        e = ctk.CTkEntry(card, height=32, font=fonts["body"], corner_radius=8,
                         border_color=COL_CARD_LINE, fg_color=("#ffffff", "#22262f"))
        if width:
            e.configure(width=width)
        e.grid(row=row, column=1, sticky="w" if width else "ew", padx=(0, 14))
        return e

    def timing(seq, key, default):
        try:
            return max(0, int(seq.get(key, default) or 0))
        except (TypeError, ValueError):
            return default

    rounds = timing(seq0, "rounds", 1)
    label("Rounds", 2)
    e_rounds = entry(2, 130)
    e_rounds.insert(0, "∞" if rounds <= 0 else str(rounds))
    ctk.CTkLabel(card, text="0 or ∞ = repeat until the stop key",
                 font=fonts["small"], text_color=COL_MUTED, anchor="w").grid(
                     row=3, column=1, sticky="w", padx=(0, 14))

    label("Loop gap ms", 4)
    e_gap = entry(4, 130)
    e_gap.insert(0, str(timing(seq0, "loop_gap_ms", 0)))

    label("Delay ms", 5)
    e_delay = entry(5, 130)
    e_delay.insert(0, str(timing(seq0, "start_delay_ms", 0)))
    ctk.CTkLabel(card, text="Loop gap = pause between two rounds · Delay = time to switch "
                            "back to the game before the first key",
                 font=fonts["small"], text_color=COL_MUTED, anchor="w", justify="left",
                 wraplength=360).grid(row=6, column=0, columnspan=2, sticky="w",
                                      padx=14, pady=(6, 0))

    lbl_err = ctk.CTkLabel(card, text="", font=fonts["small"], text_color=COL_DANGER,
                           anchor="w", height=16)
    lbl_err.grid(row=7, column=0, columnspan=2, sticky="w", padx=14, pady=(8, 4))

    ctk.CTkLabel(card, text="Start keys must stay unique inside this profile (the stop key "
                            "is shared by its sequences) — other profiles may reuse "
                            "the same key.",
                 font=fonts["small"], text_color=COL_MUTED, anchor="w", justify="left",
                 wraplength=370).grid(row=8, column=0, columnspan=2, sticky="w",
                                      padx=14, pady=(0, 14))

    def ghost(master, text, cmd, width=68, text_color=COL_TEXT):
        return ctk.CTkButton(master, text=text, command=cmd, width=width, height=32,
                             font=fonts["body"], corner_radius=8, fg_color="transparent",
                             border_width=1, border_color=COL_CARD_LINE,
                             text_color=text_color, hover_color=COL_GHOST_HOVER)

    # The fields are live: OK, `Esc`, `Enter` or the close box all dismiss
    # the dialog through the same `_close`, exactly like the step editor.
    bar = ctk.CTkFrame(dlg, fg_color="transparent")
    bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))
    bar.grid_columnconfigure(0, weight=1)   # spacer: keep the whole bar right-aligned

    nav = ctk.CTkFrame(bar, fg_color="transparent")
    nav.grid(row=0, column=0, sticky="e")
    btn_prev = ghost(nav, "\u2190 Prev", lambda: _go(-1), 74)
    btn_prev.pack(side="left")
    btn_next = ghost(nav, "Next \u2192", lambda: _go(1), 74)
    btn_next.pack(side="left", padx=(8, 0))
    ghost(nav, "New", lambda: _new(), 58).pack(side="left", padx=(18, 0))
    ghost(nav, "Delete", lambda: _delete(), 66, text_color=COL_DANGER).pack(
        side="left", padx=(8, 0))
    ok_button(bar, lambda: _close()).grid(row=0, column=1, padx=(8, 0))

    # ---------------------------------------------------------- live editing
    def _touch():
        """Header: which sequence of how many is on screen — and tell the caller."""
        seq = _cur()
        if seq is None:
            return
        lbl_head.configure(text=f"{seq_name(seq)} · {state['i'] + 1} / {len(sequences)}")
        _notify()

    def _ms(entry_widget, field):
        raw = entry_widget.get().strip()
        try:
            return max(0, min(MAX_TIMING_MS, int(raw or 0)))
        except ValueError:
            raise ValueError(field)

    def _collect():
        """The four typed values, or an error message."""
        name = e_name.get().strip()[:24]
        if not name:
            return "Give the sequence a name."
        seq = _cur()
        if check_name is not None and seq is not None:
            err = check_name(name, seq)
            if err:
                return err
        raw = e_rounds.get().strip().lower()
        if raw in ("", "1"):
            rounds = 1
        elif raw in ("∞", "inf", "infinite", "unlimited"):
            rounds = 0
        else:
            try:
                rounds = int(raw)
            except ValueError:
                return "Rounds must be a number, blank, or ∞."
            rounds = 0 if rounds <= 0 else min(MAX_ROUNDS, rounds)
        try:
            gap = _ms(e_gap, "Loop gap")
            delay = _ms(e_delay, "Delay")
        except ValueError as exc:
            return f"{exc} must be a whole number of milliseconds."
        return {"name": name, "rounds": rounds, "loop_gap_ms": gap,
                "start_delay_ms": delay}

    def _commit(bell=True):
        """Write the fields into the current sequence; returns an error or None."""
        if syncing["on"]:
            return None
        seq = _cur()
        if seq is None:
            return None
        data = _collect()
        if isinstance(data, str):
            _report(data)
            if bell:
                try:
                    dlg.bell()
                except tk.TclError:
                    pass
            return data
        _report("")
        if any(seq.get(key) != value for key, value in data.items()):
            seq.update(data)
            state["changed"] = True
            _touch()
        return None

    def _commit_soon(_event=None):
        try:
            _commit(bell=False)
        except tk.TclError:
            pass
        return None

    for _field in (e_name, e_rounds, e_gap, e_delay):
        _field.bind("<FocusOut>", _commit_soon, add="+")

    def _load(i, focus=True):
        if not sequences:
            dlg.destroy()
            return
        state["i"] = max(0, min(i, len(sequences) - 1))
        seq = sequences[state["i"]]
        syncing["on"] = True
        try:
            e_name.delete(0, "end")
            e_name.insert(0, seq_name(seq))
            pick.set(seq.get("hotkey_start"))
            rounds = timing(seq, "rounds", 1)
            for widget, text in (
                    (e_rounds, "∞" if rounds <= 0 else str(rounds)),
                    (e_gap, str(timing(seq, "loop_gap_ms", 0))),
                    (e_delay, str(timing(seq, "start_delay_ms", 0)))):
                widget.delete(0, "end")
                widget.insert(0, text)
        finally:
            syncing["on"] = False
        _report("")
        btn_prev.configure(state="normal" if state["i"] > 0 else "disabled")
        btn_next.configure(
            state="normal" if state["i"] < len(sequences) - 1 else "disabled")
        _touch()
        if focus:
            try:
                e_name.focus_set()
                e_name.select_range(0, "end")
            except tk.TclError:
                pass

    def _leave():
        """Save the current fields, noting a refusal so the log explains it."""
        err = _commit(bell=False)
        if err:
            seq = _cur()
            state["messages"].append(
                f"“{seq_name(seq) if seq else 'this sequence'}”: {err} "
                f"The change was not saved.")
        return err

    def _go(delta):
        _leave()
        target = state["i"] + delta
        if not (0 <= target < len(sequences)):
            try:
                dlg.bell()
            except tk.TclError:
                pass
            return
        _load(target, focus=False)

    def _new():
        _leave()
        at = state["i"] + 1 if sequences else 0
        taken = {s.get("name") or "" for s in sequences}
        n = len(sequences) + 1
        while f"Sequence {n}" in taken:
            n += 1
        used = {s.get("id") for s in sequences}
        sequences.insert(at, new_sequence(f"Sequence {n}", None,
                                         unique_id(used, "s")))
        state["changed"] = True
        _load(at)

    def _delete():
        seq = _cur()
        if seq is None:
            return
        if check_delete is not None:
            err = check_delete(seq)
            if err:
                _report(err)
                try:
                    dlg.bell()
                except tk.TclError:
                    pass
                return
        n = len(seq.get("steps") or [])
        ok = ask_confirm(dlg, "Delete Sequence",
                         f"Delete sequence “{seq_name(seq)}” and its {n} step"
                         f"{'' if n == 1 else 's'}?\n\nThis cannot be undone.",
                         ok_text="Delete")
        try:                            # the confirm took the grab away
            dlg.grab_set()
        except tk.TclError:
            pass
        if not ok:
            return
        i = state["i"]
        sequences.pop(i)
        state["changed"] = True
        if not sequences:
            _summarise()
            dlg.destroy()
            return
        _load(min(i, len(sequences) - 1), focus=False)

    # ------------------------------------------------------------- log digest
    def _describe(seq):
        rounds = timing(seq, "rounds", 1)
        rounds_desc = "∞ rounds" if rounds <= 0 else f"{rounds} rounds"
        return (f"start {hk_text(seq.get('hotkey_start'))} · {rounds_desc} · "
                f"gap {timing(seq, 'loop_gap_ms', 0)} ms · "
                f"delay {timing(seq, 'start_delay_ms', 0)} ms")

    def _summarise():
        """One log line per sequence that actually differs from the snapshot."""
        if state["summarised"]:
            return
        state["summarised"] = True
        alive = list(sequences)
        for seq, snap in original:
            if not any(seq is live for live in alive):
                state["messages"].append(f"Deleted sequence “{snap['name']}”")
                continue
            now = {key: seq.get(key) for key in fields}
            if now == snap:
                continue
            head = (f"Sequence “{snap['name']}”" if snap["name"] == now["name"]
                    else f"Sequence “{snap['name']}” → “{now['name']}”")
            state["messages"].append(f"{head} · {_describe(seq)}")
        for seq in alive:
            if not any(seq is old for old, _ in original):
                state["messages"].append(
                    f"Added sequence “{seq_name(seq)}” — give it a start key.")

    def _close(*_args):
        err = _commit(bell=False)
        if err:
            seq = _cur()
            state["messages"].append(
                f"“{seq_name(seq) if seq else 'this sequence'}”: {err} "
                f"Nothing was saved for it.")
        _summarise()
        dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _close)
    dlg.bind("<Return>", _close)
    dlg.bind("<Escape>", _close)
    dlg.bind("<Alt-Left>", lambda _e: _go(-1))
    dlg.bind("<Alt-Right>", lambda _e: _go(1))

    _load(state["i"], focus=False)

    drag = WindowDrag(dlg)
    drag.bind(head, lbl_head, lbl_hint, card)
    drag.bind(*[w for w in card.winfo_children() if isinstance(w, ctk.CTkLabel)])

    def _place():
        try:
            dlg.deiconify()
        except tk.TclError:
            return
        centre_window(dlg, parent)
        try:
            dlg.grab_set()
            e_name.focus_set()
            e_name.select_range(0, "end")
        except tk.TclError:
            pass

    dlg.after(80, _place)
    dlg.wait_window()
    return {"changed": state["changed"], "index": state["i"],
            "messages": state["messages"]}


# ------------------------------------------------------------------ dropdown
_UNSET = object()


class ScrollCombo(ctk.CTkFrame):
    """Read-only drop-down whose list really responds to the mouse wheel.

    CTkComboBox posts a native Windows menu, and native menus ignore the wheel
    entirely. That is fine for a five-entry list but painful for the 90+ key
    names, which could only be reached by paging. This widget keeps the CTk
    look (rounded field + arrow button) but shows the entries in a small
    Toplevel holding a Listbox, where the wheel, the scrollbar, arrow keys,
    PgUp/PgDn and type-ahead all work.

    API kept compatible with the parts of CTkComboBox used here:
    get(), set(), configure(values=...), configure(command=...).

    `display` (a dict or a callable) keeps the value and the shown text apart:
    the group list, for one, shows "Name  [F1, F2 / Stop F10]" while get()
    still hands back the bare group id.
    """

    MAX_ROWS = 12          # rows shown before the list starts scrolling

    def __init__(self, master, values=(), width=100, height=30,
                 font=None, dropdown_font=None, corner_radius=8,
                 fg_color=("#ffffff", "#22262f"), border_color=COL_CARD_LINE,
                 button_color=("#e8ebf0", "#2f3542"),
                 button_hover_color=("#dde2ea", "#3a4152"),
                 text_color=COL_TEXT, command=None, display=None, **kwargs):
        super().__init__(master, width=width, height=height, corner_radius=corner_radius,
                         fg_color=fg_color, border_width=1, border_color=border_color)
        self._values = list(values)
        self._value = self._values[0] if self._values else ""
        self._command = command
        self._display = display
        self._drop_font = dropdown_font or font
        self._popup = None
        self._lb = None
        self._top = None
        self._top_unbind = None

        self.grid_propagate(False)
        self.pack_propagate(False)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._arrow = ctk.CTkButton(
            self, text="\u25be", width=26, font=font,
            corner_radius=max(2, corner_radius - 2),
            fg_color=button_color, hover_color=button_hover_color,
            text_color=text_color, command=self._toggle)
        self._arrow.grid(row=0, column=1, sticky="ns", padx=(0, 1), pady=1)

        self._label = ctk.CTkLabel(self, text=self._shown(self._value), font=font, anchor="w",
                                   text_color=text_color, fg_color="transparent")
        self._label.grid(row=0, column=0, sticky="ew", padx=(9, 2))
        # the arrow already has a command; binding it too would fire twice
        self._label.bind("<Button-1>", self._on_field_click, add="+")

    # ---------------------------------------------------------------- public
    def get(self):
        return self._value

    def set(self, value):
        """Update the shown value without firing the command (CTk behaviour)."""
        self._value = value
        self._label.configure(text=self._shown(value))

    def _shown(self, value):
        """Text for *value*: the display map / callable when there is one."""
        display = self._display
        if callable(display):
            try:
                return str(display(value))
            except Exception:
                return str(value)
        if isinstance(display, dict):
            return str(display.get(value, value))
        return str(value)

    def configure(self, **kwargs):
        values = kwargs.pop("values", _UNSET)
        command = kwargs.pop("command", _UNSET)
        display = kwargs.pop("display", _UNSET)
        if values is not _UNSET:
            self._values = list(values)
            if self._value not in self._values:
                self._value = self._values[0] if self._values else ""
                self._label.configure(text=self._shown(self._value))
        if display is not _UNSET:
            self._display = display
            self._label.configure(text=self._shown(self._value))
        if command is not _UNSET:
            self._command = command
        if kwargs:
            super().configure(**kwargs)

    # --------------------------------------------------------------- popup
    def _on_field_click(self, _event=None):
        self._toggle()
        return "break"

    def _toggle(self):
        if self._popup is not None:
            self._close()
        else:
            self._open()

    def _open(self):
        if not self._values or self._popup is not None:
            return

        card = self._apply_appearance_mode(COL_CARD)
        line = self._apply_appearance_mode(COL_CARD_LINE)
        text = self._apply_appearance_mode(COL_TEXT)
        sel = self._apply_appearance_mode(COL_ROW_SEL)

        # A CTkFont keeps its size in logical pixels (-13), and CTk only scales it
        # when drawing its own widgets. Handing that object straight to a native
        # Listbox renders at 13px, i.e. clearly smaller than the field above it,
        # so run it through the same scaling CTk would use.
        try:
            font = tkfont.Font(font=self._apply_font_scaling(self._drop_font))
        except Exception:
            try:
                font = tkfont.Font(font=self._drop_font or "TkDefaultFont")
            except Exception:
                font = tkfont.nametofont("TkDefaultFont")

        win = tk.Toplevel(self)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=card)
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass

        shell = ctk.CTkFrame(win, corner_radius=8, border_width=1,
                             border_color=line, fg_color=card)
        shell.pack(fill="both", expand=True)

        rows = min(len(self._values), self.MAX_ROWS)
        lb = tk.Listbox(shell, height=rows, font=font, activestyle="none",
                        exportselection=False, highlightthickness=0,
                        borderwidth=0, relief="flat", takefocus=1,
                        bg=card, fg=text, selectbackground=sel,
                        selectforeground=text, selectborderwidth=0)
        shown = [self._shown(value) for value in self._values]
        for text_row in shown:
            lb.insert("end", text_row)
        lb.update_idletasks()

        # Explicit geometry: CTkScrollbar's request width is 200px, so packing it
        # next to the list would squeeze the rows down to a single character.
        text_w = max((font.measure(v) for v in shown), default=0)
        wid = max(self.winfo_width(), text_w + 40, 120)
        hei = lb.winfo_reqheight() + 8
        hei = min(hei, max(120, int(self.winfo_screenheight() * 0.6)))   # never taller than the screen
        scrolled = len(self._values) > rows

        sbw = 9
        bar = tk.Canvas(shell, width=sbw, bg=card, highlightthickness=0, bd=0)
        thumb = bar.create_line(sbw // 2, 0, sbw // 2, 0, width=4,
                               capstyle="round",
                               fill=self._apply_appearance_mode(("#c3cad4", "#4a5262")))

        def sync(first, last):
            """yscrollcommand target: keep the thumb proportional to the view."""
            height = bar.winfo_height() or 1
            y1 = int(float(first) * height) + 2
            y2 = int(float(last) * height) - 2
            bar.coords(thumb, sbw // 2, y1, sbw // 2, max(y1 + 10, y2))

        lb.configure(yscrollcommand=sync)

        def jump(event):
            lb.yview_moveto(min(0.999, max(0.0, event.y / (bar.winfo_height() or 1))))

        bar.bind("<Button-1>", jump)
        bar.bind("<B1-Motion>", jump)
        bar.bind("<Configure>", lambda _e: sync(*lb.yview()))

        if scrolled:
            lb.place(x=5, y=4, width=wid - sbw - 14, height=hei - 8)
            bar.place(x=wid - sbw - 6, y=6, width=sbw, height=hei - 12)
        else:
            lb.place(x=5, y=4, width=wid - 10, height=hei - 8)

        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 2
        if y + hei > self.winfo_screenheight() - 4:
            y = max(4, self.winfo_rooty() - hei - 2)
        win.geometry(f"{wid}x{hei}+{x}+{y}")

        # preselect the current value so the wheel starts from the right place
        if self._value in self._values:
            idx = self._values.index(self._value)
            lb.selection_set(idx)
            lb.activate(idx)
            lb.see(idx)
            if scrolled:                      # keep the selection roughly centred
                lb.yview(max(0, idx - (rows - 1) // 2))

        self._popup = win
        win.deiconify()
        win.lift()
        try:
            win.grab_set()          # clicks outside the list close it
        except Exception:
            pass

        def wheel(event):
            if event.delta:
                lb.yview_scroll(-3 if event.delta > 0 else 3, "units")   # 3 rows per notch
            return "break"

        lb.bind("<MouseWheel>", wheel)
        win.bind("<MouseWheel>", wheel)
        lb.bind("<ButtonRelease-1>", lambda _e: self._pick(lb))
        lb.bind("<Return>", lambda _e: self._pick(lb))
        lb.bind("<KP_Enter>", lambda _e: self._pick(lb))
        win.bind("<Escape>", lambda _e: self._close())
        win.bind("<Button-1>", self._on_outside_click)
        lb.focus_set()

        # Windows normally routes the wheel to the focused window, and Tk then
        # re-targets it by screen position. When the focus sits on the main
        # window that lookup happens inside its own widget tree and the popup is
        # never found, so the list would not scroll. Watching the main window as
        # well covers that case: if the wheel lands there while the pointer is
        # over the popup, forward it to the list.
        self._lb = lb
        self._top = self.winfo_toplevel()
        self._top_unbind = self._top.bind("<MouseWheel>", self._relay_wheel, add="+")

    def _on_outside_click(self, event):
        win = self._popup
        if win is None:
            return
        inside = (win.winfo_rootx() <= event.x_root < win.winfo_rootx() + win.winfo_width()
                  and win.winfo_rooty() <= event.y_root < win.winfo_rooty() + win.winfo_height())
        if inside:
            return
        # Close on the matching release, not here: the grab is dropped together
        # with the window, and the release would then land on whatever sits
        # underneath (the arrow button would immediately reopen the list, a
        # button would fire). Bound on the popup the release is
        # swallowed by the grab instead.
        win.bind("<ButtonRelease-1>", lambda _e: self._close(), add="+")
        self.after(500, lambda: self._close() if self._popup is win else None)

    def _relay_wheel(self, event):
        """Wheel that landed on the main window while the pointer is over the popup."""
        win = self._popup
        if win is None or self._lb is None or not event.delta:
            return
        inside = (win.winfo_rootx() <= event.x_root < win.winfo_rootx() + win.winfo_width()
                  and win.winfo_rooty() <= event.y_root < win.winfo_rooty() + win.winfo_height())
        if not inside:
            return
        self._lb.yview_scroll(-3 if event.delta > 0 else 3, "units")
        return "break"

    def _pick(self, lb):
        selection = lb.curselection()
        if selection:
            self._select(self._values[selection[0]])
        self._close()

    def _select(self, value):
        changed = value != self._value
        self._value = value
        self._label.configure(text=self._shown(value))
        if changed and self._command:
            self._command(value)

    def _close(self):
        win, self._popup = self._popup, None
        self._lb = None
        if self._top_unbind is not None and self._top is not None:
            try:
                self._top.unbind("<MouseWheel>", self._top_unbind)
            except Exception:
                pass
            self._top_unbind = None
        if win is None:
            return
        try:
            win.grab_release()
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass


# ------------------------------------------------------------------ window picker
class WindowPicker:
    """Pick the window title the sequence is bound to.

    The binding is a title pattern, not a handle: selecting a row copies its
    title into the editable field, and ``*`` can be added there to match titles
    that change between runs. The list is a snapshot of the visible top-level
    windows; *Refresh* re-reads it, which matters when the game was launched
    while the dialog was open. The tool's own windows are filtered out —
    binding to them would only ever pause the run. *OK* and double-click share
    one commit path: both bind the highlighted row unless the pattern field
    was edited by hand.
    """

    def __init__(self, parent, on_pick):
        self.parent = parent
        self.on_pick = on_pick
        self.win = None
        self.lb = None
        self.e_pattern = None
        self.items = []

    def show(self, current_pattern=""):
        if self.win is not None:
            try:
                self.win.deiconify()
                self.win.lift()
                self.win.focus_force()
                return
            except tk.TclError:
                self.win = None

        top = ctk.CTkToplevel(self.parent)
        top.title("Bind target window")
        top.configure(fg_color=("#f2f4f7", "#101218"))
        top.transient(self.parent)
        self.win = top

        prompt = ctk.CTkLabel(top, text="Select a window and click OK (or double-click it) "
                                        "to bind its title.\nOr type a title pattern below. "
                                        "Blank = any window in the foreground.",
                              font=("Microsoft YaHei UI", 11), text_color=COL_MUTED,
                              justify="left", anchor="w")
        prompt.pack(fill="x", padx=16, pady=(14, 8))
        WindowDrag(top).bind(prompt)   # allow moving by dragging the caption area

        pat_row = ctk.CTkFrame(top, fg_color="transparent")
        pat_row.pack(fill="x", padx=16, pady=(0, 4))
        ctk.CTkLabel(pat_row, text="Title:", font=("Microsoft YaHei UI", 11),
                     text_color=COL_MUTED).pack(side="left", padx=(0, 8))
        self.e_pattern = ctk.CTkEntry(pat_row, height=32,
                                      font=("Microsoft YaHei UI", 11),
                                      corner_radius=8, border_color=COL_CARD_LINE,
                                      fg_color=("#ffffff", "#22262f"),
                                      text_color=COL_TEXT)
        self.e_pattern.pack(side="left", fill="x", expand=True)
        self.e_pattern.insert(0, current_pattern)
        ctk.CTkLabel(top, text="* matches any characters — e.g. *World of Warcraft*",
                     font=("Microsoft YaHei UI", 10), text_color=COL_MUTED,
                     anchor="w").pack(fill="x", padx=16, pady=(0, 8))

        body = ctk.CTkFrame(top, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        holder = ctk.CTkFrame(body, fg_color=("#ffffff", "#1b1e25"), corner_radius=10)
        holder.pack(fill="both", expand=True)

        lb = tk.Listbox(holder, bg=_plain(("#ffffff", "#1b1e25")),
                        fg=_plain(COL_TEXT), selectbackground=_plain(COL_ACCENT),
                        selectforeground="#ffffff", activestyle="none",
                        bd=0, highlightthickness=0, height=13,
                        exportselection=False, font=("Microsoft YaHei UI", 10))
        sb = ctk.CTkScrollbar(holder, command=lb.yview, width=10, fg_color="transparent",
                              button_color=("#e0e4ea", "#2f3542"),
                              button_hover_color=("#cbd2dc", "#3a4152"))
        lb.configure(yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True, padx=(7, 0), pady=7)
        sb.pack(side="right", fill="y", padx=(2, 5), pady=7)
        self.lb = lb

        def close():
            self.win = None
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()

        row_picked = False          # _fill's automatic selection is not a user pick

        def mark_row_picked(_event=None):
            nonlocal row_picked
            row_picked = True

        def commit(pattern):
            """Shared commit path for the list, the field and the buttons."""
            pattern = str(pattern or "").strip()[:200]
            self.on_pick("" if pattern.startswith("(Any window") else pattern)
            close()

        def commit_pattern():
            """Apply the field as typed — wildcards included."""
            commit(self.e_pattern.get())

        def commit_row(_event=None):
            """Double-click / Enter on a row binds that row's exact title."""
            selection = lb.curselection()
            if not selection:
                return
            _hwnd, title = self.items[selection[0]]
            commit(title)

        def commit_ok():
            """OK mirrors a row double-click; a hand-edited pattern still wins."""
            typed = self.e_pattern.get().strip()[:200]
            if row_picked and typed == str(current_pattern or "").strip()[:200]:
                commit_row()          # untouched field: use the highlighted row
            else:
                commit(typed)         # custom / cleared pattern typed by the user

        def refresh():
            self._fill(self.e_pattern.get().strip())
            nonlocal row_picked
            row_picked = False

        self._fill(current_pattern)
        row_picked = False
        lb.bind("<<ListboxSelect>>", mark_row_picked)
        lb.bind("<Double-Button-1>", commit_row)
        lb.bind("<Return>", commit_row)
        lb.bind("<KP_Enter>", commit_row)
        self.e_pattern.bind("<Return>", lambda _e: commit_pattern())
        top.bind("<Escape>", lambda _e: close())
        top.protocol("WM_DELETE_WINDOW", close)

        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(0, 14))
        bar.grid_columnconfigure(0, weight=1)   # spacer: keep buttons right-aligned
        ctk.CTkButton(bar, text="Refresh", width=88, height=32, corner_radius=9,
                      fg_color="transparent", border_width=1, border_color=COL_CARD_LINE,
                      hover_color=COL_GHOST_HOVER, text_color=COL_TEXT,
                      font=("Microsoft YaHei UI", 12),
                      command=refresh).grid(
            row=0, column=1, sticky="e", padx=(0, 8))
        ctk.CTkButton(bar, text="Cancel", width=88, height=32, corner_radius=9,
                      fg_color="transparent", border_width=1,
                      border_color=COL_CARD_LINE, hover_color=COL_GHOST_HOVER,
                      text_color=COL_TEXT, font=("Microsoft YaHei UI", 12),
                      command=close).grid(row=0, column=2, sticky="e", padx=(0, 8))
        ctk.CTkButton(bar, text="OK", width=88, height=32, corner_radius=9,
                      fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                      text_color="#ffffff", font=("Microsoft YaHei UI", 12, "bold"),
                      command=commit_ok).grid(row=0, column=3, sticky="e")

        lb.focus_force()
        top.update_idletasks()
        top.geometry("560x520")     # CTk logical pixels; scaled by the DPI factor
        top.after(60, lambda: centre_window(top, self.parent))
        top.resizable(False, False)
        try:
            top.grab_set()
        except Exception:
            pass

    def _fill(self, current_pattern=""):
        if self.lb is None:
            return
        wins = engine.list_windows(APP_TITLE)
        self.items = [(0, "(Any window — global)")] + wins
        self.lb.delete(0, "end")
        for _hwnd, title in self.items:
            self.lb.insert("end", title)
        sel = 0
        if current_pattern:
            # Prefer the first window that matches the saved pattern; when the
            # pattern is not open right now, fall back to "Any window".
            for i, (_hwnd, title) in enumerate(self.items[1:], start=1):
                if engine.title_matches(title, current_pattern):
                    sel = i
                    break
        self.lb.selection_clear(0, "end")
        self.lb.selection_set(sel)
        self.lb.see(sel)
        self.lb.activate(sel)


# ------------------------------------------------------------------ main window
class App(ctk.CTk):
    def __init__(self, admin=False):
        # Appearance must be set before widgets are created, otherwise the first
        # frame flashes with the default theme.
        self.ui = _load_ui()
        try:
            ctk.set_appearance_mode(self.ui.get("appearance", "system"))
        except Exception:
            pass
        super().__init__(fg_color=("#f2f4f7", "#101218"))
        self.admin = admin
        self.editing = 0            # flat index of the selected step
        self.runner = None
        self.running_seq = None     # id of the sequence currently running
        self.last_seq_id = None     # last started sequence — the HUD's click target
        self._overlay_pinned = False  # True after a click-stop: HUD stays until next click
        self.q = queue.Queue()
        self.rows = []              # StepRow widgets, in flat order
        self.items = []             # (kind, seq index, step index, widget), display order
        self.sequences = []         # sequences of the loaded group
        self.settings = clone(DEFAULT_SETTINGS)
        self.groups = []            # every group in the store
        self.current_group = ""
        self.hk_map = {}            # RegisterHotKey id -> (kind, sequence id)
        self._drag = None           # in-flight row drag
        self._drag_ghost = None          # lazily created drag-follow chip
        self._drop_line = None      # insertion marker inside the step list
        self._focus_pin = 0         # >0 while a dialog owns the highlighted row
        self._rows_seq_count = 0
        self._rows_key = None
        # Widgets of the settings popup; they only exist while it is open, so
        # every helper that touches them checks for None first.
        self.settings_win = None
        self.e_target = None
        self.hk_stop_picker = None

        self._load_store()
        self._init_window()
        self._init_fonts()
        self._build_ui()
        self._overlay_stop = "Not set"   # stop key captured when a run starts
        self.overlay = KeyOverlay(self, self.ui, on_toggle=self._toggle_overlay)
        self.hotkeys = HotkeyManager(self.q)
        self.picker = WindowPicker(self, self._on_pick_target)

        self._refresh_group_menu()
        self._refresh_target_label()
        self._refresh_rows(0)
        self._register_hotkeys()

        self.after(40, self._drain)
        self.after(120, self._welcome)

    # ------------------------------------------------------------ window
    def _init_window(self):
        self.title(APP_TITLE + (" (Administrator)" if self.admin else ""))
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # CTk multiplies geometry() / minsize() by the DPI scale, so they take logical
        # pixels; window offsets are passed straight to Windows and stay physical.
        # Mixing the two clips the layout at 125% / 150% / 200% scaling.
        try:
            self.update_idletasks()
            self.scale = max(1.0, float(self.winfo_fpixels("1i")) / 96.0)
        except Exception:
            self.scale = 1.0

        work = wintypes.RECT()
        if user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):
            work_w, work_h = work.right - work.left, work.bottom - work.top
        else:
            work.left = work.top = 0
            work_w, work_h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

        avail_w = max(760, int((work_w - 40) / self.scale))
        avail_h = max(520, int((work_h - 60) / self.scale))
        w, h = min(DESIGN_W, avail_w), min(DESIGN_H, avail_h)
        # The log strip now lives at the bottom at a fixed height, so the window
        # needs a little more room before the step list gets squeezed away.
        self.minsize(min(1080, w), min(720, h))

        phys_w, phys_h = int(w * self.scale), int(h * self.scale)
        x = work.left + max(0, (work_w - phys_w) // 2)
        y = work.top + max(0, (work_h - phys_h) // 3)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _init_fonts(self):
        f = lambda size, weight="normal": ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)
        self.f_title = f(22, "bold")
        self.f_h = f(14, "bold")
        self.f_body = f(13)
        self.f_small = f(12)
        self.f_key = f(15, "bold")
        self.f_log = ctk.CTkFont(family="Consolas", size=12)
        self.row_fonts = {"small": self.f_small, "key": self.f_key}
        self.step_fonts = {"small": self.f_small, "body": self.f_body, "key": self.f_key}

    def _card(self, parent):
        return ctk.CTkFrame(parent, corner_radius=14, fg_color=COL_CARD,
                            border_width=1, border_color=COL_CARD_LINE)

    def _ghost(self, parent, text, cmd, width=60, height=30, text_color=COL_TEXT):
        return ctk.CTkButton(parent, text=text, command=cmd, width=width, height=height,
                             font=self.f_small, corner_radius=8, fg_color="transparent",
                             border_width=1, border_color=COL_CARD_LINE,
                             text_color=text_color, hover_color=COL_GHOST_HOVER)

    def _primary(self, parent, text, cmd, width=110, height=34, font=None):
        return ctk.CTkButton(parent, text=text, command=cmd, width=width, height=height,
                             font=font or self.f_body, corner_radius=8,
                             fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                             text_color="#ffffff")

    def _combo(self, parent, values, width=100, height=30):
        # ScrollCombo instead of CTkComboBox: the CTk dropdown is a native menu
        # and native menus ignore the mouse wheel (the key list has 90+ items).
        return ScrollCombo(parent, values=list(values), width=width, height=height,
                           font=self.f_body, dropdown_font=self.f_body, corner_radius=8,
                           fg_color=("#ffffff", "#22262f"), border_color=COL_CARD_LINE,
                           button_color=("#e8ebf0", "#2f3542"),
                           button_hover_color=("#dde2ea", "#3a4152"),
                           text_color=COL_TEXT)

    # ------------------------------------------------------------ layout
    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ================= header (very top, full width) =================
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 0))
        head.grid_columnconfigure(1, weight=1)

        brand = ctk.CTkFrame(head, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(brand, text=APP_TITLE, font=self.f_title,
                     text_color=COL_TEXT, anchor="w").pack(anchor="w")
        ctk.CTkLabel(brand, text="Sends keys to the foreground window in order",
                     font=self.f_small, text_color=COL_MUTED,
                     anchor="w").pack(anchor="w", pady=(2, 0))

        bar = ctk.CTkFrame(head, fg_color="transparent")
        bar.grid(row=0, column=2, sticky="e")
        ctk.CTkLabel(bar, text="Theme", font=self.f_small,
                     text_color=COL_MUTED).pack(side="left", padx=(0, 6))
        self.opt_appearance = ctk.CTkOptionMenu(
            bar, values=list(APPEARANCE_LABELS.values()), width=104, height=30,
            font=self.f_small, dropdown_font=self.f_small, corner_radius=8,
            fg_color=("#e8ebf0", "#2b303b"), button_color=("#dde2ea", "#39404f"),
            button_hover_color=("#d2d9e4", "#454d5f"), text_color=COL_TEXT,
            command=self._on_appearance_pick)
        self.opt_appearance.pack(side="left")
        # CTk fires the command once from set(); this flag swallows that first call
        self.opt_appearance.set(
            APPEARANCE_LABELS.get(self.ui.get("appearance", "system"), "System"))
        self._ui_ready = True

        # ================= run bar (second row, full width) =================
        self._build_run_card(self)

        # ================= body =================
        # One full-width column: Key Steps takes all the height left over by the
        # log strip. Steps are edited in a popup, so no editor card is needed.
        # The 10 px top pad is the same gap the log strip uses above itself, so
        # Run / Key Steps / Log are separated by one even rhythm.
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=18, pady=(10, 14))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)

        self._build_steps_card(body)
        self._build_log_card(body)

    # ---- steps card
    def _build_steps_card(self, parent):
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)

        # One list holds every sequence of the group: a header per sequence and
        # its steps underneath. The three buttons here work on sequences, the
        # two in a sequence header work on that sequence's steps.
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 5))
        top.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(top, text="Key Steps", font=self.f_h,
                     text_color=COL_TEXT).grid(row=0, column=0, sticky="w")
        self.lbl_count = ctk.CTkLabel(top, text="", font=self.f_small, text_color=COL_MUTED)
        self.lbl_count.grid(row=0, column=1, sticky="w", padx=(8, 0))
        ctk.CTkLabel(top, text="Drag steps to move them",
                     font=self.f_small, text_color=COL_MUTED).grid(
                         row=0, column=2, sticky="e", padx=(0, 10))
        self._primary(top, "+ Add Sequence", self.add_sequence, width=124, height=30,
                      font=self.f_body).grid(row=0, column=3, sticky="e")
        self._ghost(top, "Sequence Settings", self.sequence_setting, 118, 30).grid(
            row=0, column=4, sticky="e", padx=(6, 0))
        self._ghost(top, "Delete Sequence", self.delete_sequence, 118, 30,
                    text_color=COL_DANGER).grid(row=0, column=5, sticky="e", padx=(6, 0))

        self.scroll = ctk.CTkScrollableFrame(
            card, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=("#e9ecf1", "#262b35"),
            scrollbar_button_hover_color=("#d3d9e2", "#39404f"))
        self.scroll.grid(row=1, column=0, sticky="nsew", padx=(10, 4), pady=(0, 8))
        self.scroll.grid_columnconfigure(0, weight=1)

    # ---- log card (full-width strip at the bottom)
    def _build_log_card(self, parent):
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(6, 2))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(top, text="Log", font=self.f_h,
                     text_color=COL_TEXT).grid(row=0, column=0, sticky="w")
        self._ghost(top, "Clear", self._clear_log, 56, 26).grid(row=0, column=1, sticky="e")

        self.log_box = ctk.CTkTextbox(card, height=86, font=self.f_log, wrap="word",
                                      corner_radius=10, fg_color=("#f8f9fb", "#15171d"),
                                      border_width=1, border_color=COL_CARD_LINE,
                                      text_color=("#2b3038", "#c9d1dc"))
        self.log_box.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))
        self.log_box.configure(state="disabled")

        # ---- run bar (full width, second row): run status + group switch in one card
    def _build_run_card(self, parent):
        """One compact line: state on the left, profile actions on the right.

        The selector lists every profile by name. Only one profile is live at a
        time — whatever is selected here is the one whose start keys are
        registered — so different profiles may reuse the same keys without
        clashing. Stop is a single key per profile and lives in Profile
        Settings, where the profile is also renamed.
        """
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew", padx=18, pady=(12, 0))
        card.grid_columnconfigure(1, weight=1)

        # ---------- left: title + status ----------
        left = ctk.CTkFrame(card, fg_color="transparent")
        left.grid(row=0, column=0, sticky="w", padx=(16, 0), pady=(12, 12))
        ctk.CTkLabel(left, text="Run", font=self.f_h, text_color=COL_TEXT).pack(side="left")
        self.lbl_status = ctk.CTkLabel(left, text="Ready", font=self.f_small,
                                       text_color=COL_MUTED)
        self.lbl_status.pack(side="left", padx=(10, 0))

        # ---------- right: selector + profile operations on a single row ----------
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.grid(row=0, column=2, sticky="e", padx=(10, 14), pady=12)

        ctk.CTkLabel(row, text="Profile", font=self.f_small,
                     text_color=COL_MUTED).pack(side="left", padx=(0, 6))
        self.cb_profile = self._combo(row, ["—"], width=318)
        self.cb_profile.configure(command=self._on_group_pick)
        self.cb_profile.pack(side="left", padx=(0, 9))
        # No Rename here: the name is edited in the Profile Settings popup.
        # Same button order and styling as the sequence row: add (accent),
        # settings (ghost), delete (ghost, danger) — height stays 34 to sit
        # flush with the combo box beside them.
        self._primary(row, "+ Add Profile", self.new_group, width=124, height=34,
                      font=self.f_body).pack(side="left", padx=(0, 5))
        self.btn_settings = self._ghost(row, "Profile Settings", self.open_settings,
                                        127, 34)
        self.btn_settings.pack(side="left", padx=(0, 5))
        self._ghost(row, "Delete Profile", self.delete_group, 118, 34,
                    text_color=COL_DANGER).pack(side="left")

    # ---- settings popup: everything the run bar no longer shows
    def _settings_window(self):
        """The open settings window, or None when it is closed / being torn down."""
        win = getattr(self, "settings_win", None)
        if win is None:
            return None
        try:
            return win if win.winfo_exists() else None
        except tk.TclError:
            return None

    def open_settings(self):
        """Profile name, target window and stop key in one small popup.

        The profile is renamed here rather than from a run-bar button: the
        name field writes back as soon as focus leaves it (or on Enter).
        Run timing (rounds, loop gap, start delay) is *not* here any more: it
        is configured per sequence in *Sequence Settings*, because two
        sequences of one profile rarely want the same numbers. Every field
        writes itself back the moment it changes — OK simply closes the
        window, as do Esc and the close box.
        """
        win = self._settings_window()
        if win is not None:                 # already open: just bring it forward
            try:
                win.deiconify()
                win.lift()
                win.focus_force()
            except tk.TclError:
                pass
            return

        dlg = ctk.CTkToplevel(self)
        dlg.title("Profile Settings")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.configure(fg_color=("#f2f4f7", "#101218"))
        dlg.grid_columnconfigure(0, weight=1)
        dlg.withdraw()                      # placed while hidden: no corner flash
        self.settings_win = dlg
        self.e_target = None
        self.hk_stop_picker = None
        self.e_profile = None

        head = ctk.CTkFrame(dlg, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 8))
        lbl_head = ctk.CTkLabel(head, text="Profile Settings", font=self.f_h,
                                text_color=COL_TEXT, anchor="w")
        lbl_head.grid(row=0, column=0, sticky="w")

        card = self._card(dlg)
        card.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 16))
        card.grid_columnconfigure(0, weight=1)

        def section(text, row, top=14):
            ctk.CTkLabel(card, text=text, font=self.f_small, text_color=COL_MUTED,
                         anchor="w").grid(row=row, column=0, sticky="w",
                                          padx=16, pady=(top, 4))

        # ---------- profile name: this replaced the old Rename button ----------
        section("Profile name", 0)
        self.e_profile = ctk.CTkEntry(card, height=32, font=self.f_body,
                                      corner_radius=8, border_color=COL_CARD_LINE,
                                      fg_color=("#ffffff", "#22262f"),
                                      text_color=COL_TEXT)
        self.e_profile.grid(row=1, column=0, sticky="ew", padx=16)
        self.e_profile.insert(0, self._group_name())
        lbl_name_note = ctk.CTkLabel(card, text=NAME_HINT, font=self.f_small,
                                     text_color=COL_MUTED, anchor="w", justify="left",
                                     wraplength=400)
        lbl_name_note.grid(row=2, column=0, sticky="w", padx=16, pady=(4, 0))

        e_name = self.e_profile

        def _commit_name(_event=None):
            """Apply the name live; a rejected one keeps the old name and says why."""
            try:
                err = self._rename_group_to(e_name.get())
                lbl_name_note.configure(text=err or NAME_HINT,
                                        text_color=COL_DANGER if err else COL_MUTED)
            except tk.TclError:             # the popup is being torn down
                return
            return err

        def _name_enter(_event=None):
            _commit_name()
            return "break"

        self.e_profile.bind("<FocusOut>", _commit_name)
        self.e_profile.bind("<Return>", _name_enter)

        # ---------- target window ----------
        section("Target window", 3, top=16)
        tgt = ctk.CTkFrame(card, fg_color="transparent")
        tgt.grid(row=4, column=0, sticky="ew", padx=16)
        tgt.grid_columnconfigure(0, weight=1)
        self.e_target = ctk.CTkEntry(tgt, height=32, font=self.f_body,
                                     corner_radius=8, border_color=COL_CARD_LINE,
                                     fg_color=("#ffffff", "#22262f"),
                                     text_color=COL_TEXT, placeholder_text="(Any window)")
        self.e_target.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._ghost(tgt, "Select…", self.pick_target, 72, 32).grid(row=0, column=1,
                                                                  sticky="e", padx=(0, 6))
        self._ghost(tgt, "Any", self.clear_target, 56, 32).grid(row=0, column=2, sticky="e")
        ctk.CTkLabel(tgt, text="Stored as a title pattern — * matches any characters; "
                              "blank = any window.",
                     font=self.f_small, text_color=COL_MUTED, anchor="w",
                     justify="left").grid(row=1, column=0, columnspan=3,
                                          sticky="w", pady=(4, 0))

        def _commit_target(_event=None):
            self._on_pick_target(self.e_target.get())
            return "break" if _event is not None else None

        self.e_target.bind("<FocusOut>", lambda _e: self._on_pick_target(self.e_target.get()))
        self.e_target.bind("<Return>", _commit_target)

        # ---------- hotkeys: one stop key per group ----------
        section("Hotkeys", 5)
        hk = ctk.CTkFrame(card, fg_color="transparent")
        hk.grid(row=6, column=0, sticky="w", padx=16)
        ctk.CTkLabel(hk, text="Stop key", font=self.f_small,
                     text_color=COL_MUTED).pack(side="left", padx=(0, 8))
        self.hk_stop_picker = HotkeyPicker(hk, self.f_body,
                                           initial=self.settings.get("hotkey_stop"),
                                           on_change=self._stop_key_changed,
                                           label_font=self.f_small)
        self.hk_stop_picker.pack(side="left")

        ctk.CTkLabel(card, text="Modifier on the left, key on the right — the start keys of "
                                "the sequences are set the same way in “Sequence Settings”. "
                                "This single stop key stops whatever is running.\n\nRounds, "
                                "loop gap and delay are saved per sequence: open “Sequence "
                                "Settings” to change them.",
                     font=self.f_small, text_color=COL_MUTED, anchor="w", justify="left",
                     wraplength=400).grid(row=7, column=0, sticky="w", padx=16,
                                          pady=(10, 16))

        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="e", padx=16, pady=(0, 14))
        ok_button(bar, self.close_settings).pack()

        drag = WindowDrag(dlg)
        drag.bind(head, lbl_head, card)

        dlg.protocol("WM_DELETE_WINDOW", self.close_settings)

        def _esc(_event=None):
            self.close_settings()
            return "break"

        dlg.bind("<Escape>", _esc)

        # fill the labels before the window is shown, so it opens already correct
        self._refresh_target_label()

        def _place():
            try:
                dlg.deiconify()
            except tk.TclError:
                return
            centre_window(dlg, self)        # centred over the main window, draggable

        dlg.after(60, _place)

    def close_settings(self):
        """Dismiss the popup — everything in it is already applied."""
        dlg = self._settings_window()
        entry = getattr(self, "e_profile", None)
        if entry is not None:               # a name typed but not yet committed
            try:
                self._rename_group_to(entry.get())
            except tk.TclError:
                pass
        for attr in ("settings_win", "e_target", "hk_stop_picker", "e_profile"):
            setattr(self, attr, None)
        if dlg is not None:
            try:
                dlg.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ startup log
    def _welcome(self):
        self._log(f"Started. Profile “{self._group_name()}”. "
                  f"Changes are saved automatically.")
        self._log(f"Config folder: {DATA_DIR}")
        if self.admin:
            self._log("Running with administrator rights.")
        else:
            self._log("Running with normal privileges; keys may not reach a game "
                      "started as administrator.")
        pattern = str(self.settings.get("target_title", "") or "").strip()
        if pattern and engine.find_window(pattern):
            self._log(f"Bound to title “{pattern}” — the run pauses while another window "
                      f"is in the foreground.")
        elif pattern:
            self._log(f"Bound to title “{pattern}” — no matching window is open right now; "
                      f"the run will wait for one.")
        else:
            self._log("No target window bound — the keys go to whatever window has focus.")
        stop = hk_text(self.settings.get("hotkey_stop"))
        starts = [f"{s.get('name')} {hk_text(s.get('hotkey_start'))}"
                  for s in self.sequences if s.get("hotkey_start")]
        self._log(f"Start keys: {', '.join(starts) or 'none set'}")
        self._log(f"Stop key: {stop} — it stops whichever sequence is running.")

    # ------------------------------------------------------------ event pump
    def _drain(self):
        try:
            while True:
                self._handle_event(self.q.get_nowait())
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self.after(40, self._drain)

    def _handle_event(self, ev):
        kind = ev[0]
        if kind == "log":
            self._log(ev[1])
        elif kind == "state":
            # The runner that was just preempted reports its exit a moment
            # later; that must not clear the state of the new one.
            sid = ev[2] if len(ev) > 2 else self.running_seq
            if not ev[1] and sid != self.running_seq:
                return
            self._set_running(bool(ev[1]))
            if ev[1]:
                self.overlay.show("…", self._overlay_stop)
            else:
                # A click-stop pins the HUD until the next click; a hotkey stop
                # or a natural finish only holds it for one grace period.
                self.overlay.show_stopped(self._overlay_stop, pin=self._overlay_pinned)
        elif kind == "step":
            rnd, idx = ev[1], ev[2]
            sid = ev[3] if len(ev) > 3 else self.running_seq
            if sid != self.running_seq:
                return                  # tail event of a preempted runner
            if idx < 0:
                # Runner finished: hold STOPPED (pinned if the stop came from a
                # click). The state event that follows refreshes the same view.
                self.overlay.show_stopped(self._overlay_stop, pin=self._overlay_pinned)
                return
            seq = self._seq_by_id(self.running_seq)
            name = (seq or {}).get("name") or "sequence"
            # The HUD follows the step being sent; every step restarts its timer.
            steps = (seq or {}).get("steps") or []
            step = steps[idx] if 0 <= idx < len(steps) else {}
            mod = step.get("mods", "None")
            key = step.get("key", "")
            prefix = f"{mod} + " if mod and mod != "None" else ""
            self.overlay.show(prefix + key, self._overlay_stop)
            rounds = self._seq_rounds(seq) if seq else 1
            if rounds <= 0:
                extra = f" · {rnd}/∞ rounds"
            elif rounds > 1:
                extra = f" · {rnd}/{rounds} rounds"
            else:
                extra = ""
            self._set_status(f"Running · {name} · step {idx + 1}{extra}", COL_ACCENT)
            self._follow_step(idx)
        elif kind == "pause":
            if ev[1]:
                self._set_status("Paused · waiting for the target window", COL_WARN)
            else:
                self._set_status("Running…", COL_ACCENT)
        elif kind == "hotkey":
            target = self.hk_map.get(int(ev[1]))
            if not target:
                return
            action, seq_id = target
            if action == "stop":
                self.stop_run()
            else:
                self.start_sequence(seq_id)
        elif kind == "hotkey_failed":
            names = []
            for hid in ev[1]:
                target = self.hk_map.get(hid)
                if not target:
                    continue
                if target[0] == "stop":
                    hk = self.settings.get("hotkey_stop")
                    names.append(f"the Stop key {hk_text(hk)}")
                else:
                    seq = self._seq_by_id(target[1]) or {}
                    names.append(f"“{seq.get('name', 'sequence')}” "
                                 f"({hk_text(seq.get('hotkey_start'))})")
            self._log(f"{', '.join(names) or 'A hotkey'} could not be registered — another "
                      f"app (or another copy of WOW1KEY) already owns that key. "
                      f"Existing keys of this profile still work.")
            self._set_status("Hotkey conflict", COL_DANGER)
        elif kind == "hook_failed":
            self._log("Mouse hook failed; mouse hotkeys are unavailable for now "
                      "(try running as administrator).")

    def _set_running(self, running):
        # No Start / Stop buttons to grey out — the hotkeys are the only trigger.
        if not running:
            self._set_status("Ready", COL_MUTED)
            self.running_seq = None
            # The bound window may have been closed while the run was going
            self._refresh_target_label()
            try:
                self._refresh_rows()
            except tk.TclError:
                pass

    def _set_status(self, text, color=None):
        self.lbl_status.configure(text=text, text_color=color or COL_MUTED)

    # ------------------------------------------------------------ sequence / step list
    def _flat_steps(self):
        """[(seq_index, step_index)] in display order."""
        out = []
        for si, seq in enumerate(self.sequences):
            for pi in range(len(seq.get("steps") or [])):
                out.append((si, pi))
        return out

    def _seq_index(self, seq_id):
        for i, seq in enumerate(self.sequences):
            if seq.get("id") == seq_id:
                return i
        return -1

    def _seq_by_id(self, seq_id):
        i = self._seq_index(seq_id)
        return self.sequences[i] if i >= 0 else None

    def _flat_index(self, si, pi):
        n = 0
        for k, seq in enumerate(self.sequences):
            if k == si:
                return n + pi
            n += len(seq.get("steps") or [])
        return 0

    def _selected_pos(self):
        flat = self._flat_steps()
        if not flat:
            return None
        return flat[max(0, min(self.editing, len(flat) - 1))]

    def _refresh_rows(self, sel=None):
        if sel is None:
            sel = self.editing
        key = tuple((seq.get("id"), len(seq.get("steps") or [])) for seq in self.sequences)
        if self.items and key == self._rows_key:
            self._update_rows(sel)      # same shape: just rewrite the texts
            return
        self._rows_key = key

        # StepRow widgets are recycled instead of destroyed: tearing down CTk
        # labels costs far more than updating them, and every run start or
        # hotkey change walks through here.
        pool = []
        for widget in self.scroll.winfo_children():
            if widget is self._drop_line:
                continue                    # the drag marker is placed, not gridded
            if isinstance(widget, StepRow):
                widget.grid_forget()
                pool.append(widget)
            else:
                widget.destroy()
        self.rows = []
        self.items = []
        self._rows_seq_count = len(self.sequences)
        flat = self._flat_steps()

        if not self.sequences:
            self.editing = 0
            ctk.CTkLabel(self.scroll, text="No sequences yet — click “+ Add Sequence” above",
                         font=self.f_body, text_color=COL_MUTED).grid(row=0, column=0, pady=48)
            self.lbl_count.configure(text="0 sequences")
            return

        grid_row = 0
        for si, seq in enumerate(self.sequences):
            running = bool(self.running_seq) and seq.get("id") == self.running_seq
            hdr = SequenceHeader(self.scroll, seq, self.step_fonts, running,
                                 on_add_step=lambda s=si: self.add_step(s),
                                 on_del_step=lambda s=si: self.delete_step(s))
            hdr.grid(row=grid_row, column=0, sticky="ew", padx=(4, 6),
                     pady=(12 if grid_row else 0, 4))
            grid_row += 1
            self.items.append(("h", si, -1, hdr))

            steps = seq.get("steps") or []
            if not steps:
                hint = ctk.CTkLabel(self.scroll, text="No steps in this sequence yet",
                                    font=self.f_small, text_color=COL_MUTED, anchor="w")
                hint.grid(row=grid_row, column=0, sticky="ew", padx=(18, 6), pady=(0, 4))
                grid_row += 1
                self.items.append(("e", si, -1, hint))
            for pi, step in enumerate(steps):
                fi = self._flat_index(si, pi)
                if pool:
                    row = pool.pop()
                    row.set_step(fi, step)
                    row.grid(row=grid_row, column=0, sticky="ew", pady=(0, 4), padx=(0, 6))
                else:
                    row = StepRow(self.scroll, fi, step, self._select_row, self.row_fonts,
                                  on_open=self.edit_step)
                    row.grid(row=grid_row, column=0, sticky="ew", pady=(0, 4), padx=(0, 6))
                    self._bind_drag(row)
                self.rows.append(row)
                self.items.append(("s", si, pi, row))
                grid_row += 1

        n, nseq = len(flat), len(self.sequences)
        self.lbl_count.configure(
            text=f"{nseq} sequence{'' if nseq == 1 else 's'} · {n} step{'' if n == 1 else 's'}")
        self.editing = max(0, min(sel, n - 1)) if n else 0
        self._highlight()

    def _update_rows(self, sel):
        """Same sequence shape — rewrite labels instead of rebuilding widgets."""
        headers = [item[3] for item in self.items if item[0] == "h"]
        i = 0
        for si, seq in enumerate(self.sequences):
            if si < len(headers):
                running = bool(self.running_seq) and seq.get("id") == self.running_seq
                headers[si].set_state(seq, running)
            for step in seq.get("steps") or []:
                if i < len(self.rows):
                    self.rows[i].set_step(i, step)
                i += 1
        n, nseq = len(self.rows), len(self.sequences)
        self.lbl_count.configure(
            text=f"{nseq} sequence{'' if nseq == 1 else 's'} · {n} step{'' if n == 1 else 's'}")
        self.editing = max(0, min(sel, n - 1)) if n else 0
        self._highlight()

    # ---- drag a step into another sequence
    def _bind_drag(self, row):
        _bind_tree(row, "<ButtonPress-1>", lambda e, w=row: self._drag_begin(w, e), add="+")
        _bind_tree(row, "<B1-Motion>", self._drag_motion, add="+")
        _bind_tree(row, "<ButtonRelease-1>", self._drag_end, add="+")

    def _drag_begin(self, row, event):
        # The row's flat index is re-read here: recycled rows change position.
        flat = self._flat_steps()
        if not (0 <= row.index < len(flat)):
            return
        si, pi = flat[row.index]
        self._drag = {"si": si, "pi": pi, "x": event.x_root, "y": event.y_root,
                      "moved": False, "row": row}

    def _drag_motion(self, event):
        drag = self._drag
        if drag is None:
            return
        if not drag["moved"]:
            if abs(event.x_root - drag["x"]) + abs(event.y_root - drag["y"]) < 6:
                return                              # allow an ordinary click
            drag["moved"] = True
            try:
                drag["row"].configure(fg_color=COL_ROW_SEL, cursor="grabbing")
            except tk.TclError:
                pass
            if self._drag_ghost is None:
                self._drag_ghost = DragGhost(self, self.scale)
            self._drag_ghost.show(drag["row"], event.x_root, event.y_root)
        elif self._drag_ghost is not None:
            self._drag_ghost.move(event.x_root, event.y_root)
        self._drag_autoscroll(event.y_root)
        target = self._drop_target(event.y_root)
        if target is not None:
            si, pi = target
            name = self.sequences[si].get("name") or "Sequence"
            self._set_status(f"Move to “{name}” · position {pi + 1} — release to drop",
                             COL_ACCENT)
            self._show_drop_line(event.y_root)
        else:
            self._hide_drop_line()

    def _drag_end(self, event):
        drag, self._drag = self._drag, None
        if drag is None:
            return
        if self._drag_ghost is not None:
            self._drag_ghost.hide()
        self._hide_drop_line()
        try:
            drag["row"].configure(fg_color=COL_ROW, cursor="hand2")
        except tk.TclError:
            pass
        if not drag["moved"]:
            return
        target = self._drop_target(event.y_root)
        if target is None:
            self._set_status("Ready", COL_MUTED)
            self._refresh_rows(self.editing)
            return
        dsi, dpi = target
        if dsi == drag["si"] and dpi in (drag["pi"], drag["pi"] + 1):
            self._set_status("Ready", COL_MUTED)
            self._refresh_rows(self.editing)
            return
        self.move_step(drag["si"], drag["pi"], dsi, dpi)

    def _drag_autoscroll(self, y_root):
        """Keep dragging past the viewport by scrolling near its top/bottom."""
        canvas = getattr(self.scroll, "_parent_canvas", None)
        if canvas is None:
            return
        try:
            top, height = canvas.winfo_rooty(), canvas.winfo_height()
        except tk.TclError:
            return
        edge = int(28 * self.scale)
        if y_root < top + edge:
            canvas.yview_scroll(-2, "units")
        elif y_root > top + height - edge:
            canvas.yview_scroll(2, "units")

    def _show_drop_line(self, y_root):
        """Draw the accent insertion line at the current drop position."""
        anchor = self._drop_anchor(y_root)
        if anchor is None:
            self._hide_drop_line()
            return
        widget, after = anchor
        try:
            y = widget.winfo_y() + (widget.winfo_height() if after else 0)
        except tk.TclError:
            self._hide_drop_line()
            return
        height = max(2, int(3 * self.scale))
        if self._drop_line is None or not self._drop_line.winfo_exists():
            self._drop_line = tk.Frame(self.scroll, bg=_plain(COL_ACCENT), height=height)
        self._drop_line.place(x=2, y=y - height // 2, relwidth=1, width=-12,
                              height=height)
        self._drop_line.lift()

    def _hide_drop_line(self):
        if self._drop_line is not None:
            try:
                if self._drop_line.winfo_exists():
                    self._drop_line.place_forget()
            except tk.TclError:
                pass

    def _drop_anchor(self, y_root):
        """(widget, after) describing where the insertion line belongs."""
        last = None
        for kind, si, pi, widget in self.items:
            try:
                top, height = widget.winfo_rooty(), widget.winfo_height()
            except tk.TclError:
                continue
            last = widget
            if y_root < top + height:
                if kind in ("h", "e"):
                    return widget, True         # just below a header / empty hint
                return widget, y_root > top + height / 2
        return (last, True) if last is not None else None

    def _drop_target(self, y_root):
        """(sequence index, insert position) under the pointer."""
        if not self.sequences:
            return None
        for kind, si, pi, widget in self.items:
            try:
                top = widget.winfo_rooty()
                height = widget.winfo_height()
            except tk.TclError:
                continue
            if y_root < top + height:
                if kind in ("h", "e"):
                    return si, 0
                return si, pi + (1 if y_root > top + height / 2 else 0)
        last = len(self.sequences) - 1
        return last, len(self.sequences[last].get("steps") or [])

    def move_step(self, src_si, src_pi, dst_si, dst_pi):
        try:
            step = self.sequences[src_si]["steps"].pop(src_pi)
        except (IndexError, KeyError):
            return
        if src_si == dst_si and dst_pi > src_pi:
            dst_pi -= 1
        dst_pi = max(0, min(dst_pi, len(self.sequences[dst_si]["steps"])))
        self.sequences[dst_si]["steps"].insert(dst_pi, step)
        self.editing = self._flat_index(dst_si, dst_pi)
        self._refresh_rows(self.editing)
        self._save_config()
        name = self.sequences[dst_si].get("name") or "Sequence"
        self._log(f"Moved step to “{name}” (position {dst_pi + 1})")
        self._set_status("Ready", COL_MUTED)

    def _highlight(self):
        for i, row in enumerate(self.rows):
            active = i == self.editing
            row.configure(fg_color=COL_ROW_SEL if active else COL_ROW,
                          border_width=1 if active else 0, border_color=COL_ACCENT)

    def _follow_step(self, idx):
        """Move the selection to the step the runner just pressed.

        Called from the event pump on every ``("step", …)`` event, so the
        highlighted row tracks the run instead of sitting wherever the user
        left it. Skipped while a dialog owns the selection (the editor and
        *Sequence Settings* pin it to the item they show) and while a row is
        being dragged.
        """
        if self._focus_pin or self._drag is not None:
            return
        si = self._seq_index(self.running_seq)
        if si < 0:
            return
        steps = self.sequences[si].get("steps") or []
        if not (0 <= idx < len(steps)):
            return
        fi = self._flat_index(si, idx)
        if fi != self.editing:
            self.editing = fi
            self._highlight()
        self._ensure_row_visible(fi)

    def _sync_dialog_step(self, index):
        """Follow the step the editor is on while the dialog is still open.

        Only the row texts are refreshed: rebuilding the whole list here costs
        about a second with a long sequence, and that would delay the editor
        window itself (its show timer cannot run while the main thread builds
        widgets).
        """
        flat = self._flat_steps()
        if not flat:
            self.editing = 0
            return
        self.editing = max(0, min(index, len(flat) - 1))
        if len(self.rows) != len(flat) or self._rows_seq_count != len(self.sequences):
            self._refresh_rows(self.editing)
        else:
            i = 0
            for seq in self.sequences:
                for step in seq.get("steps") or []:
                    if i < len(self.rows):
                        self.rows[i].set_step(i, step)
                    i += 1
            self._highlight()
        self._ensure_row_visible(self.editing)

    def _sync_dialog_sequence(self, si):
        """Follow the sequence *Sequence Settings* is on, while it is open.

        Same bargain as ``_sync_dialog_step``: the header and the rows are
        re-labelled in place, because a full rebuild (CTk label creation)
        takes up to a second on a long group and would stall the dialog's own
        show timer. The highlighted row moves into the sequence being edited,
        which is what makes the two windows read as one.
        """
        if not (0 <= si < len(self.sequences)):
            return
        key = tuple((seq.get("id"), len(seq.get("steps") or []))
                    for seq in self.sequences)
        if key != self._rows_key:
            self._refresh_rows(self.editing)      # New / Delete changed the shape
        else:
            headers = [item[3] for item in self.items if item[0] == "h"]
            for i, seq in enumerate(self.sequences):
                if i < len(headers):
                    running = bool(self.running_seq) and seq.get("id") == self.running_seq
                    headers[i].set_state(seq, running)
            i = 0
            for seq in self.sequences:
                for step in seq.get("steps") or []:
                    if i < len(self.rows):
                        self.rows[i].set_step(i, step)
                    i += 1
        self._refresh_group_menu()               # names and keys in the selector

        flat = self._flat_steps()
        if not flat:
            self.editing = 0
            return
        pos = flat[max(0, min(self.editing, len(flat) - 1))]
        if pos[0] != si:                          # keep the highlight in that sequence
            self.editing = self._flat_index(si, 0)
        self._highlight()
        self._ensure_row_visible(self.editing)

    def _ensure_row_visible(self, idx):
        """Scroll the step list so row *idx* comes into view (best effort)."""
        try:
            if not (0 <= idx < len(self.rows)):
                return
            self.scroll.update_idletasks()
            canvas = self.scroll._parent_canvas
            row = self.rows[idx]
            y, height = row.winfo_y(), row.winfo_height()
            top, view = canvas.canvasy(0), canvas.winfo_height()
            if view and (y < top or y + height > top + view):
                total = max(self.scroll.winfo_reqheight(), 1)
                canvas.yview_moveto(max(0.0, min(1.0, (y - 6) / total)))
        except Exception:
            pass

    def _select_row(self, idx):
        if idx == self.editing:
            return
        self.editing = idx
        self._highlight()

    # ------------------------------------------------------------ step & sequence actions
    def edit_step(self, idx=None):
        """Open the popup editor for one step (double-click a row, or *Add Step*).

        The dialog walks the flattened list on its own and can move the step
        into another sequence, so afterwards the rows are rebuilt as a whole.
        """
        flat = self._flat_steps()
        if not flat:
            return
        idx = self.editing if idx is None else idx
        if not (0 <= idx < len(flat)):
            return
        self.editing = idx
        self._highlight()
        self._focus_pin += 1        # the editor drives the highlighted row
        try:
            result = edit_step_dialog(self, self.sequences, idx, self.step_fonts,
                                      on_sync=self._sync_dialog_step)
        finally:
            self._focus_pin -= 1
        try:
            if not self.winfo_exists():     # the window was closed while editing
                return
        except tk.TclError:
            return
        n = len(self._flat_steps())
        self.editing = max(0, min(result["index"], n - 1)) if n else 0
        self._refresh_rows(self.editing)
        if result["changed"]:
            self._save_config()
        for line in result["messages"]:
            self._log(line)

    def _current_seq_index(self):
        """Sequence that owns the selected step (fallback: the first one with steps)."""
        pos = self._selected_pos()
        if pos is not None:
            return pos[0]
        for i, seq in enumerate(self.sequences):
            if seq.get("steps"):
                return i
        return 0

    def add_step(self, si=None):
        """Append a step to a sequence (after the selected one when it is inside)."""
        if not self.sequences:
            self._log("Add a sequence first — “+ Add Sequence”.")
            return
        si = self._current_seq_index() if si is None else max(0, min(si, len(self.sequences) - 1))
        seq = self.sequences[si]
        pos = self._selected_pos()
        at = pos[1] + 1 if (pos is not None and pos[0] == si) else len(seq["steps"])
        ref = seq["steps"][at - 1] if at > 0 else None
        seq["steps"].insert(at, new_step(ref))
        self.editing = self._flat_index(si, at)
        self._refresh_rows(self.editing)
        self._save_config()
        self._log(f"Inserted a step into “{seq.get('name')}”")
        self.edit_step(self.editing)

    def delete_step(self, si=None):
        """Remove the selected step; the button in a sequence header scopes it."""
        pos = self._selected_pos()
        if pos is None:
            self._log("Select a step first — click it in the list.")
            return
        if si is not None and pos[0] != si:
            self._log(f"Select a step inside “{self.sequences[si].get('name')}” first — "
                      f"the selected step belongs to another sequence.")
            return
        si, pi = pos
        seq = self.sequences[si]
        step = seq["steps"][pi]
        mods = step.get("mods", "None")
        name = f"{mods} + {step.get('key', '')}" if mods and mods != "None" else step.get("key", "")
        if not ask_confirm(self, "Delete Step",
                           f"Delete step {pi + 1} of “{seq.get('name')}” ({name})?\n\n"
                           f"This cannot be undone.", ok_text="Delete"):
            return
        seq["steps"].pop(pi)
        n = len(self._flat_steps())
        self.editing = max(0, self._flat_index(si, min(pi, max(0, len(seq["steps"]) - 1)))) if n else 0
        self._refresh_rows(self.editing)
        self._save_config()
        self._log(f"Deleted step {pi + 1} of “{seq.get('name')}” ({step.get('key')})")

    def add_sequence(self):
        """A name is all it takes — keys and rounds live in *Sequence Settings*."""
        taken = [s.get("name") or "" for s in self.sequences]
        name = self._ask_name("Add Sequence", "Sequence name:",
                              self._unique_name("Sequence", taken))
        if not name:
            return
        if name in taken:
            self._log(f"A sequence called “{name}” already exists — nothing added.")
            return
        used = {s.get("id") for s in self.sequences}
        seq = new_sequence(name, None, unique_id(used, "s"))
        self.sequences.append(seq)
        self.editing = self._flat_index(len(self.sequences) - 1, 0)
        self._refresh_rows(self.editing)
        self._save_config()
        self._register_hotkeys()
        self._refresh_group_menu()
        self._log(f"Added sequence “{name}” — give it a start key in Sequence Settings.")

    def sequence_setting(self):
        """Name, start key and per-sequence run timing — walking the whole group."""
        if not self.sequences:
            self._log("No sequences yet — “+ Add Sequence” first.")
            return

        def check_name(name, seq):
            if name == seq.get("name"):
                return None
            if any(s is not seq and (s.get("name") or "") == name for s in self.sequences):
                return "That name is already used in this group."
            return None

        def check_hotkey(hk, seq):
            owner = self._hotkey_conflict(hk, skip_seq=seq.get("id"))
            return f"{hk_text(hk)} is already used by {owner}." if owner else None

        def check_delete(seq):
            if self.running_seq and seq.get("id") == self.running_seq:
                return (f"“{seq.get('name')}” is running — stop it with its stop key "
                        f"before deleting it.")
            return None

        self._focus_pin += 1        # *Sequence Settings* drives the highlighted row
        try:
            res = sequence_settings_dialog(self, self.sequences, self._current_seq_index(),
                                           self.step_fonts, check_name=check_name,
                                           check_hotkey=check_hotkey, check_delete=check_delete,
                                           on_sync=self._sync_dialog_sequence,
                                           on_hotkey=self._hotkey_applied_live)
        finally:
            self._focus_pin -= 1
        for line in res["messages"]:
            self._log(line)
        if not res["changed"]:
            return
        flat = self._flat_steps()
        self.editing = max(0, min(self.editing, len(flat) - 1)) if flat else 0
        self._refresh_rows(self.editing)
        self._refresh_group_menu()
        self._save_config()
        self._register_hotkeys()

    def delete_sequence(self):
        """Remove the sequence that owns the selected step."""
        if not self.sequences:
            self._log("No sequences to delete.")
            return
        si = self._current_seq_index()
        seq = self.sequences[si]
        name = seq.get("name") or "Sequence"
        n = len(seq.get("steps") or [])
        if not ask_confirm(self, "Delete Sequence",
                           f"Delete sequence “{name}” and its {n} step"
                           f"{'' if n == 1 else 's'}?\n\nThis cannot be undone.",
                           ok_text="Delete"):
            return
        if self.running_seq == seq.get("id"):
            self._stop_runner(join=True)
            self.running_seq = None
        self.sequences.pop(si)
        flat = self._flat_steps()
        self.editing = min(self.editing, len(flat) - 1) if flat else 0
        self._refresh_rows(self.editing)
        self._save_config()
        self._register_hotkeys()
        self._refresh_group_menu()
        self._log(f"Deleted sequence “{name}”")

    # ------------------------------------------------------------ auto-save
    # There is no Save button: every edit is written straight into the group on
    # disk by the action that made it (no text field is left in the run popup
    # now that run timing lives in Sequence Settings).

    # ------------------------------------------------------------ hotkeys
    def _hotkey_conflict(self, hk, skip_seq=None, skip_stop=False):
        """Name of whatever already owns this key inside the live group, or None."""
        sig = hk_sig(hk)
        if sig is None:
            return None
        if not skip_stop and hk_sig(self.settings.get("hotkey_stop")) == sig:
            return "the Stop key"
        for seq in self.sequences:
            if skip_seq is not None and seq.get("id") == skip_seq:
                continue
            if hk_sig(seq.get("hotkey_start")) == sig:
                return f"“{seq.get('name')}”"
        return None

    def _stop_key_changed(self):
        """The stop picker writes straight into the live profile."""
        picker = getattr(self, "hk_stop_picker", None)
        if picker is None:
            return
        hk = picker.get()
        if hk_sig(hk) == hk_sig(self.settings.get("hotkey_stop")):
            return
        owner = self._hotkey_conflict(hk, skip_stop=True)
        if owner:                        # taken: put the bound key back on screen
            picker.set(self.settings.get("hotkey_stop"))
            self._log(f"{hk_text(hk)} is already used by {owner} in this profile — "
                      f"nothing changed.")
            self._set_status("Hotkey conflict", COL_DANGER)
            return
        self.settings["hotkey_stop"] = hk
        self._register_hotkeys()
        self._save_config()
        self._refresh_group_menu()      # the run bar shows the new stop key
        self._log(f"Stop hotkey set to {hk_text(hk)}")
        self._set_status("Ready", COL_MUTED)

    def _hotkey_applied_live(self):
        """A start key picked in *Sequence Settings* takes effect at once."""
        self._register_hotkeys()
        self._save_config()
        self._refresh_group_menu()

    def _refresh_stop_picker(self):
        """Keep the picker on the live profile's key after a profile switch."""
        picker = getattr(self, "hk_stop_picker", None)
        if picker is None or self._settings_window() is None:
            return
        picker.set(self.settings.get("hotkey_stop"))

    def _register_hotkeys(self):
        """Only the live group is registered: one stop id plus one id per sequence."""
        items, hk_map, seen = [], {}, {}
        stop = self.settings.get("hotkey_stop") or {}
        if hk_item(stop):
            items.append({"id": 1, **hk_item(stop)})
            hk_map[1] = ("stop", None)
            seen[hk_sig(stop)] = "the Stop key"

        for i, seq in enumerate(self.sequences):
            hk = seq.get("hotkey_start") or {}
            item = hk_item(hk)
            if not item:
                continue
            sig = hk_sig(hk)
            if sig in seen:
                self._log(f"“{seq.get('name')}” reuses the key of {seen[sig]} — "
                          f"not registered. Pick a different start key.")
                continue
            seen[sig] = f"“{seq.get('name')}”"
            hid = 100 + i
            items.append({"id": hid, **item})
            hk_map[hid] = ("start", seq.get("id"))

        self.hk_map = hk_map
        self.hotkeys.set_hotkeys(items)
        self.hotkeys.set_mouse_hook(any(item.get("type") == "mouse" for item in items))

    # ------------------------------------------------------------ target window
    def pick_target(self):
        self.picker.show(str(self.settings.get("target_title", "") or "").strip())

    def clear_target(self):
        self._on_pick_target("")

    def _on_pick_target(self, pattern):
        """Persist a window-title pattern ('*' allowed); blank unbinds."""
        pattern = str(pattern or "").strip()[:200]
        if pattern.startswith("(Any window"):
            pattern = ""
        if pattern == str(self.settings.get("target_title", "") or "").strip():
            self._refresh_target_label()
            return
        self.settings["target_title"] = pattern
        self._refresh_target_label()
        self._store_current()
        self._save_store()
        if pattern:
            self._log(f"Bound to title “{_short_title(pattern, 60)}” — the run pauses while "
                      f"another window is in the foreground.")
            if not engine.find_window(pattern):
                self._log("No matching window is open yet — the run will wait for one; "
                          "no rebinding needed when it opens.")
        else:
            self._log("No target window — the keys go to whatever window has focus.")
        if self.runner is not None and self.runner.is_alive():
            self._log("The change applies from the next start.")

    def _refresh_target_label(self):
        if self._settings_window() is None or self.e_target is None:
            return
        pattern = str(self.settings.get("target_title", "") or "").strip()
        try:
            current = self.e_target.get()
        except tk.TclError:
            return
        if current != pattern:      # do not move the caret while the user types
            self.e_target.delete(0, "end")
            self.e_target.insert(0, pattern)
        self.e_target.configure(
            text_color=COL_TEXT if not pattern or engine.find_window(pattern) else COL_DANGER)

    # ------------------------------------------------------------ running
    @staticmethod
    def _seq_timing(seq):
        return sequence_timing(seq)

    def _seq_rounds(self, seq):
        return self._seq_timing(seq)[0]

    def _stop_runner(self, join=False):
        runner = self.runner
        if runner is not None and runner.is_alive():
            runner.stop()
            if join:
                runner.join(0.6)     # the runner checks its stop event every ~4 ms
            return runner
        return None

    def start_sequence(self, seq_id):
        """Start one sequence; another one already running is switched off first."""
        seq = self._seq_by_id(seq_id)
        if seq is None:
            return
        if not seq.get("steps"):
            self._log(f"“{seq.get('name')}” has no steps yet — add one first.")
            return
        if self.runner is not None and self.runner.is_alive():
            if self.running_seq == seq_id:
                self._log(f"“{seq.get('name')}” is already running — press the stop key first.")
                return
            self._log(f"Switching to “{seq.get('name')}”…")
            self._stop_runner(join=True)

        self._save_config()

        target_title = str(self.settings.get("target_title", "") or "").strip()
        if target_title and not engine.find_window(target_title):
            # A persisted title may be closed right now. Do not block the run:
            # reopening a matching window is enough, no rebinding required.
            self._refresh_target_label()
            self._log(f"No open window matches “{_short_title(target_title, 60)}” yet — "
                      f"the run will wait for it.")

        rounds, loop_gap, start_delay = self._seq_timing(seq)
        label = f"{self._group_name()}/{seq.get('name')}"
        self._overlay_pinned = False   # a new run resumes normal delayed hiding
        self.running_seq = seq_id
        self.last_seq_id = seq_id   # remembered for the HUD's click-to-start
        # Capture the live profile's stop key: switching profiles mid-run must
        # not change what the HUD tells the user to press.
        self._overlay_stop = hk_text(self.settings.get("hotkey_stop"))
        self.runner = engine.Runner(
            seq["steps"],
            rounds=rounds,
            loop_gap_ms=loop_gap,
            start_delay_ms=start_delay,
            target_title=target_title,
            label=label,
            on_log=lambda t: self.q.put(("log", t)),
            on_state=lambda r, sid=seq_id: self.q.put(("state", r, sid)),
            on_step=lambda rnd, idx, sid=seq_id: self.q.put(("step", rnd, idx, sid)),
            on_pause=lambda paused: self.q.put(("pause", paused)),
        )
        rounds_desc = f"{rounds} rounds" if rounds > 0 else "∞ rounds (until stopped)"
        where = (f"only while “{_short_title(target_title, 60)}” is in the foreground"
                 if target_title else "any window")
        timing = []
        if loop_gap:
            timing.append(f"gap {loop_gap} ms")
        if start_delay:
            timing.append(f"delay {start_delay} ms")
        extra = f" · {' · '.join(timing)}" if timing else ""
        self._log(f"-- Running “{label}”: {len(seq['steps'])} steps × {rounds_desc}"
                  f"{extra} · {where} --")
        self._refresh_rows()
        self.runner.start()

    def stop_run(self, pin=False):
        """Stop the live sequence. `pin` keeps the HUD on screen until next click.

        A hotkey stop (pin=False) lets the HUD fade out after the grace period;
        a click stop (pin=True) holds it there as a persistent Start/Stop button.
        """
        was_pinned = self._overlay_pinned
        self._overlay_pinned = bool(pin)
        runner = self.runner
        if runner is not None and runner.is_alive():
            runner.stop()
            self._log("Stopping…")
        elif was_pinned and self.overlay.is_visible():
            # Stop hotkey while the HUD is pinned with nothing running: dismiss it.
            self.overlay.hide()

    def _toggle_overlay(self):
        """A single click on the HUD flips Start ↔ Stop.

        While a sequence is live, clicking stops it and pins the HUD on screen
        until the next click. Otherwise clicking starts the last sequence that
        ran (falling back to the first one if this is a fresh profile with no
        history). Called from the UI thread via Tk events.
        """
        runner = self.runner
        if runner is not None and runner.is_running():
            self._log("HUD click — stopping (HUD stays)…")
            self.stop_run(pin=True)
            return
        seq_id = self.last_seq_id
        if not seq_id or self._seq_by_id(seq_id) is None:
            first = self.sequences[0] if self.sequences else None
            seq_id = first.get("id") if first else None
        if not seq_id:
            self._log("HUD click — no sequence to start yet; add one first.")
            return
        self._log("HUD click — starting…")
        self.start_sequence(seq_id)

    # ------------------------------------------------------------ log
    def _log(self, text):
        try:
            self.log_box.configure(state="normal")
            if int(self.log_box.index("end-1c").split(".")[0]) > 800:
                self.log_box.delete("1.0", "200.0")
            self.log_box.insert("end", f"{time.strftime('%H:%M:%S')}  {text}\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        except tk.TclError:
            print(text)

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------ store
    def _load_store(self):
        store, existed = {}, os.path.exists(PROFILE_PATH)
        if existed:
            try:
                with open(PROFILE_PATH, "r", encoding="utf-8") as f:
                    store = json.load(f)
            except (OSError, json.JSONDecodeError):
                store = {}

        self.groups, self.current_group = normalize_store(store)
        self._apply_group()
        if not existed:
            self._save_store()       # first run: write the default profile out

    def _group_obj(self, gid=None):
        gid = self.current_group if gid is None else gid
        for group in self.groups:
            if group.get("id") == gid:
                return group
        return None

    def _group_name(self):
        return (self._group_obj() or {}).get("name") or "Profile"

    def _apply_group(self):
        group = self._group_obj()
        self.settings = clone((group or {}).get("settings") or DEFAULT_SETTINGS)
        self.sequences = clone((group or {}).get("sequences") or [])

    def _store_current(self):
        group = self._group_obj()
        if group is None:
            return
        group["settings"] = clone(self.settings)
        group["sequences"] = clone(self.sequences)

    def _save_store(self):
        try:
            with open(PROFILE_PATH, "w", encoding="utf-8") as f:
                json.dump({"version": STORE_VERSION,
                           "current": self.current_group,
                           "groups": self.groups},
                          f, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._log(f"Could not save the profiles: {exc}")

    def _save_config(self):
        self._store_current()
        self._save_store()

    # ------------------------------------------------------------ group selector
    def _group_keys_text(self, group):
        starts = []
        for seq in group.get("sequences") or []:
            hk = seq.get("hotkey_start")
            if hk:
                starts.append(hk_text(hk).replace(" + ", "+"))
        if len(starts) > 3:
            starts = starts[:3] + [f"+{len(starts) - 3}"]
        stop = hk_text((group.get("settings") or {}).get("hotkey_stop")).replace(" + ", "+")
        left = ", ".join(starts) if starts else "no start key"
        return f"{left} / Stop {stop}"

    def _refresh_group_menu(self):
        values, labels = [], {}
        for group in self.groups:
            gid = group["id"]
            values.append(gid)
            labels[gid] = f"{group.get('name')}   [{self._group_keys_text(group)}]"
        if not values:
            return
        self.cb_profile.configure(values=values, display=labels)
        self.cb_profile.set(self.current_group)

    def _on_group_pick(self, gid):
        if gid:
            self._switch_group(gid)

    def _refresh_profile_name(self):
        """Keep the name field on the profile the main window is showing.

        Switching profiles while the popup is open commits whatever was typed
        first (the click takes focus away from the entry), then this rewrites
        the field with the newly selected name.
        """
        entry = getattr(self, "e_profile", None)
        if entry is None or self._settings_window() is None:
            return
        try:
            entry.delete(0, "end")
            entry.insert(0, self._group_name())
        except tk.TclError:
            pass

    def _reload_ui(self):
        self._refresh_group_menu()
        self._refresh_rows(0)
        self._refresh_target_label()
        self._refresh_profile_name()
        self._refresh_stop_picker()
        self._register_hotkeys()
        self._save_store()

    def _switch_group(self, gid, quiet=False):
        """Make another profile live: its keys replace the old ones wholesale.

        The hotkey thread releases every id it holds and claims the new set in
        one command, so a key may be used by several profiles — whichever one
        is live owns it, and the previous owner gives it up before the new one
        asks for it (otherwise RegisterHotKey would answer "already
        registered").
        """
        if not gid or not any(g["id"] == gid for g in self.groups):
            return
        if gid == self.current_group:
            return
        self._stop_runner(join=True)
        self.runner = None
        self._store_current()              # persist the group we are leaving
        released = self._group_keys_text(self._group_obj())
        self.current_group = gid
        self.running_seq = None
        self._apply_group()
        self._reload_ui()
        if not quiet:
            self._log(f"Switched to “{self._group_name()}” "
                      f"({len(self.sequences)} sequences, {len(self._flat_steps())} steps)")
            self._log(f"Keys released [{released}] → live "
                      f"[{self._group_keys_text(self._group_obj())}]")

    def _unique_name(self, base, names):
        name, i = base, 2
        while name in names:
            name = f"{base} {i}"
            i += 1
        return name

    def _ask_name(self, title, prompt, initial):
        name = ask_text(self, title, prompt, initial)
        if name is None:
            return None
        name = name.strip()[:24]
        return name or None

    # ---- groups (shown to the user as “profiles”)
    def new_group(self):
        existing = [g.get("name") or "" for g in self.groups]
        name = self._ask_name("New Profile", "Profile name:",
                              self._unique_name("Profile", existing))
        if not name:
            return
        if name in existing:
            messagebox.showwarning("New Profile",
                                   f"Profile “{name}” already exists — pick another name.",
                                   parent=self)
            return
        used = {g.get("id") for g in self.groups}
        used |= {s.get("id") for g in self.groups for s in g.get("sequences") or []}
        group = default_group(used)
        group["name"] = name
        self.groups.append(group)
        self._switch_group(group["id"])
        self._log(f"Created profile “{name}”")

    def _rename_group_to(self, name):
        """Rename the selected group; returns an error message, or None on success.

        The run bar has no Rename button any more — the name is edited in
        *Profile Settings*, so this is called from there (on focus-out, on
        Enter, and once more on close for anything still uncommitted).
        """
        group = self._group_obj()
        if group is None:
            return "No profile selected."
        name = (name or "").strip()[:24]
        if not name:
            return "The name cannot be empty — the old one was kept."
        if name == (group.get("name") or ""):
            return None
        if any(g is not group and (g.get("name") or "") == name for g in self.groups):
            return f"A profile called “{name}” already exists — the old name was kept."
        old = group.get("name")
        group["name"] = name
        self._refresh_group_menu()
        self._save_store()
        self._log(f"Renamed profile “{old}” to “{name}”")
        return None

    def delete_group(self):
        group = self._group_obj()
        if group is None:
            return
        if len(self.groups) <= 1:
            self._log("At least one profile must remain — nothing deleted.")
            return
        n = len(group.get("sequences") or [])
        if not ask_confirm(self, "Delete Profile",
                           f"Delete profile “{group.get('name')}” and its {n} sequence"
                           f"{'' if n == 1 else 's'}?\n\nThis cannot be undone.",
                           ok_text="Delete"):
            return
        self._stop_runner(join=True)
        self.runner = None
        self.groups.remove(group)
        self.current_group = self.groups[0]["id"]
        self.running_seq = None
        self._apply_group()
        self._reload_ui()
        self._log(f"Deleted profile “{group.get('name')}”")

    # ------------------------------------------------------------ appearance & close
    def _on_appearance_pick(self, label):
        if not getattr(self, "_ui_ready", False):
            return
        mode = {v: k for k, v in APPEARANCE_LABELS.items()}.get(label, "system")
        ctk.set_appearance_mode(mode)
        self.ui["appearance"] = mode
        _save_ui(self.ui)

    def _on_close(self):
        if self.runner is not None and self.runner.is_alive():
            self.runner.stop()
            self.runner.join(1.0)
        self._save_config()
        self.hotkeys.set_mouse_hook(False)
        self.hotkeys.set_hotkeys([])
        self.overlay.destroy()
        if self._drag_ghost is not None:
            self._drag_ghost.destroy()
        time.sleep(0.05)
        self.destroy()


# ------------------------------------------------------------------ startup
def _is_admin():
    """Whether this process runs elevated (as administrator)."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _pythonw():
    """The windowed interpreter of this project, so relaunching never opens a console."""
    exe = sys.executable
    if getattr(sys, "frozen", False):
        return exe
    candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return candidate if os.path.exists(candidate) else exe


def _relaunch_as_admin():
    """Relaunch ourselves elevated; on success the current process should exit."""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                          wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        shell32.ShellExecuteW.restype = ctypes.c_ssize_t
        if getattr(sys, "frozen", False):        # packaged as an exe: start ourselves
            exe, params = sys.executable, ""
        else:
            # Always go through pythonw.exe — python.exe would flash a console window.
            exe = _pythonw()
            params = f'"{os.path.abspath(__file__)}"'
        ret = shell32.ShellExecuteW(None, "runas", exe, params, BASE_DIR, 1)
        return int(ret) > 32                     # >32 means success
    except Exception:
        return False


def main():
    admin = _is_admin()
    if not admin:
        if _relaunch_as_admin():
            return 0                             # elevated process started, exit this one
        # User declined or the system refused: keep running unelevated, keys may
        # not reach elevated windows.

    existing = _find_main_window()
    if existing:
        if admin:
            # The old instance may be unelevated, so restarting it is the only way
            # to pick up administrator rights.
            if user32.MessageBoxW(None,
                                  "Another instance is already running.\n"
                                  "Close it and restart with administrator rights?",
                                  APP_TITLE, 0x04 | 0x20 | 0x100) != 6:
                return 0
            user32.PostMessageW(existing, WM_CLOSE, 0, 0)   # normal close path, saves config
            for _ in range(50):
                if not user32.IsWindow(existing):
                    break
                time.sleep(0.1)
            if user32.IsWindow(existing):
                _msgbox("The old instance did not close — please close it manually and try again.",
                        flags=0x30)
                return 0
        else:
            user32.ShowWindow(existing, SW_RESTORE)
            user32.SetForegroundWindow(existing)
            return 0

    ctk.set_appearance_mode(_load_ui().get("appearance", "system"))
    ctk.set_default_color_theme("blue")
    app = App(admin=admin)
    app.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        # Started by pythonw.exe there is no console, so keep the traceback in a
        # file instead of letting print() blow up on a missing stderr.
        try:
            with open(os.path.join(BASE_DIR, "crash.log"), "w", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                traceback.print_exc(file=fh)
        except Exception:
            pass
        _msgbox(f"Failed to start: {exc}\n\nDetails were written to crash.log.", flags=0x10)
        sys.exit(1)
