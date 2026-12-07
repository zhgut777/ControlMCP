"""Win32 SendInput-based mouse, keyboard, hotkey, and clipboard control."""

from __future__ import annotations

import ctypes
import io
from pathlib import Path
import time
from typing import Iterable

from .overlay import check_abort, interruptible_sleep

from .winapi import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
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
    MOUSEINPUT,
    ensure_dpi_aware,
    get_clipboard_files,
    get_clipboard_text,
    get_cursor_pos,
    get_virtual_screen_bounds,
    restore_clipboard,
    set_clipboard_dib,
    set_clipboard_files,
    set_clipboard_text,
    snapshot_clipboard,
    user32,
)

WHEEL_DELTA = 120
PASTE_SETTLE_S = 0.3  # time given to the target app to read the clipboard before it is restored

# Virtual key table
VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    " ": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "arrowleft": 0x25,
    "leftarrow": 0x25,
    "up": 0x26,
    "arrowup": 0x26,
    "uparrow": 0x26,
    "right": 0x27,
    "arrowright": 0x27,
    "rightarrow": 0x27,
    "down": 0x28,
    "arrowdown": 0x28,
    "downarrow": 0x28,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "snapshot": 0x2C,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "contextmenu": 0x5D,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "plus": 0xBB,
    "equal": 0xBB,
    "equals": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
    "dot": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "grave": 0xC0,
    "backtick": 0xC0,
    "lbracket": 0xDB,
    "rbracket": 0xDD,
}

for _i in range(1, 25):
    VK_MAP[f"f{_i}"] = 0x6F + _i

for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())

for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS = {
    0x21,  # PageUp
    0x22,  # PageDown
    0x23,  # End
    0x24,  # Home
    0x25,  # Left
    0x26,  # Up
    0x27,  # Right
    0x28,  # Down
    0x2C,  # PrintScreen
    0x2D,  # Insert
    0x2E,  # Delete
    0x5B,  # LWin
    0x5C,  # RWin
    0x5D,  # Apps
    0xA3,  # RCtrl
    0xA5,  # RAlt
}

BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def _send_inputs(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise ctypes.WinError(ctypes.get_last_error())


def to_absolute_virtual_coords(x: int, y: int) -> tuple[int, int]:
    """Convert physical virtual-screen pixel coordinates into 0..65535 SendInput range."""
    v_left, v_top, v_width, v_height = get_virtual_screen_bounds()
    clamped_x = max(v_left, min(x, v_left + v_width - 1))
    clamped_y = max(v_top, min(y, v_top + v_height - 1))
    nx = round((clamped_x - v_left) * 65535 / max(1, v_width - 1))
    ny = round((clamped_y - v_top) * 65535 / max(1, v_height - 1))
    return nx, ny


def _mouse_event(dx: int, dy: int, flags: int, mouse_data: int = 0) -> INPUT:
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=dx,
            dy=dy,
            mouseData=mouse_data,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        ),
    )


def _key_event(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(
            wVk=vk,
            wScan=scan,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        ),
    )


def mouse_move(x: int, y: int) -> tuple[int, int]:
    """Move cursor to exact virtual-screen pixel coordinates."""
    ensure_dpi_aware()
    nx, ny = to_absolute_virtual_coords(int(x), int(y))
    _send_inputs([_mouse_event(nx, ny, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])
    return get_cursor_pos()


def _send_modifier_events(modifiers: Iterable[str], key_up: bool) -> list[str]:
    mod_list = [str(m).strip() for m in modifiers if str(m).strip()]
    events: list[INPUT] = []
    ordered = reversed(mod_list) if key_up else mod_list
    for name in ordered:
        vk = resolve_vk(name)
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        flags = ext | (KEYEVENTF_KEYUP if key_up else 0)
        events.append(_key_event(vk=vk, flags=flags))
    if events:
        _send_inputs(events)
    return mod_list


def mouse_click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    modifiers: list[str] | None = None,
) -> dict[str, object]:
    """Move (if x, y given) and click the mouse button, optionally holding modifier keys."""
    ensure_dpi_aware()
    btn = button.lower().strip()
    if btn not in BUTTON_FLAGS:
        raise ValueError("button must be 'left', 'right', or 'middle'")
    if clicks < 1 or clicks > 50:
        raise ValueError("clicks must be between 1 and 50")

    down_flag, up_flag = BUTTON_FLAGS[btn]
    if x is not None and y is not None:
        mouse_move(int(x), int(y))
        time.sleep(0.004)

    held: list[str] = []
    if modifiers:
        held = _send_modifier_events(modifiers, key_up=False)
        time.sleep(0.004)

    try:
        for i in range(clicks):
            check_abort()
            _send_inputs([_mouse_event(0, 0, down_flag), _mouse_event(0, 0, up_flag)])
            if i + 1 < clicks and interval_ms > 0:
                interruptible_sleep(interval_ms / 1000.0)
    finally:
        if held:
            _send_modifier_events(held, key_up=True)

    cx, cy = get_cursor_pos()
    res: dict[str, object] = {"x": cx, "y": cy, "button": btn, "clicks": clicks}
    if held:
        res["modifiers"] = held
    return res


