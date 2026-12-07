"""Click-through topmost screen overlay (hidden from OCR/capture) + physical ESC abort controller."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
from pathlib import Path
import threading
import time
from typing import Any, Iterator

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .safety import is_dry_run
from .winapi import (
    AC_SRC_ALPHA,
    AC_SRC_OVER,
    BITMAPINFOHEADER,
    BLENDFUNCTION,
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    LLKHF_INJECTED,
    LLKHF_LOWER_IL_INJECTED,
    MSG,
    POINT,
    SIZE,
    SW_HIDE,
    SW_SHOWNOACTIVATE,
    SWP_NOACTIVATE,
    SWP_SHOWWINDOW,
    ULW_ALPHA,
    VK_ESCAPE,
    WDA_EXCLUDEFROMCAPTURE,
    WH_KEYBOARD_LL,
    WM_APP,
    WM_DESTROY,
    WM_KEYDOWN,
    WM_SYSKEYDOWN,
    WNDCLASSEXW,
    WNDPROC,
    HWND_TOPMOST,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    ensure_dpi_aware,
    gdi32,
    get_window_rect,
    get_work_area,
    kernel32,
    user32,
)

WM_APP_SYNC = WM_APP + 1
WM_APP_HIDE = WM_APP + 2
WM_APP_DELAYED_HIDE = WM_APP + 3

_CYAN = (0, 216, 255)
_RED = (255, 78, 92)
_CLASS_NAME = "ControlMCPOverlayWindow"


class AutomationAbortedError(InterruptedError):
    """Raised immediately when the user physically presses ESC to stop desktop automation."""


def should_abort_from_hook_event(vk_code: int, flags: int, msg_type: int) -> bool:
    """Return True only on real physical key-down of VK_ESCAPE (ignoring SendInput-injected keys)."""
    if msg_type not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return False
    if vk_code != VK_ESCAPE:
        return False
    if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
        return False
    return True


@lru_cache(maxsize=32)
def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _rgba_pil_to_premultiplied_bgra(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img, dtype=np.uint16)
    alpha = arr[:, :, 3:4]
    rgb = (arr[:, :, :3] * alpha + 127) // 255
    bgra = np.empty_like(arr, dtype=np.uint8)
    bgra[:, :, 0] = rgb[:, :, 2]
    bgra[:, :, 1] = rgb[:, :, 1]
    bgra[:, :, 2] = rgb[:, :, 0]
    bgra[:, :, 3] = alpha[:, :, 0]
    return bgra


_BORDER_CACHE: dict[tuple[int, int, bool, int], np.ndarray] = {}


def _get_cached_border_bgra(w: int, h: int, aborted: bool, bw: int) -> np.ndarray:
    key = (w, h, aborted, bw)
    cached = _BORDER_CACHE.get(key)
    if cached is not None:
        return cached

    accent = _RED if aborted else _CYAN
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w - 1, h - 1), outline=(*accent, 235), width=bw)
    if w > 12 and h > 12:
        d.rectangle((bw, bw, w - 1 - bw, h - 1 - bw), outline=(*accent, 70), width=2)
    arr = _rgba_pil_to_premultiplied_bgra(img)
    if len(_BORDER_CACHE) >= 4:
        _BORDER_CACHE.clear()
    _BORDER_CACHE[key] = arr
    return arr


def render_overlay_premultiplied_bgra(
    width: int,
    height: int,
    message: str,
    aborted: bool = False,
    border_px: int = 4,
) -> bytes:
    """Render translucent border (cached) + HiDPI-scaled top pill into Win32 premultiplied BGRA bytes."""
    w = max(120, int(width))
    h = max(80, int(height))
    scale = max(1.0, min(w / 1450.0, 2.0))
    bw = max(2, min(round(border_px * min(scale, 1.5)), 10))
    out = _get_cached_border_bgra(w, h, aborted, bw).copy()

    f_bold = _load_font(max(16, round(18 * scale)), bold=True)
    f_reg = _load_font(max(15, round(16 * scale)), bold=False)
    f_badge = _load_font(max(13, round(14 * scale)), bold=True)
    accent = _RED if aborted else _CYAN

    # Floating status pill at top-center — rendered only in its tight bounding box (~40x faster)
    title = "ControlMCP"
    step_txt = (message or ("ПРЕРВАНО ПО ESC" if aborted else "Управление экраном")).strip()
    if len(step_txt) > 64:
        step_txt = step_txt[:61] + "..."
    badge = "Ctrl+Alt+R — продолжить" if aborted else "ESC • Стоп"

    pad_x = round(22 * scale)
    gap = round(16 * scale)
    dot_r = round(7 * scale)
    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    title_w = dummy.textlength(title, font=f_bold)
    step_w = dummy.textlength(step_txt, font=f_reg)
    badge_w = dummy.textlength(badge, font=f_badge) + round(28 * scale)
    pw = min(
        w - round(24 * scale),
        int(pad_x + dot_r * 2 + gap + title_w + gap * 2 + step_w + gap + badge_w + pad_x),
    )
    ph = round(48 * scale)
    if pw >= 200 and h >= ph + 20:
        x0 = (w - pw) // 2
        y0 = bw + round(10 * scale)

        pill_img = Image.new("RGBA", (pw + 2, ph + 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(pill_img)
        d.rounded_rectangle(
            (0, 0, pw, ph),
            radius=ph // 2,
            fill=(18, 22, 32, 236),
            outline=(*accent, 240),
            width=max(2, round(2 * scale)),
        )
        mid_y = ph // 2
        cx = pad_x
        if aborted:
            d.rectangle((cx, mid_y - dot_r, cx + dot_r * 2, mid_y + dot_r), fill=(*accent, 255))
        else:
            d.ellipse((cx, mid_y - dot_r, cx + dot_r * 2, mid_y + dot_r), fill=(*accent, 255))
        cx += dot_r * 2 + round(12 * scale)

        d.text((cx, mid_y), title, font=f_bold, fill=(242, 246, 255, 255), anchor="lm")
        cx += int(title_w) + gap
        sep_pad = round(10 * scale)
        d.line((cx, sep_pad, cx, ph - sep_pad), fill=(255, 255, 255, 65), width=max(1, round(scale)))
        cx += gap

        max_step_x = pw - int(badge_w) - round(18 * scale)
        if cx + 24 < max_step_x:
            d.text((cx, mid_y), step_txt, font=f_reg, fill=(216, 228, 244, 255), anchor="lm")

        b_pad_y = round(8 * scale)
        bx1 = pw - round(12 * scale)
        bx0 = max(cx + 8, bx1 - int(badge_w))
        d.rounded_rectangle(
            (bx0, b_pad_y, bx1, ph - b_pad_y),
            radius=max(10, (ph - b_pad_y * 2) // 2),
            fill=(*accent, 45),
            outline=(*accent, 195),
            width=max(1, round(1.5 * scale)),
        )
        d.text(((bx0 + bx1) // 2, mid_y), badge, font=f_badge, fill=(*accent, 255), anchor="mm")

        pill_bgra = _rgba_pil_to_premultiplied_bgra(pill_img)
        copy_w = min(pill_bgra.shape[1], w - x0)
        copy_h = min(pill_bgra.shape[0], h - y0)
        if copy_w > 0 and copy_h > 0:
            out[y0 : y0 + copy_h, x0 : x0 + copy_w] = pill_bgra[:copy_h, :copy_w]

    return out.tobytes()


VK_R = 0x52
VK_CONTROL = 0x11
VK_MENU = 0x12


def should_release_from_hook_event(
    vk_code: int, flags: int, msg_type: int, ctrl_down: bool, alt_down: bool
) -> bool:
    """True only on a physical Ctrl+Alt+R, the user's way to lift the ESC latch."""
    if msg_type not in (WM_KEYDOWN, WM_SYSKEYDOWN) or vk_code != VK_R:
        return False
    if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
        return False
    return ctrl_down and alt_down


