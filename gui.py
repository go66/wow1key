# -*- coding: utf-8 -*-
"""WoW Key Sequence — CustomTkinter interface.

The UI is built with customtkinter (CTk) and follows the system light/dark
theme; input injection, global hotkeys and the mouse hook still call the
Windows API directly, with no extra runtime dependency.

Features:
  * Step list: keys are sent in order; each step has key, modifiers, hold time,
    wait time, jitter and a note
  * Add / edit / reorder steps in the UI; the config is saved to profiles.json
    automatically (multiple profiles)
  * Global hotkeys: click a button and press any key to record it; run N rounds

Managed with uv: `uv sync` to install, `uv run wow1key` to start (see README.md).
"""

import ctypes
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from ctypes import wintypes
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

    The program directory is preferred (same as the old version, so existing
    profiles.json keeps working); if that directory is read-only (for example
    when installed into site-packages) it falls back to %APPDATA%\\wow1key.
    The WOW1KEY_HOME environment variable overrides both.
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
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")        # legacy single profile (migration only)
PROFILE_PATH = os.path.join(DATA_DIR, "profiles.json")     # multi-profile store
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
SW_RESTORE, SW_SHOW = 9, 5

# Low-level mouse hook (RegisterHotKey cannot handle mouse buttons)
WH_MOUSE_LL = 14
WM_LBUTTONDOWN, WM_RBUTTONDOWN = 0x0201, 0x0204
WM_MBUTTONDOWN, WM_XBUTTONDOWN = 0x0207, 0x020B

MOUSE_LABELS = {"middle": "Mouse Middle", "x1": "Mouse X1", "x2": "Mouse X2"}

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM,
                              wintypes.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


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
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindow.argtypes = [wintypes.HWND]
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
    found = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value.startswith(APP_TITLE):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else None


# ------------------------------------------------------------------ defaults
DEFAULT_STEPS = [
    {"key": "1", "mods": "None", "hold_ms": 40, "wait_ms": 800, "jitter_ms": 0, "note": "Opener"},
    {"key": "2", "mods": "None", "hold_ms": 40, "wait_ms": 800, "jitter_ms": 0, "note": ""},
    {"key": "3", "mods": "None", "hold_ms": 40, "wait_ms": 1500, "jitter_ms": 0, "note": ""},
]

DEFAULT_SETTINGS = {
    "rounds": 1,
    "loop_gap_ms": 0,
    "start_delay_ms": 0,
    "hotkey_start": {"type": "key", "mods": 0, "vk": 120, "label": "F9"},
    "hotkey_stop": {"type": "key", "mods": 0, "vk": 121, "label": "F10"},
}

VK_TO_NAME = {}
for _name, _vk in keys.VK_MAP.items():
    VK_TO_NAME.setdefault(_vk, _name)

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
COL_GO_HOVER = ("#e7f6ee", "#1e3a2c")
COL_GO = ("#16a34a", "#22c55e")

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


def _bind_tree(widget, sequence, func):
    """Bind an event to a widget and all of its children (CTk widgets wrap a tk one)."""
    try:
        widget.bind(sequence, func)
    except Exception:
        pass
    for child in widget.winfo_children():
        _bind_tree(child, sequence, func)


# ------------------------------------------------------------------ hotkey thread
class HotkeyManager:
    """Register global hotkeys and install the low-level mouse hook on a thread.

    RegisterHotKey(hWnd=None) posts WM_HOTKEY to the thread that registered it,
    so this needs its own message pump; a low-level mouse hook also requires the
    installing thread to keep pumping messages.
    """

    def __init__(self, events):
        self.events = events
        self.capturing = False
        self._cmds = queue.Queue()
        self._hook = None
        self._mouse_map = {}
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

    def set_capturing(self, on):
        self.capturing = bool(on)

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
        for hid in (1, 2):
            user32.UnregisterHotKey(None, hid)

    def _register(self, items):
        self._unregister_all()
        self._mouse_map = {}
        failed = []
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
            if not user32.RegisterHotKey(None, hid, mods, vk):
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
            if msg == WM_RBUTTONDOWN and self.capturing:
                self.events.put(("capture_cancel", None))
                return 1                                   # right-click cancels recording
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
            if self.capturing:
                self.events.put(("capture_mouse", button))
                return 1
            hid = self._mouse_map.get(button)
            if hid:
                self.events.put(("hotkey", hid))
                return 1                                   # hotkey hit: swallow the click
        except Exception:
            pass
        return user32.CallNextHookEx(None, ncode, wparam, lparam)