def mouse_button_action(
    action: str,
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
) -> dict[str, object]:
    """Perform fine-grained pointer actions: 'hover', 'down', or 'up'."""
    ensure_dpi_aware()
    act = action.lower().strip()
    btn = button.lower().strip()
    if btn not in BUTTON_FLAGS:
        raise ValueError("button must be 'left', 'right', or 'middle'")

    if x is not None and y is not None:
        mouse_move(int(x), int(y))
        time.sleep(0.004)

    down_flag, up_flag = BUTTON_FLAGS[btn]
    if act == "hover":
        pass
    elif act == "down":
        _send_inputs([_mouse_event(0, 0, down_flag)])
    elif act == "up":
        _send_inputs([_mouse_event(0, 0, up_flag)])
    else:
        raise ValueError("action must be 'hover', 'down', or 'up'")

    cx, cy = get_cursor_pos()
    return {"action": act, "button": btn, "x": cx, "y": cy}


def mouse_drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    button: str = "left",
    steps: int = 16,
    duration_ms: int = 250,
) -> dict[str, object]:
    """Press and drag from (x1, y1) to (x2, y2)."""
    ensure_dpi_aware()
    btn = button.lower().strip()
    if btn not in BUTTON_FLAGS:
        raise ValueError("button must be 'left', 'right', or 'middle'")
    steps = max(1, min(steps, 100))
    down_flag, up_flag = BUTTON_FLAGS[btn]

    mouse_move(x1, y1)
    time.sleep(0.02)
    _send_inputs([_mouse_event(0, 0, down_flag)])

    step_delay = max(0.0, duration_ms / 1000.0 / steps)
    try:
        for i in range(1, steps + 1):
            check_abort()
            ix = round(x1 + (x2 - x1) * (i / steps))
            iy = round(y1 + (y2 - y1) * (i / steps))
            nx, ny = to_absolute_virtual_coords(ix, iy)
            _send_inputs(
                [_mouse_event(nx, ny, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]
            )
            if step_delay > 0:
                interruptible_sleep(step_delay)
    finally:
        _send_inputs([_mouse_event(0, 0, up_flag)])

    cx, cy = get_cursor_pos()
    return {"from": [x1, y1], "to": [cx, cy], "button": btn}


def mouse_scroll(
    clicks: int,
    x: int | None = None,
    y: int | None = None,
    horizontal: bool = False,
) -> dict[str, object]:
    """Scroll mouse wheel. Positive = up/right, negative = down/left."""
    ensure_dpi_aware()
    if x is not None and y is not None:
        mouse_move(int(x), int(y))
        time.sleep(0.015)

    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    delta = int(clicks * WHEEL_DELTA) & 0xFFFFFFFF
    _send_inputs([_mouse_event(0, 0, flag, mouse_data=delta)])
    cx, cy = get_cursor_pos()
    return {"x": cx, "y": cy, "clicks": clicks, "horizontal": horizontal}


def resolve_vk(key: str) -> int:
    """Resolve a human-readable key name or single character into a Win32 virtual-key code."""
    normalized = key.lower().strip()
    if normalized in VK_MAP:
        return VK_MAP[normalized]
    # Normalize separator variants like 'page_up', 'page-down', 'caps_lock', 'arrow_up'
    compact = normalized.replace("_", "").replace("-", "").replace(" ", "")
    if compact in VK_MAP:
        return VK_MAP[compact]
    if len(key) == 1:
        scanned = _scan_char(key)
        if scanned is not None:
            return scanned[0]
    raise ValueError(f"Unknown key name: {key!r}")


def _scan_char(char: str) -> tuple[int, list[int]] | None:
    """Virtual key plus required modifiers for a character in the foreground window's layout."""
    foreground = user32.GetForegroundWindow()
    thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    result = user32.VkKeyScanExW(char, user32.GetKeyboardLayout(thread))
    vk = result & 0xFF
    if vk == 0xFF:
        result = user32.VkKeyScanW(char)
        vk = result & 0xFF
        if vk == 0xFF:
            return None
    state = (result >> 8) & 0xFF
    modifiers = [code for bit, code in ((1, 0x10), (2, 0x11), (4, 0x12)) if state & bit]
    return vk, modifiers


def resolve_key(key: str) -> tuple[int, list[int]]:
    """Like `resolve_vk`, but also reports modifiers a typed character needs ('?' needs Shift)."""
    vk = resolve_vk(key)
    normalized = key.lower().strip()
    if normalized in VK_MAP or len(key) != 1:
        return vk, []
    scanned = _scan_char(key)
    return scanned if scanned is not None else (vk, [])


def press_hotkey(keys: Iterable[str]) -> list[str]:
    """Press a single key or simultaneous key combination (e.g. ['ctrl', 'shift', 's'])."""
    check_abort()
    ensure_dpi_aware()
    key_list = [k for k in keys if str(k).strip()]
    if not key_list:
        raise ValueError("keys must not be empty")

    vks: list[int] = []
    for key in key_list:
        vk, modifiers = resolve_key(key)
        for code in (*modifiers, vk):
            if code not in vks:
                vks.append(code)
    downs: list[INPUT] = []
    ups: list[INPUT] = []

    for vk in vks:
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        downs.append(_key_event(vk=vk, flags=ext))
    for vk in reversed(vks):
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        ups.append(_key_event(vk=vk, flags=ext | KEYEVENTF_KEYUP))

    _send_inputs(downs)
    time.sleep(0.005)
    _send_inputs(ups)
    return key_list


def type_text(
    text: str,
    interval_ms: int = 0,
    press_enter: bool = False,
    paste: bool = False,
) -> dict[str, object]:
    """Type arbitrary Unicode text (or fast clipboard paste when `paste=True`)."""
    ensure_dpi_aware()
    if paste:
        check_abort()
        try:
            saved = snapshot_clipboard()
        except OSError:
            saved = None
        set_clipboard_text(text)
        try:
            time.sleep(0.01)
            press_hotkey(["ctrl", "v"])
            if press_enter:
                time.sleep(0.01)
                press_hotkey(["enter"])
        finally:
            if saved is not None:
                time.sleep(PASTE_SETTLE_S)
                try:
                    restore_clipboard(saved)
                except OSError:
                    pass
        return {"typed_chars": len(text), "pressed_enter": press_enter, "pasted": True}
    utf16_bytes = text.encode("utf-16-le")
    code_units = [
        int.from_bytes(utf16_bytes[i : i + 2], "little")
        for i in range(0, len(utf16_bytes), 2)
    ]

    if interval_ms <= 0:
        events: list[INPUT] = []
        for unit in code_units:
            if unit == 0x000A:  # \n -> Enter
                events.append(_key_event(vk=0x0D, flags=0))
                events.append(_key_event(vk=0x0D, flags=KEYEVENTF_KEYUP))
            elif unit == 0x000D:  # skip \r in \r\n
                continue
            elif unit == 0x0009:  # \t -> Tab
                events.append(_key_event(vk=0x09, flags=0))
                events.append(_key_event(vk=0x09, flags=KEYEVENTF_KEYUP))
            else:
                events.append(_key_event(vk=0, scan=unit, flags=KEYEVENTF_UNICODE))
                events.append(_key_event(vk=0, scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        # Send in chunks to avoid SendInput buffer limits on long strings
        for idx in range(0, len(events), 200):
            check_abort()
            _send_inputs(events[idx : idx + 200])
    else:
        delay = interval_ms / 1000.0
        for unit in code_units:
            check_abort()
            if unit == 0x000A:
                press_hotkey(["enter"])
            elif unit == 0x000D:
                continue
            elif unit == 0x0009:
                press_hotkey(["tab"])
            else:
                _send_inputs(
                    [
                        _key_event(vk=0, scan=unit, flags=KEYEVENTF_UNICODE),
                        _key_event(vk=0, scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                    ]
                )
            interruptible_sleep(delay)

    if press_enter:
        press_hotkey(["enter"])

    return {"typed_chars": len(text), "pressed_enter": press_enter}


def clipboard_get() -> str:
    """Read text currently stored on the Windows clipboard."""
    return get_clipboard_text()


def clipboard_set(text: str) -> dict[str, int]:
    """Set text on the Windows clipboard."""
    set_clipboard_text(text)
    return {"length": len(text)}


def clipboard_set_image(image_path: str) -> dict[str, object]:
    """Load an image file (PNG/JPEG/BMP/WEBP) and put it on the Windows clipboard as CF_DIB."""
    from PIL import Image

    src = Path(image_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Image file not found: {src}")
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="BMP")
        w, h = rgb.size
    dib = buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER for CF_DIB
    set_clipboard_dib(dib)
    return {"image_path": str(src), "width": w, "height": h, "bytes": len(dib)}


def clipboard_set_files(paths: list[str]) -> dict[str, object]:
    """Copy a list of file/folder paths onto the Windows clipboard (CF_HDROP)."""
    resolved = set_clipboard_files(paths)
    return {"files": resolved, "count": len(resolved)}


def clipboard_get_files() -> list[str]:
    """Read file/folder paths from the Windows clipboard (CF_HDROP)."""
    return get_clipboard_files()