def _esc_arm_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("DESKTOP_MCP_ESC_ARM_SECONDS", "60")))
    except ValueError:
        return 60.0


class OverlayController:
    """Thread-safe controller for the Windows overlay window and physical ESC abort hook."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.abort_event = threading.Event()
        self._aborted = False
        self._abort_by_user = False
        self._armed_until = 0.0
        self._session_active = False
        self._auto_show_override: bool | None = None
        self._active_ops = 0
        self._hwnd_target: int | None = None
        self._message = "Управление экраном"
        self._visible = False
        self._hide_deadline: float | None = None

        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._thread_ready = threading.Event()
        self._overlay_hwnd: int = 0
        self._hhook: Any = None
        self._wnd_proc_ref: Any = None
        self._hook_proc_ref: Any = None
        self._class_registered = False
        self._dib_dc: Any = None
        self._dib_hbmp: Any = None
        self._dib_old_bmp: Any = None
        self._dib_bits: int = 0
        self._dib_size: tuple[int, int] = (0, 0)
        self._last_update_post: float = 0.0

    def is_auto_show_enabled(self) -> bool:
        if self._auto_show_override is not None:
            return self._auto_show_override
        raw = os.environ.get("DESKTOP_MCP_OVERLAY", "1").strip().lower()
        return raw not in {"0", "false", "no", "off"}

    def _should_display_ui(self) -> bool:
        if is_dry_run():
            return False
        if self._aborted:
            return True
        return self._session_active or (self._active_ops > 0 and self.is_auto_show_enabled())

    def _target_rect(self) -> tuple[int, int, int, int]:
        hwnd = self._hwnd_target
        if hwnd is not None and user32.IsWindow(wintypes.HWND(hwnd)) and not user32.IsIconic(wintypes.HWND(hwnd)):
            try:
                l, t, r, b = get_window_rect(hwnd)
                if r - l >= 120 and b - t >= 80:
                    return l, t, r - l, b - t
            except OSError:
                pass
        wl, wt, wr, wb = get_work_area()
        return wl, wt, max(200, wr - wl), max(120, wb - wt)

    def _ensure_ui_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread_ready.clear()
        self._thread = threading.Thread(target=self._ui_loop, name="ControlMCPOverlay", daemon=True)
        self._thread.start()
        self._thread_ready.wait(timeout=1.5)

    def _install_hook(self) -> None:
        if self._hhook:
            return

        def _hook_cb(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and l_param:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if should_abort_from_hook_event(int(info.vkCode), int(info.flags), int(w_param)):
                    if self.is_esc_armed():
                        self.trigger_abort(reason="Нажата физическая клавиша ESC")
                elif self._aborted and should_release_from_hook_event(
                    int(info.vkCode),
                    int(info.flags),
                    int(w_param),
                    user32.GetAsyncKeyState(VK_CONTROL) < 0,
                    user32.GetAsyncKeyState(VK_MENU) < 0,
                ):
                    self.release_by_user()
            return int(user32.CallNextHookEx(self._hhook, n_code, w_param, l_param))

        self._hook_proc_ref = HOOKPROC(_hook_cb)
        hmod = kernel32.GetModuleHandleW(None)
        self._hhook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, hmod, 0)

    def _uninstall_hook(self) -> None:
        if self._hhook:
            user32.UnhookWindowsHookEx(self._hhook)
            self._hhook = None

    def _create_overlay_window(self) -> None:
        if self._overlay_hwnd:
            return
        ensure_dpi_aware()
        hinst = kernel32.GetModuleHandleW(None)
        if not self._class_registered:

            def _wnd_proc(hwnd: int, msg: int, w_param: int, l_param: int) -> int:
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(hwnd, msg, w_param, l_param))

            self._wnd_proc_ref = WNDPROC(_wnd_proc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wnd_proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = _CLASS_NAME
            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if atom:
                self._class_registered = True

        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex_style,
            _CLASS_NAME,
            "ControlMCP Overlay",
            WS_POPUP,
            0,
            0,
            200,
            100,
            None,
            None,
            hinst,
            None,
        )
        if hwnd:
            self._overlay_hwnd = int(hwnd)
            # Exclude overlay from MSS / WGC / PrintWindow captures so OCR and vision never see it
            user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE)

    def _release_dib(self) -> None:
        if self._dib_old_bmp and self._dib_dc:
            gdi32.SelectObject(self._dib_dc, self._dib_old_bmp)
        if self._dib_hbmp:
            gdi32.DeleteObject(self._dib_hbmp)
        if self._dib_dc:
            gdi32.DeleteDC(self._dib_dc)
        self._dib_dc = None
        self._dib_hbmp = None
        self._dib_old_bmp = None
        self._dib_bits = 0
        self._dib_size = (0, 0)

    def _ensure_dib(self, screen_dc: Any, w: int, h: int) -> bool:
        if self._dib_dc and self._dib_hbmp and self._dib_bits and self._dib_size == (w, h):
            return True
        self._release_dib()
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return False
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            if hbmp:
                gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            return False
        old_bmp = gdi32.SelectObject(mem_dc, hbmp)
        self._dib_dc = mem_dc
        self._dib_hbmp = hbmp
        self._dib_old_bmp = old_bmp
        self._dib_bits = int(bits.value)
        self._dib_size = (w, h)
        return True

    def _paint_and_show(self) -> None:
        if not self._overlay_hwnd:
            self._create_overlay_window()
        if not self._overlay_hwnd:
            return

        with self._lock:
            msg = self._message
            aborted = self._aborted
        l, t, w, h = self._target_rect()
        bgra = render_overlay_premultiplied_bgra(w, h, message=msg, aborted=aborted)

        hwnd = wintypes.HWND(self._overlay_hwnd)
        screen_dc = user32.GetWindowDC(None)
        try:
            if not screen_dc or not self._ensure_dib(screen_dc, w, h):
                return
            ctypes.memmove(self._dib_bits, bgra, len(bgra))

            pt_dst = POINT(l, t)
            pt_src = POINT(0, 0)
            sz = SIZE(w, h)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, l, t, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                self._dib_dc,
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            self._visible = True
        finally:
            if screen_dc:
                user32.ReleaseDC(None, screen_dc)

    def _hide_window(self) -> None:
        if self._overlay_hwnd:
            user32.ShowWindow(wintypes.HWND(self._overlay_hwnd), SW_HIDE)
        self._visible = False

    def _ui_loop(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = MSG()
        # Force Windows to allocate this thread's message queue before signaling ready
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._thread_ready.set()
        while True:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            if msg.message == WM_APP_SYNC:
                self._install_hook()  # stays installed so ESC also works between tool calls
                if self._should_display_ui():
                    self._paint_and_show()
                else:
                    self._hide_window()
            elif msg.message == WM_APP_HIDE:
                self._hide_window()
            elif msg.message == WM_APP_DELAYED_HIDE:
                if not self._session_active and self._active_ops <= 0 and not self._aborted:
                    self._hide_window()
            else:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

        self._uninstall_hook()
        self._release_dib()
        if self._overlay_hwnd:
            user32.DestroyWindow(wintypes.HWND(self._overlay_hwnd))
            self._overlay_hwnd = 0

    def _post_ui(self, msg_id: int) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, msg_id, 0, 0)

    def start(
        self,
        hwnd: int | None = None,
        message: str | None = None,
        auto_show: bool | None = None,
    ) -> dict[str, Any]:
        """Enable sticky overlay session + physical ESC listener."""
        self._ensure_agent_may_release()
        with self._lock:
            self._aborted = False
            self.abort_event.clear()
            self._session_active = True
            if hwnd is not None:
                self._hwnd_target = int(hwnd)
            if message is not None:
                self._message = str(message)
            else:
                self._message = "Сессия активна"
            if auto_show is not None:
                self._auto_show_override = bool(auto_show)

        if not is_dry_run():
            self._ensure_ui_thread()
            self._post_ui(WM_APP_SYNC)
        return self.status()

    def stop(self) -> dict[str, Any]:
        """Disable the sticky overlay session and hide the window."""
        with self._lock:
            self._session_active = False
            self._hwnd_target = None
            if self._active_ops <= 0:
                self._visible = False
        if self._thread_id:
            self._post_ui(WM_APP_SYNC if self._aborted else WM_APP_HIDE)
        return self.status()

    def is_esc_armed(self) -> bool:
        """ESC aborts during an operation, a session, and for a while after the last action."""
        return self._session_active or self._active_ops > 0 or time.monotonic() < self._armed_until

    def _ensure_agent_may_release(self) -> None:
        allow = os.environ.get("DESKTOP_MCP_ALLOW_AGENT_RESET", "").strip().lower() in {"1", "true", "yes"}
        if self._aborted and self._abort_by_user and not allow:
            raise PermissionError(
                "The user stopped automation with ESC. Only the user can resume it "
                "(physical Ctrl+Alt+R). Stop and tell the user."
            )

    def release_by_user(self) -> None:
        """Lift the latch after a physical Ctrl+Alt+R."""
        with self._lock:
            self._aborted = False
            self._abort_by_user = False
            self._armed_until = time.monotonic() + _esc_arm_seconds()
            self.abort_event.clear()
            self._message = "Готов к работе"
        if not is_dry_run() and self._thread_id:
            self._post_ui(WM_APP_SYNC if self._session_active else WM_APP_HIDE)

    def reset(self, auto_show: bool | None = None) -> dict[str, Any]:
        """Clear an abort the agent set itself. An ESC pressed by the user stays latched."""
        self._ensure_agent_may_release()
        with self._lock:
            self._aborted = False
            self.abort_event.clear()
            if auto_show is not None:
                self._auto_show_override = bool(auto_show)
            self._message = "Готов к работе"
        if not is_dry_run() and self._thread_id:
            self._post_ui(WM_APP_SYNC if self._session_active else WM_APP_HIDE)
        return self.status()

    def update(self, message: str | None = None, hwnd: int | None = None) -> dict[str, Any]:
        """Update displayed status message and/or target window bounds (throttled for rapid steps)."""
        hwnd_changed = False
        with self._lock:
            if message is not None:
                self._message = str(message)
            if hwnd is not None:
                new_hwnd = int(hwnd)
                hwnd_changed = new_hwnd != self._hwnd_target
                self._hwnd_target = new_hwnd
            now = time.monotonic()
            should_sync = (
                not is_dry_run()
                and (self._session_active or (self._active_ops > 0 and self.is_auto_show_enabled()))
                and (hwnd_changed or self._aborted or (now - self._last_update_post) >= 0.065)
            )
            if should_sync:
                self._last_update_post = now
        if should_sync:
            self._ensure_ui_thread()
            self._post_ui(WM_APP_SYNC)
        return self.status()

    def trigger_abort(
        self, reason: str = "Прервано пользователем (ESC)", by_user: bool = True
    ) -> dict[str, Any]:
        """Latch abort state, wake all waiting threads immediately, and switch overlay to red."""
        with self._lock:
            self._abort_by_user = by_user or (self._aborted and self._abort_by_user)
            self._aborted = True
            self._message = f"ПРЕРВАНО • {reason}" if "ESC" not in reason else reason
            self.abort_event.set()
        if not is_dry_run() and self._thread_id:
            self._post_ui(WM_APP_SYNC)
        return self.status()

    def check_abort(self) -> None:
        """Raise AutomationAbortedError immediately if ESC abort has been triggered."""
        if self._aborted or self.abort_event.is_set():
            raise AutomationAbortedError(
                "ControlMCP automation was stopped (ESC). Do not retry: tell the user. "
                "Only the user can resume, with a physical Ctrl+Alt+R."
            )

    def interruptible_sleep(self, seconds: float) -> None:
        """Sleep up to `seconds`, waking up instantaneously and raising if ESC is pressed."""
        self.check_abort()
        if seconds <= 0:
            return
        if self.abort_event.wait(timeout=seconds):
            self.check_abort()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "session_active": self._session_active,
                "auto_show": self.is_auto_show_enabled(),
                "visible": self._visible,
                "aborted": self._aborted,
                "aborted_by_user": self._aborted and self._abort_by_user,
                "esc_armed": self.is_esc_armed(),
                "active_ops": self._active_ops,
                "target_hwnd": self._hwnd_target,
                "message": self._message,
                "hook_installed": bool(self._hhook),
            }

    @contextmanager
    def operation(self, message: str, hwnd: int | None = None) -> Iterator[None]:
        """Guard an automation tool call: check latched abort, show overlay & ESC hook, clean up after."""
        self.check_abort()
        with self._lock:
            self._active_ops += 1
            self._message = message
            if hwnd is not None:
                self._hwnd_target = int(hwnd)

        if not is_dry_run():  # the ESC hook is needed even when the overlay is hidden
            self._ensure_ui_thread()
            self._post_ui(WM_APP_SYNC)

        try:
            yield
        finally:
            should_hide = False
            with self._lock:
                self._active_ops = max(0, self._active_ops - 1)
                self._armed_until = time.monotonic() + _esc_arm_seconds()
                if self._active_ops == 0 and not self._session_active and not self._aborted:
                    should_hide = True
                    self._hwnd_target = None

            # A latched abort keeps the red notice on screen until the user releases it.
            if should_hide and self._thread_id:
                self._post_ui(WM_APP_DELAYED_HIDE)


_MANAGER = OverlayController()


def get_overlay_controller() -> OverlayController:
    return _MANAGER


def check_abort() -> None:
    _MANAGER.check_abort()


def interruptible_sleep(seconds: float) -> None:
    _MANAGER.interruptible_sleep(seconds)


def update_overlay(message: str | None = None, hwnd: int | None = None) -> dict[str, Any]:
    return _MANAGER.update(message=message, hwnd=hwnd)


def overlay_operation(message: str, hwnd: int | None = None):
    return _MANAGER.operation(message=message, hwnd=hwnd)