# ------------------------------------------------------------------ list row
class StepRow(ctk.CTkFrame):
    def __init__(self, master, index, step, on_click, fonts):
        super().__init__(master, corner_radius=10, fg_color=COL_ROW, cursor="hand2")
        self.grid_columnconfigure(2, weight=1)
        self.index = index
        self._on_click = on_click

        self.lbl_idx = ctk.CTkLabel(self, text="", font=fonts["small"], width=32,
                                    text_color=COL_MUTED, anchor="w")
        self.lbl_idx.grid(row=0, column=0, padx=(10, 2), pady=11, sticky="w")

        self.lbl_key = ctk.CTkLabel(self, text="", font=fonts["key"], width=96, anchor="w",
                                    text_color=COL_TEXT)
        self.lbl_key.grid(row=0, column=1, padx=(0, 6), sticky="w")

        self.lbl_detail = ctk.CTkLabel(self, text="", font=fonts["small"], anchor="w",
                                       text_color=COL_MUTED)
        self.lbl_detail.grid(row=0, column=2, sticky="ew")

        self.lbl_note = ctk.CTkLabel(self, text="", font=fonts["small"], anchor="e",
                                     text_color=COL_MUTED, width=130)
        self.lbl_note.grid(row=0, column=3, padx=(8, 12), sticky="e")

        self.set_step(index, step)
        _bind_tree(self, "<Button-1>", self._clicked)

    def _clicked(self, _event):
        self._on_click(self.index)

    def set_step(self, index, step):
        self.index = index
        self.lbl_idx.configure(text=f"{index + 1:02d}")
        mods = step.get("mods", "None")
        prefix = f"{mods} + " if mods and mods != "None" else ""
        self.lbl_key.configure(text=f"{prefix}{step.get('key', '')}")

        parts = [f"hold {int(step.get('hold_ms', 0) or 0)} ms",
                 f"wait {int(step.get('wait_ms', 0) or 0)} ms"]
        jitter = int(step.get("jitter_ms", 0) or 0)
        if jitter:
            parts.append(f"±{jitter} ms")
        self.lbl_detail.configure(text="  ·  ".join(parts))

        note = step.get("note") or ""
        if len(note) > 18:
            note = note[:18] + "…"
        self.lbl_note.configure(text=note)


