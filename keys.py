# -*- coding: utf-8 -*-
"""Key name <-> Windows virtual-key code (VK) mapping.

Keyboard keys use VK codes; mouse buttons are marked with names that map to
MOUSE_MAP below.
"""

# ---------------------------------------------------------------- keyboard VK codes
VK_MAP = {
    # letters
    **{chr(c): c for c in range(0x41, 0x5B)},
    # top-row digits
    **{str(d): 0x30 + d for d in range(10)},
    # function keys
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    # common control keys
    "Tab": 0x09,
    "CapsLock": 0x14,
    "Shift": 0x10,
    "Ctrl": 0x11,
    "Alt": 0x12,
    "Space": 0x20,
    "Enter": 0x0D,
    "Backspace": 0x08,
    "Esc": 0x1B,
    "Insert": 0x2D,
    "Delete": 0x2E,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "Up": 0x26,
    "Down": 0x28,
    "Left": 0x25,
    "Right": 0x27,
    # punctuation
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    # numeric keypad
    **{f"Num{i}": 0x60 + i for i in range(10)},
    "Num*": 0x6A,
    "Num+": 0x6B,
    "Num-": 0x6D,
    "Num.": 0x6E,
    "Num/": 0x6F,
    "NumLock": 0x90,
}

# Keys that must be sent with the EXTENDEDKEY flag (arrows, keypad operators, ...)
EXTENDED_VKS = {
    0x25, 0x26, 0x27, 0x28,              # arrow keys
    0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22,  # Insert/Delete/Home/End/PgUp/PgDn
    0x6F, 0x90,                          # keypad /, NumLock
    0x5B, 0x5C,                          # Win keys
}

# ---------------------------------------------------------------- mouse buttons
MOUSE_LEFT = "Mouse Left"
MOUSE_RIGHT = "Mouse Right"
MOUSE_MIDDLE = "Mouse Middle"
MOUSE_WHEEL_UP = "Wheel Up"
MOUSE_WHEEL_DOWN = "Wheel Down"

MOUSE_MAP = {
    MOUSE_LEFT: "left",
    MOUSE_RIGHT: "right",
    MOUSE_MIDDLE: "middle",
    MOUSE_WHEEL_UP: "wheel_up",
    MOUSE_WHEEL_DOWN: "wheel_down",
}

# Dropdown order
KEY_NAMES = (
    [chr(c) for c in range(0x41, 0x5B)]
    + [str(d) for d in range(10)]
    + [f"F{i}" for i in range(1, 13)]
    + ["Space", "Tab", "Enter", "Esc", "Backspace", "Up", "Down", "Left", "Right",
       "Insert", "Delete", "Home", "End", "PageUp", "PageDown"]
    + ["`", "-", "=", "[", "]", "\\", ";", "'", ",", ".", "/"]
    + [f"Num{i}" for i in range(10)]
    + ["Num+", "Num-", "Num*", "Num/", "Num."]
    + [MOUSE_LEFT, MOUSE_RIGHT, MOUSE_MIDDLE, MOUSE_WHEEL_UP, MOUSE_WHEEL_DOWN]
)

# Modifier combos (label shown in the UI -> list of virtual-key codes)
MOD_COMBOS = {
    "None": [],
    "Ctrl": [0x11],
    "Alt": [0x12],
    "Shift": [0x10],
    "Ctrl+Shift": [0x11, 0x10],
    "Ctrl+Alt": [0x11, 0x12],
    "Alt+Shift": [0x12, 0x10],
    "Ctrl+Alt+Shift": [0x11, 0x12, 0x10],
}


def is_mouse(key_name: str) -> bool:
    return key_name in MOUSE_MAP


def vk_of(key_name: str):
    """Return the virtual-key code, or None for an unknown key."""
    return VK_MAP.get(key_name)