def ask_text(parent, title, prompt, initial=""):
    """Small input dialog (CTk ships no prompt dialog with a default value)."""
    dlg = ctk.CTkToplevel(parent)
    dlg.title(title)
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.grid_columnconfigure(0, weight=1)

    w, h = 380, 168
    try:
        parent.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
    except Exception:
        x = y = 200
    dlg.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")

    ctk.CTkLabel(dlg, text=prompt, font=(FONT_FAMILY, 13), anchor="w",
                 text_color=COL_TEXT).grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 6))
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
        self.capturing = None       # 'hotkey_start' / 'hotkey_stop'
        self.editing = 0
        self.runner = None
        self.q = queue.Queue()
        self.rows = []
        self.steps = []
        self.settings = json.loads(json.dumps(DEFAULT_SETTINGS))
        self.profiles = {}
        self.current_profile = ""

        self._load_store()
        self._init_window()
        self._init_fonts()
        self._build_ui()
        self.hotkeys = HotkeyManager(self.q)
        self._bind_keys()

        self._refresh_profile_menu()
        self._refresh_settings_fields()
        self._refresh_hotkey_buttons()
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
        self.minsize(min(980, w), min(640, h))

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

    def _card(self, parent):
        return ctk.CTkFrame(parent, corner_radius=14, fg_color=COL_CARD,
                            border_width=1, border_color=COL_CARD_LINE)

    def _ghost(self, parent, text, cmd, width=60, height=30):
        return ctk.CTkButton(parent, text=text, command=cmd, width=width, height=height,
                             font=self.f_small, corner_radius=8, fg_color="transparent",
                             border_width=1, border_color=COL_CARD_LINE,
                             text_color=COL_TEXT, hover_color=COL_GHOST_HOVER)

    def _primary(self, parent, text, cmd, width=110, height=34, font=None):
        return ctk.CTkButton(parent, text=text, command=cmd, width=width, height=height,
                             font=font or self.f_body, corner_radius=8,
                             fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                             text_color="#ffffff")

    def _combo(self, parent, values, width=100, height=30):
        opts = dict(values=list(values), width=width, height=height, font=self.f_body,
                    dropdown_font=self.f_body, corner_radius=8,
                    fg_color=("#ffffff", "#22262f"), border_color=COL_CARD_LINE,
                    button_color=("#e8ebf0", "#2f3542"),
                    button_hover_color=("#dde2ea", "#3a4152"))
        try:
            return ctk.CTkComboBox(parent, state="readonly", **opts)
        except (TypeError, ValueError):
            return ctk.CTkComboBox(parent, **opts)

    # ------------------------------------------------------------ layout
    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ================= run bar (first row, full width) =================
        self._build_run_card(self)

        # ================= header =================
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=1, column=0, sticky="ew", padx=18, pady=(12, 8))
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

        # ================= body =================
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 14))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0, minsize=372)
        body.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(body, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(0, weight=1)

        # The right column sits in a scrollable container so small screens can
        # scroll instead of clipping the bottom card.
        right = ctk.CTkScrollableFrame(body, fg_color="transparent", corner_radius=0,
                                       width=372,
                                       scrollbar_button_color=COL_CARD_LINE,
                                       scrollbar_button_hover_color=COL_MUTED)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)

        self._build_steps_card(left)
        self._build_log_card(left)
        self._build_editor_card(right)
        self._build_hotkey_card(right)

        # Save Changes lives inside the right panel, right-aligned under the
        # cards, so it belongs to that column instead of hanging below it.
        self.btn_save = self._primary(right, "Save Changes", self.apply_step,
                                      width=124, height=32)
        self.btn_save.grid(row=2, column=0, sticky="e", pady=(10, 12))

    # ---- steps card
    def _build_steps_card(self, parent):
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="Key Steps", font=self.f_h,
                     text_color=COL_TEXT).grid(row=0, column=0, sticky="w")
        self.lbl_count = ctk.CTkLabel(top, text="", font=self.f_small, text_color=COL_MUTED)
        self.lbl_count.grid(row=0, column=1, sticky="w", padx=(8, 0))

        self.scroll = ctk.CTkScrollableFrame(
            card, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=("#e9ecf1", "#262b35"),
            scrollbar_button_hover_color=("#d3d9e2", "#39404f"))
        self.scroll.grid(row=1, column=0, sticky="nsew", padx=(10, 4), pady=(0, 4))
        self.scroll.grid_columnconfigure(0, weight=1)

        tools = ctk.CTkFrame(card, fg_color="transparent")
        tools.grid(row=2, column=0, sticky="ew", padx=14, pady=(4, 12))
        self._primary(tools, "+  Add Step", self.add_step, width=118, height=34,
                      font=self.f_body).pack(side="left")
        for text, cmd, width in (("Duplicate", self.dup_step, 78), ("Delete", self.del_step, 62),
                                 ("Up", self.move_up, 54), ("Down", self.move_down, 60)):
            self._ghost(tools, text, cmd, width, 34).pack(side="left", padx=(8, 0))

    # ---- log card
    def _build_log_card(self, parent):
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 4))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(top, text="Log", font=self.f_h,
                     text_color=COL_TEXT).grid(row=0, column=0, sticky="w")
        self._ghost(top, "Clear", self._clear_log, 56, 26).grid(row=0, column=1, sticky="e")

        self.log_box = ctk.CTkTextbox(card, height=126, font=self.f_log, wrap="none",
                                      corner_radius=10, fg_color=("#f8f9fb", "#15171d"),
                                      border_width=1, border_color=COL_CARD_LINE,
                                      text_color=("#2b3038", "#c9d1dc"))
        self.log_box.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        self.log_box.configure(state="disabled")

    # ---- editor card
    def _build_editor_card(self, parent):
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="ew")
        for col in range(3):
            card.grid_columnconfigure(col, weight=1)

        def side(col):
            return (14, 4) if col == 0 else ((8, 4) if col == 1 else (8, 14))

        def field(text, row, col, factory):
            padx = side(col)
            ctk.CTkLabel(card, text=text, font=self.f_small, text_color=COL_MUTED,
                         anchor="w").grid(row=row, column=col, sticky="ew", padx=padx, pady=(6, 0))
            widget = factory()
            widget.grid(row=row + 1, column=col, sticky="ew", padx=padx, pady=(2, 0))
            return widget

        eh = ctk.CTkFrame(card, fg_color="transparent")
        eh.grid(row=0, column=0, columnspan=3, sticky="ew", padx=14, pady=(12, 2))
        eh.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(eh, text="Edit Step", font=self.f_h,
                     text_color=COL_TEXT).grid(row=0, column=0, sticky="w")
        self.lbl_editor = ctk.CTkLabel(eh, text="", font=self.f_small, text_color=COL_MUTED)
        self.lbl_editor.grid(row=0, column=1, sticky="e")

        self.cb_key = field("Key", 1, 0, lambda: self._combo(card, keys.KEY_NAMES))
        self.cb_mod = field("Modifier", 1, 1, lambda: self._combo(card, list(keys.MOD_COMBOS)))

        def _entry(width=100):
            kwargs = {"height": 30, "font": self.f_body, "corner_radius": 8,
                      "border_color": COL_CARD_LINE, "fg_color": ("#ffffff", "#22262f")}
            if width:
                kwargs["width"] = width
            return ctk.CTkEntry(card, **kwargs)

        self.e_hold = field("Hold ms", 1, 2, _entry)
        self.e_wait = field("Wait ms", 3, 0, _entry)
        self.e_jitter = field("Jitter ± ms", 3, 1, _entry)
        self.e_note = field("Note", 3, 2, _entry)

        # bottom breathing room (the save button now lives in the window footer)
        card.grid_rowconfigure(5, minsize=10)

    # ---- run bar (full width, first row): run controls + profile switch in one card
    def _build_run_card(self, parent):
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 0))
        card.grid_columnconfigure(1, weight=1)

        # ---------- left: title + status, parameters below ----------
        left = ctk.CTkFrame(card, fg_color="transparent")
        left.grid(row=0, column=0, rowspan=2, sticky="w", padx=(16, 0), pady=(10, 2))

        head = ctk.CTkFrame(left, fg_color="transparent")
        head.pack(anchor="w")
        ctk.CTkLabel(head, text="Run", font=self.f_h, text_color=COL_TEXT).pack(side="left")
        self.lbl_status = ctk.CTkLabel(head, text="Ready", font=self.f_small,
                                       text_color=COL_MUTED)
        self.lbl_status.pack(side="left", padx=(10, 0))

        params = ctk.CTkFrame(left, fg_color="transparent")
        params.pack(anchor="w", pady=(9, 0))
        entries = {}
        for i, (text, key) in enumerate((("Rounds", "rounds"),
                                         ("Loop gap (ms)", "gap"),
                                         ("Delay (ms)", "delay"))):
            ctk.CTkLabel(params, text=text, font=self.f_small, text_color=COL_MUTED,
                         anchor="w").grid(row=0, column=i * 2, sticky="w", padx=(0, 7))
            e = ctk.CTkEntry(params, height=30, width=72, font=self.f_body, corner_radius=8,
                             border_color=COL_CARD_LINE, fg_color=("#ffffff", "#22262f"))
            e.grid(row=0, column=i * 2 + 1, sticky="w", padx=(0, 14))
            entries[key] = e
        self.e_rounds, self.e_gap, self.e_delay = entries["rounds"], entries["gap"], entries["delay"]

        # ---------- right: profile group, run buttons below ----------
        right = ctk.CTkFrame(card, fg_color="transparent")
        right.grid(row=0, column=2, rowspan=2, sticky="e", padx=(10, 14), pady=(10, 2))

        prof = ctk.CTkFrame(right, fg_color="transparent")
        prof.pack(anchor="e")
        ctk.CTkLabel(prof, text="Profile", font=self.f_small,
                     text_color=COL_MUTED).pack(side="left", padx=(0, 6))
        self.cb_profile = self._combo(prof, ["Default"], width=148)
        self.cb_profile.configure(command=self._on_profile_pick)
        self.cb_profile.pack(side="left", padx=(0, 9))
        for text, cmd, width in (("New", self.new_profile, 46),
                                 ("Save As", self.save_as_profile, 62),
                                 ("Rename", self.rename_profile, 64),
                                 ("Delete", self.delete_profile, 54)):
            self._ghost(prof, text, cmd, width).pack(side="left", padx=(0, 5))

        btns = ctk.CTkFrame(right, fg_color="transparent")
        btns.pack(anchor="e", pady=(9, 0))
        self.btn_run = ctk.CTkButton(btns, text="▶   Start", command=self.start_run,
                                     width=140, height=34, corner_radius=9,
                                     font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
                                     fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
                                     text_color="#ffffff")
        self.btn_run.pack(side="left", padx=(0, 8))
        self.btn_stop = ctk.CTkButton(btns, text="■   Stop", command=self.stop_run, width=110,
                                      height=34, corner_radius=9, font=self.f_body,
                                      fg_color=COL_DANGER_HOVER, text_color=COL_DANGER,
                                      text_color_disabled=("#cf9a9a", "#7b4a52"),
                                      hover_color=("#fbdada", "#4a262c"))
        self.btn_stop.pack(side="left")

        ctk.CTkLabel(card, text="Keys go to the foreground window — keep the game focused. "
                                "If nothing happens, switch the game to Windowed (Fullscreen).",
                     font=self.f_small, text_color=COL_MUTED, anchor="w", justify="left",
                     wraplength=980).grid(row=2, column=0, columnspan=3, sticky="w",
                                          padx=(16, 16), pady=(8, 10))

        self.btn_stop.configure(state="disabled")

    # ---- hotkey card
    def _build_hotkey_card(self, parent):
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew", pady=(12, 12))
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(card, text="Global Hotkeys", font=self.f_h, text_color=COL_TEXT,
                     anchor="w").grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))

        self.btn_hk_start = ctk.CTkButton(
            card, text="Start:", height=32, corner_radius=8, font=self.f_body,
            fg_color="transparent", border_width=1, border_color=COL_CARD_LINE,
            text_color=COL_TEXT, hover_color=COL_GHOST_HOVER,
            command=lambda: self.start_capture("hotkey_start"))
        self.btn_hk_start.grid(row=1, column=0, sticky="ew", padx=14)

        self.btn_hk_stop = ctk.CTkButton(
            card, text="Stop:", height=32, corner_radius=8, font=self.f_body,
            fg_color="transparent", border_width=1, border_color=COL_CARD_LINE,
            text_color=COL_TEXT, hover_color=COL_GHOST_HOVER,
            command=lambda: self.start_capture("hotkey_stop"))
        self.btn_hk_stop.grid(row=2, column=0, sticky="ew", padx=14, pady=(6, 0))

        ctk.CTkLabel(card, text="Keyboard combos, mouse middle / side buttons. "
                                "While recording, Esc or right-click cancels.",
                     font=self.f_small, text_color=COL_MUTED, anchor="w", justify="left",
                     wraplength=320).grid(row=3, column=0, sticky="ew", padx=14, pady=(6, 10))

    # ------------------------------------------------------------ startup log
    def _welcome(self):
        self._log(f"Started. Current profile “{self.current_profile}”. "
                  f"Changes are saved automatically.")
        self._log(f"Config folder: {DATA_DIR}")
        if self.admin:
            self._log("Running with administrator rights.")
        else:
            self._log("Running with normal privileges; keys may not reach a game "
                      "started as administrator.")
        self._log("Tip: press Start and switch back to the game right away; the hotkey "
                  "also works from inside the game.")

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
            self._set_running(bool(ev[1]))
        elif kind == "step":
            rnd, idx = ev[1], ev[2]
            if idx < 0:
                return
            total = int(self.settings.get("rounds", 1))
            extra = f" · {rnd}/{total} rounds" if total > 1 else ""
            self._set_status(f"Running · step {idx + 1}{extra}", COL_ACCENT)
        elif kind == "hotkey":
            if self.capturing:
                return
            if int(ev[1]) == 1:
                self.start_run()
            else:
                self.stop_run()
        elif kind == "capture_mouse":
            self._commit_hotkey({"type": "mouse", "button": ev[1],
                                 "label": MOUSE_LABELS.get(ev[1], ev[1])})
        elif kind == "capture_cancel":
            self._finish_capture()
        elif kind == "hotkey_failed":
            names = " and ".join("start" if h == 1 else "stop" for h in ev[1])
            self._log(f"The {names} hotkey could not be registered (another app may "
                      f"already own it) — please pick a different one.")
            self._set_status("Hotkey conflict", COL_DANGER)
        elif kind == "hook_failed":
            self._log("Mouse hook failed; mouse hotkeys are unavailable for now "
                      "(try running as administrator).")

    def _set_running(self, running):
        self.btn_run.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")
        if not running:
            self._set_status("Ready", COL_MUTED)

    def _set_status(self, text, color=None):
        self.lbl_status.configure(text=text, text_color=color or COL_MUTED)

    # ------------------------------------------------------------ step list
    def _refresh_rows(self, sel=None):
        if sel is None:
            sel = self.editing
        for widget in self.scroll.winfo_children():
            widget.destroy()
        self.rows = []

        if not self.steps:
            self.editing = 0
            ctk.CTkLabel(self.scroll, text="No steps yet — click “Add Step” below to start",
                         font=self.f_body, text_color=COL_MUTED).grid(row=0, column=0, pady=48)
            self.lbl_count.configure(text="0 steps")
            self.lbl_editor.configure(text="")
            return

        self.editing = max(0, min(sel, len(self.steps) - 1))
        for i, step in enumerate(self.steps):
            row = StepRow(self.scroll, i, step, self._select_row, self.row_fonts)
            row.grid(row=i, column=0, sticky="ew", pady=(0, 6), padx=(0, 6))
            self.rows.append(row)

        self.lbl_count.configure(text=f"{len(self.steps)} steps")
        self._highlight()
        self._load_editors(self.editing)

    def _highlight(self):
        for i, row in enumerate(self.rows):
            active = i == self.editing
            row.configure(fg_color=COL_ROW_SEL if active else COL_ROW,
                          border_width=1 if active else 0, border_color=COL_ACCENT)

    def _select_row(self, idx):
        if idx == self.editing:
            return
        old = self.editing
        self._commit_editors(old)
        if 0 <= old < len(self.rows):
            self.rows[old].set_step(old, self.steps[old])
        self.editing = idx
        self._highlight()
        self._load_editors(idx)

    def _load_editors(self, idx):
        if not (0 <= idx < len(self.steps)):
            return
        step = self.steps[idx]
        key = step.get("key")
        self.cb_key.set(key if key in keys.KEY_NAMES else keys.KEY_NAMES[0])
        mods = step.get("mods")
        self.cb_mod.set(mods if mods in keys.MOD_COMBOS else "None")
        self._set_entry(self.e_hold, int(step.get("hold_ms", 40) or 0))
        self._set_entry(self.e_wait, int(step.get("wait_ms", 0) or 0))
        self._set_entry(self.e_jitter, int(step.get("jitter_ms", 0) or 0))
        self.e_note.delete(0, "end")
        self.e_note.insert(0, step.get("note", ""))
        self.lbl_editor.configure(text=f"Step {idx + 1} / {len(self.steps)}")

    @staticmethod
    def _set_entry(entry, value):
        entry.delete(0, "end")
        entry.insert(0, str(value))

    @staticmethod
    def _int_value(entry, default, lo, hi):
        try:
            value = int(str(entry.get()).strip() or default)
        except (ValueError, tk.TclError):
            value = default
        return max(lo, min(hi, value))

    def _commit_editors(self, idx):
        if not (0 <= idx < len(self.steps)):
            return
        step = self.steps[idx]
        key = self.cb_key.get()
        if key in keys.KEY_NAMES:
            step["key"] = key
        mods = self.cb_mod.get()
        if mods in keys.MOD_COMBOS:
            step["mods"] = mods
        step["hold_ms"] = self._int_value(self.e_hold, 40, 0, 5000)
        step["wait_ms"] = self._int_value(self.e_wait, 300, 0, 600000)
        step["jitter_ms"] = self._int_value(self.e_jitter, 0, 0, 60000)
        step["note"] = self.e_note.get().strip()[:60]

    # ------------------------------------------------------------ step actions
    def add_step(self):
        self._commit_editors(self.editing)
        last = self.steps[-1] if self.steps else {"hold_ms": 40, "wait_ms": 300, "jitter_ms": 0}
        self.steps.append({"key": "1", "mods": "None",
                           "hold_ms": last.get("hold_ms", 40),
                           "wait_ms": last.get("wait_ms", 300),
                           "jitter_ms": last.get("jitter_ms", 0), "note": ""})
        self._refresh_rows(len(self.steps) - 1)
        self._save_config()
        self._log(f"Added step {len(self.steps)}")

    def dup_step(self):
        if not self.steps:
            return
        self._commit_editors(self.editing)
        i = self.editing
        self.steps.insert(i + 1, dict(self.steps[i]))
        self._refresh_rows(i + 1)
        self._save_config()
        self._log(f"Duplicated step {i + 1}")

    def del_step(self):
        if not self.steps:
            return
        i = self.editing
        removed = self.steps.pop(i)
        self._refresh_rows(min(i, len(self.steps) - 1) if self.steps else 0)
        self._save_config()
        self._log(f"Deleted one step ({removed.get('key')})")

    def move_up(self):
        i = self.editing
        if i <= 0:
            return
        self._commit_editors(i)
        self.steps[i - 1], self.steps[i] = self.steps[i], self.steps[i - 1]
        self._refresh_rows(i - 1)
        self._save_config()

    def move_down(self):
        i = self.editing
        if i >= len(self.steps) - 1:
            return
        self._commit_editors(i)
        self.steps[i + 1], self.steps[i] = self.steps[i], self.steps[i + 1]
        self._refresh_rows(i + 1)
        self._save_config()

    def apply_step(self):
        if not self.steps:
            return
        self._commit_editors(self.editing)
        if 0 <= self.editing < len(self.rows):
            self.rows[self.editing].set_step(self.editing, self.steps[self.editing])
        self._save_config()
        self._log(f"Saved step {self.editing + 1}")

    # ------------------------------------------------------------ hotkey capture
    def _refresh_hotkey_buttons(self):
        if self.capturing:
            if self.capturing == "hotkey_start":
                self.btn_hk_start.configure(text="Press a key or mouse button… (Esc to cancel)",
                                            border_color=COL_ACCENT)
                self.btn_hk_stop.configure(text=f"Stop: {self._hk_text(self.settings.get('hotkey_stop'))}",
                                           border_color=COL_CARD_LINE)
            else:
                self.btn_hk_stop.configure(text="Press a key or mouse button… (Esc to cancel)",
                                           border_color=COL_ACCENT)
                self.btn_hk_start.configure(text=f"Start: {self._hk_text(self.settings.get('hotkey_start'))}",
                                            border_color=COL_CARD_LINE)
            return
        self.btn_hk_start.configure(
            text=f"Start: {self._hk_text(self.settings.get('hotkey_start'))}",
            border_color=COL_CARD_LINE)
        self.btn_hk_stop.configure(
            text=f"Stop: {self._hk_text(self.settings.get('hotkey_stop'))}",
            border_color=COL_CARD_LINE)

    @staticmethod
    def _hk_text(hk):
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
        label = hk.get("label") or "Not set"
        return " + ".join(parts + [label])

    def start_capture(self, which):
        self.capturing = which
        self.hotkeys.set_capturing(True)
        self._register_hotkeys()             # release hotkeys while recording so keys are not swallowed
        self.hotkeys.set_mouse_hook(True)    # but keep the hook, it captures mouse buttons
        self._refresh_hotkey_buttons()
        self._set_status("Recording…", COL_ACCENT)
        try:
            self.focus_force()
        except Exception:
            pass

    def _bind_keys(self):
        self.bind_all("<KeyPress>", self._on_any_key)

    def _on_any_key(self, event):
        if not self.capturing:
            return None

        def mod_state(code):
            return bool(user32.GetKeyState(code) & 0x8000)

        vk = int(getattr(event, "keycode", 0) or 0)
        keysym = getattr(event, "keysym", "")
        if vk <= 0 or vk in (0xFF, 0xFFFF):
            vk = int(keys.VK_MAP.get(keysym) or 0)
            if keysym and keysym.upper() in keys.VK_MAP:
                vk = keys.VK_MAP[keysym.upper()]

        if vk == 0x1B:                        # Esc cancels
            self._finish_capture()
            return "break"
        if vk in (0x10, 0x11, 0x12, 0x5B, 0x5C):     # modifier only, keep waiting for the main key
            return "break"
        if vk <= 0:
            return "break"

        mods = 0
        if mod_state(0x11):
            mods |= engine.MOD_CONTROL
        if mod_state(0x12):
            mods |= engine.MOD_ALT
        if mod_state(0x10):
            mods |= engine.MOD_SHIFT
        if mod_state(0x5B) or mod_state(0x5C):
            mods |= engine.MOD_WIN

        self._commit_hotkey({"type": "key", "mods": mods, "vk": vk,
                             "label": VK_TO_NAME.get(vk, f"VK{vk}")})
        return "break"

    def _commit_hotkey(self, hk):
        which = self.capturing
        if not which:
            return
        self.capturing = None
        self.settings[which] = hk
        self.hotkeys.set_capturing(False)
        self._refresh_hotkey_buttons()
        self._register_hotkeys()
        self._save_config()
        self._set_status("Ready", COL_MUTED)
        self._log(f"{'Start' if which == 'hotkey_start' else 'Stop'} hotkey set to "
                  f"{self._hk_text(hk)}")

    def _finish_capture(self):
        if not self.capturing:
            return
        self.capturing = None
        self.hotkeys.set_capturing(False)
        self._refresh_hotkey_buttons()
        self._register_hotkeys()
        self._set_status("Ready", COL_MUTED)

    def _register_hotkeys(self):
        items = []
        mouse = False
        for hid, field in ((1, "hotkey_start"), (2, "hotkey_stop")):
            hk = self.settings.get(field) or {}
            item = {"id": hid, "type": hk.get("type", "key")}
            if hk.get("type") == "mouse":
                item["button"] = hk.get("button")
                mouse = True
            else:
                vk = hk.get("vk")
                if isinstance(vk, int) and vk > 0:
                    item["vk"] = vk
                    item["mods"] = int(hk.get("mods", 0))
            items.append(item)
        self.hotkeys.set_hotkeys([] if self.capturing else items)
        self.hotkeys.set_mouse_hook(mouse or bool(self.capturing))

    # ------------------------------------------------------------ settings
    def _refresh_settings_fields(self):
        self._set_entry(self.e_rounds, int(self.settings.get("rounds", 1)))
        self._set_entry(self.e_gap, int(self.settings.get("loop_gap_ms", 0)))
        self._set_entry(self.e_delay, int(self.settings.get("start_delay_ms", 0)))

    def _pull_settings(self):
        self.settings["rounds"] = self._int_value(self.e_rounds, 1, 1, 9999)
        self.settings["loop_gap_ms"] = self._int_value(self.e_gap, 0, 0, 600000)
        self.settings["start_delay_ms"] = self._int_value(self.e_delay, 0, 0, 600000)

    # ------------------------------------------------------------ running
    def start_run(self):
        if self.runner is not None and self.runner.is_alive():
            self._log("Already running — stop it before starting again.")
            return
        self._commit_editors(self.editing)
        if not self.steps:
            self._log("No steps yet — add one with “Add Step” first.")
            return
        self._pull_settings()
        self._save_config()

        rounds = int(self.settings["rounds"])
        self.runner = engine.Runner(
            self.steps,
            rounds=rounds,
            loop_gap_ms=int(self.settings["loop_gap_ms"]),
            start_delay_ms=int(self.settings["start_delay_ms"]),
            on_log=lambda t: self.q.put(("log", t)),
            on_state=lambda r: self.q.put(("state", r)),
            on_step=lambda rnd, idx: self.q.put(("step", rnd, idx)),
        )
        self._log(f"-- Running: {len(self.steps)} steps × {rounds} rounds --")
        self.runner.start()

    def stop_run(self):
        if self.runner is not None and self.runner.is_alive():
            self.runner.stop()
            self._log("Stopping…")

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

    # ------------------------------------------------------------ profile store
    def _normalize(self, data):
        """Turn a {steps, settings} payload from any source into a clean structure."""
        steps = []
        for s in (data or {}).get("steps") or []:
            if not isinstance(s, dict):
                continue
            key = str(s.get("key", "1"))
            mods = s.get("mods", "None")
            steps.append({
                "key": key if key in keys.KEY_NAMES else "1",
                "mods": mods if mods in keys.MOD_COMBOS else "None",
                "hold_ms": max(0, min(5000, int(s.get("hold_ms", 40) or 0))),
                "wait_ms": max(0, min(600000, int(s.get("wait_ms", 300) or 0))),
                "jitter_ms": max(0, min(60000, int(s.get("jitter_ms", 0) or 0))),
                "note": str(s.get("note", ""))[:60],
            })
        if not steps:
            steps = [dict(s) for s in DEFAULT_STEPS]

        settings = json.loads(json.dumps(DEFAULT_SETTINGS))
        us = (data or {}).get("settings") or {}
        for k in ("rounds", "loop_gap_ms"):
            if k in us:
                try:
                    settings[k] = max(1, int(us[k])) if k == "rounds" else max(0, int(us[k]))
                except (TypeError, ValueError):
                    pass
        if "start_delay_ms" in us:
            try:
                settings["start_delay_ms"] = max(0, min(600000, int(us["start_delay_ms"])))
            except (TypeError, ValueError):
                pass
        elif "start_delay_s" in us:
            try:
                settings["start_delay_ms"] = max(0, min(600000,
                                                       int(float(us["start_delay_s"]) * 1000)))
            except (TypeError, ValueError):
                pass
        for k in ("hotkey_start", "hotkey_stop"):
            hk = us.get(k)
            if not isinstance(hk, dict):
                continue
            if hk.get("type") == "mouse" or "button" in hk:
                btn = hk.get("button")
                if btn in MOUSE_LABELS:
                    settings[k] = {"type": "mouse", "button": btn, "label": MOUSE_LABELS[btn]}
            elif isinstance(hk.get("vk"), int):
                settings[k] = {"type": "key",
                               "mods": int(hk.get("mods", 0)),
                               "vk": int(hk["vk"]),
                               "label": str(hk.get("label") or VK_TO_NAME.get(hk["vk"], "?"))}
        return steps, settings

    def _load_store(self):
        store = None
        if os.path.exists(PROFILE_PATH):
            try:
                with open(PROFILE_PATH, "r", encoding="utf-8") as f:
                    store = json.load(f)
            except (OSError, json.JSONDecodeError):
                store = None

        if isinstance(store, dict) and isinstance(store.get("profiles"), dict) and store["profiles"]:
            self.profiles = {}
            for name, body in store["profiles"].items():
                steps, settings = self._normalize(body if isinstance(body, dict) else {})
                self.profiles[str(name)] = {"steps": steps, "settings": settings}
            cur = store.get("current")
            self.current_profile = cur if cur in self.profiles else next(iter(self.profiles))
            self._apply_profile()
            return

        # First run: migrate the legacy config.json into one profile
        legacy = {}
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    legacy = json.load(f)
            except (OSError, json.JSONDecodeError):
                legacy = {}
        steps, settings = self._normalize(legacy)
        self.current_profile = "Default"
        self.profiles = {self.current_profile: {"steps": steps, "settings": settings}}
        self._apply_profile()
        self._save_profiles()

    def _apply_profile(self):
        body = self.profiles[self.current_profile]
        self.steps = json.loads(json.dumps(body["steps"]))
        self.settings = json.loads(json.dumps(body["settings"]))

    def _store_current(self):
        if not self.current_profile:
            return
        self.profiles[self.current_profile] = {
            "steps": json.loads(json.dumps(self.steps)),
            "settings": json.loads(json.dumps(self.settings)),
        }

    def _save_profiles(self):
        try:
            with open(PROFILE_PATH, "w", encoding="utf-8") as f:
                json.dump({"current": self.current_profile, "profiles": self.profiles},
                          f, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._log(f"Could not save profiles: {exc}")

    def _save_config(self):
        # Read the on-screen parameters back before saving so edits take effect at once
        if getattr(self, "e_rounds", None):
            self._pull_settings()
        self._store_current()
        self._save_profiles()

    # ------------------------------------------------------------ profile actions
    def _refresh_profile_menu(self):
        names = list(self.profiles)
        if not names:
            return
        self.cb_profile.configure(values=names)
        self.cb_profile.set(self.current_profile)

    def _on_profile_pick(self, name):
        self.switch_profile(name)

    def _unique_name(self, base):
        name, i = base, 2
        while name in self.profiles:
            name = f"{base} {i}"
            i += 1
        return name

    def _ask_name(self, title, initial):
        name = ask_text(self, title, "Profile name:", initial)
        if name is None:
            return None
        name = name.strip()[:24]
        return name or None

    def _reload_profile_ui(self):
        self._refresh_profile_menu()
        self._refresh_rows(0)
        self._refresh_settings_fields()
        self._refresh_hotkey_buttons()
        self._register_hotkeys()
        self._save_profiles()

    def switch_profile(self, name):
        if not name or name == self.current_profile or name not in self.profiles:
            return
        self._commit_editors(self.editing)
        self._pull_settings()
        self._store_current()               # persist the profile we are leaving
        self.current_profile = name
        self._apply_profile()
        self._reload_profile_ui()
        self._log(f"Switched to profile “{name}” ({len(self.steps)} steps)")

    def new_profile(self):
        name = self._ask_name("New Profile", self._unique_name("New Profile"))
        if not name:
            return
        if name in self.profiles:
            messagebox.showwarning("New Profile", f"Profile “{name}” already exists — "
                                                  f"pick another name.", parent=self)
            return
        self._commit_editors(self.editing)
        self._pull_settings()
        self._store_current()
        steps, settings = self._normalize({})      # a new profile starts from the default steps
        self.profiles[name] = {"steps": steps, "settings": settings}
        self.current_profile = name
        self._apply_profile()
        self._reload_profile_ui()
        self._log(f"Created profile “{name}”")

    def save_as_profile(self):
        name = self._ask_name("Save Profile As",
                              self._unique_name(self.current_profile + " copy"))
        if not name:
            return
        if name in self.profiles:
            messagebox.showwarning("Save Profile As", f"Profile “{name}” already exists — "
                                                      f"pick another name.", parent=self)
            return
        self._commit_editors(self.editing)
        self._pull_settings()
        self._store_current()
        self.profiles[name] = json.loads(json.dumps(self.profiles[self.current_profile]))
        self.current_profile = name
        self._apply_profile()
        self._reload_profile_ui()
        self._log(f"Saved as profile “{name}”")

    def rename_profile(self):
        old = self.current_profile
        name = self._ask_name("Rename Profile", old)
        if not name or name == old:
            return
        if name in self.profiles:
            messagebox.showwarning("Rename Profile", f"Profile “{name}” already exists — "
                                                     f"pick another name.", parent=self)
            return
        self._commit_editors(self.editing)
        self._pull_settings()
        self._store_current()
        self.profiles = {(name if k == old else k): v for k, v in self.profiles.items()}
        self.current_profile = name
        self._refresh_profile_menu()
        self._save_profiles()
        self._log(f"Renamed profile “{old}” to “{name}”")

    def delete_profile(self):
        name = self.current_profile
        if len(self.profiles) <= 1:
            messagebox.showinfo("Delete Profile", "At least one profile must remain.", parent=self)
            return
        if not messagebox.askyesno("Delete Profile", f"Delete profile “{name}”?\n"
                                                     f"This cannot be undone.", parent=self):
            return
        del self.profiles[name]
        self.current_profile = next(iter(self.profiles))
        self._apply_profile()
        self._reload_profile_ui()
        self._log(f"Deleted profile “{name}”; current profile is “{self.current_profile}”")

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
        self._commit_editors(self.editing)
        self._pull_settings()
        self._save_config()
        self.hotkeys.set_capturing(False)
        self.hotkeys.set_mouse_hook(False)
        self.hotkeys.set_hotkeys([])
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
