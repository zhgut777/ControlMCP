"""Monitor inspection and screenshot capture with DPI & coordinate scaling metadata."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import threading
import time
from typing import Any

import mss
import numpy as np
from PIL import Image, ImageChops, ImageDraw

from .overlay import check_abort, interruptible_sleep
from .safety import logger, process_rules_active, is_process_allowed
from .winapi import (
    ensure_dpi_aware,
    get_cursor_pos,
    get_cursor_status,
    get_process_name,
    get_virtual_screen_bounds,
    get_window_pid,
    get_window_rect,
    user32,
)

BROWSER_PROCESSES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "yandex.exe",
    "browser.exe",
}

_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "ControlMCPOverlayWindow"}

_thread_local = threading.local()


def _get_mss() -> Any:
    """Reuse a thread-local MSS instance to avoid recreating GDI device contexts on every grab."""
    factory = mss.MSS
    cached = getattr(_thread_local, "mss_cache", None)
    if cached is not None and cached[0] is factory:
        return cached[1]
    inst = factory()
    _thread_local.mss_cache = (factory, inst)
    return inst


@dataclass(slots=True)
class CaptureResult:
    """Captured screenshot image bytes plus exact coordinate-mapping metadata."""

    image_bytes: bytes
    mime_type: str
    origin_x: int
    origin_y: int
    captured_width: int
    captured_height: int
    output_width: int
    output_height: int
    scale_x: float
    scale_y: float
    saved_path: str | None = None

    def to_metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "captured_width": self.captured_width,
            "captured_height": self.captured_height,
            "output_width": self.output_width,
            "output_height": self.output_height,
            "scale_x": round(self.scale_x, 6),
            "scale_y": round(self.scale_y, 6),
        }
        if self.saved_path:
            meta["saved_path"] = self.saved_path
        return meta


def get_monitors() -> list[dict[str, Any]]:
    """Return all monitors (index 0 = combined virtual desktop, 1..N = individual displays)."""
    ensure_dpi_aware()
    result: list[dict[str, Any]] = []
    with mss.MSS() as sct:
        for idx, mon in enumerate(sct.monitors):
            dpi_scale = _get_monitor_dpi_scale(mon["left"] + 1, mon["top"] + 1) if idx > 0 else None
            entry: dict[str, Any] = {
                "monitor_id": idx,
                "is_virtual_desktop": idx == 0,
                "left": mon["left"],
                "top": mon["top"],
                "width": mon["width"],
                "height": mon["height"],
            }
            if dpi_scale is not None:
                entry["dpi_scale"] = dpi_scale
            result.append(entry)
    return result


def _get_monitor_dpi_scale(x: int, y: int) -> float | None:
    try:
        from .winapi import POINT, shcore

        if shcore is None:
            return None
        MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromPoint(POINT(x, y), MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        dpi_x = wintypes.UINT(0)
        dpi_y = wintypes.UINT(0)
        hr = shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        if hr == 0 and dpi_x.value > 0:
            return round(dpi_x.value / 96.0, 3)
    except Exception:
        return None
    return None


def _draw_cursor_marker(img: Image.Image, origin_x: int, origin_y: int, cap_w: int, cap_h: int) -> None:
    """Draw a subtle crosshair at the current cursor position before resizing."""
    try:
        cx, cy = get_cursor_pos()
    except OSError:
        return
    rx = cx - origin_x
    ry = cy - origin_y
    if not (0 <= rx < cap_w and 0 <= ry < cap_h):
        return
    draw = ImageDraw.Draw(img)
    r = 8
    draw.ellipse((rx - r, ry - r, rx + r, ry + r), outline=(255, 50, 50), width=2)
    draw.line((rx - 14, ry, rx + 14, ry), fill=(255, 50, 50), width=2)
    draw.line((rx, ry - 14, rx, ry + 14), fill=(255, 50, 50), width=2)


def _draw_coordinate_grid(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    cap_w: int,
    cap_h: int,
    step: int = 200,
) -> None:
    """Overlay a fast in-place RGB coordinate grid without expensive RGBA compositing."""
    step = max(50, min(int(step), 1000))
    draw = ImageDraw.Draw(img)
    out_w, out_h = img.size
    sx = cap_w / out_w
    sy = cap_h / out_h

    first_x = ((origin_x + step - 1) // step) * step
    for wx in range(first_x, origin_x + cap_w, step):
        ox = round((wx - origin_x) / sx)
        if 0 <= ox < out_w:
            draw.line((ox, 0, ox, out_h), fill=(0, 150, 180), width=1)
            label = str(wx)
            draw.rectangle((ox + 2, 2, ox + 2 + len(label) * 7 + 4, 16), fill=(0, 0, 0))
            draw.text((ox + 4, 3), label, fill=(0, 240, 255))

    first_y = ((origin_y + step - 1) // step) * step
    for wy in range(first_y, origin_y + cap_h, step):
        oy = round((wy - origin_y) / sy)
        if 0 <= oy < out_h:
            draw.line((0, oy, out_w, oy), fill=(0, 150, 180), width=1)
            label = str(wy)
            draw.rectangle((2, oy + 2, 2 + len(label) * 7 + 4, oy + 16), fill=(0, 0, 0))
            draw.text((4, oy + 3), label, fill=(0, 240, 255))


def _grab_pil_image(
    monitor_id: int = 0,
    region: dict[str, int] | None = None,
) -> tuple[Image.Image, int, int]:
    sct = _get_mss()
    if region is not None:
        grab_box = {
            "left": int(region["left"]),
            "top": int(region["top"]),
            "width": int(region["width"]),
            "height": int(region["height"]),
        }
        if grab_box["width"] <= 0 or grab_box["height"] <= 0:
            raise ValueError("Capture region width and height must be positive")
    else:
        if monitor_id < 0 or monitor_id >= len(sct.monitors):
            raise ValueError(
                f"Invalid monitor_id={monitor_id}; available: 0..{len(sct.monitors) - 1}"
            )
        grab_box = sct.monitors[monitor_id]

    raw = sct.grab(grab_box)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    left, top = int(grab_box["left"]), int(grab_box["top"])
    if process_rules_active():
        _mask_disallowed_windows(img, left, top)
    return img, left, top


def _mask_disallowed_windows(img: Image.Image, origin_x: int, origin_y: int) -> None:
    """Black out the visible parts of windows that the process lists forbid."""
    from .uia import list_windows
    from .winapi import is_window_click_through, is_window_cloaked

    mask = Image.new("L", img.size, 0)
    draw = ImageDraw.Draw(mask)
    # EnumWindows lists top-most first, so paint from the bottom up to respect occlusion.
    for win in reversed(list_windows(only_visible=True, include_untitled=True)):
        if win["is_minimized"] or is_window_cloaked(win["hwnd"]):
            continue
        allowed = win["class_name"] in _SHELL_CLASSES or is_process_allowed(win["process"])
        if allowed and is_window_click_through(win["hwnd"]):
            continue
        rect = win["rect"]
        box = (
            rect["left"] - origin_x,
            rect["top"] - origin_y,
            rect["right"] - origin_x - 1,
            rect["bottom"] - origin_y - 1,
        )
        if box[2] >= box[0] and box[3] >= box[1]:
            draw.rectangle(box, fill=0 if allowed else 255)
    if mask.getbbox() is not None:
        img.paste((0, 0, 0), (0, 0), mask)


def _frame_changed_ratio(img_a: Image.Image, img_b: Image.Image, pixel_delta: int = 12) -> float:
    """Return fraction (0..1) of thumbnail pixels whose luma changed by >= pixel_delta."""
    diff = ImageChops.difference(img_a, img_b).convert("L")
    hist = diff.histogram()
    total = img_a.width * img_a.height
    if total <= 0:
        return 0.0
    delta = max(1, min(int(pixel_delta), 255))
    unchanged = sum(hist[:delta])
    return (total - unchanged) / total


def wait_until_stable(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    timeout_ms: int = 5000,
    stable_ms: int = 350,
    poll_ms: int = 100,
    require_change: bool = True,
    noise_threshold: float = 0.004,
    pixel_delta: int = 12,
) -> dict[str, Any]:
    """Poll screen/window frames quickly until UI settles below `noise_threshold` for `stable_ms`."""
    ensure_dpi_aware()
    if hwnd is not None and region is None:
        region = get_window_capture_region(hwnd)

    timeout_s = max(0.1, min(timeout_ms, 30000) / 1000.0)
    stable_s = max(0.1, min(stable_ms, 15000) / 1000.0)
    poll_s = max(0.04, min(poll_ms, 1000) / 1000.0)
    thresh = max(0.0, min(float(noise_threshold), 1.0))

    def _thumb() -> Image.Image:
        img, _, _ = _grab_pil_image(monitor_id=monitor_id, region=region)
        return img.resize((160, 90), Image.Resampling.BILINEAR)

    start = time.perf_counter()
    initial = _thumb()
    prev = initial
    changed = not require_change
    stable_since = start
    last_ratio = 0.0

    while True:
        check_abort()
        now = time.perf_counter()
        if now - start >= timeout_s:
            return {
                "stable": False,
                "changed": changed,
                "elapsed_ms": round((now - start) * 1000),
                "last_diff_ratio": round(last_ratio, 5),
            }
        interruptible_sleep(poll_s)
        curr = _thumb()
        now = time.perf_counter()

        if not changed:
            last_ratio = _frame_changed_ratio(initial, curr, pixel_delta=pixel_delta)
            if last_ratio > thresh:
                changed = True
                stable_since = now
            prev = curr
            continue

        last_ratio = _frame_changed_ratio(prev, curr, pixel_delta=pixel_delta)
        if last_ratio > thresh:
            stable_since = now
            prev = curr
        elif now - stable_since >= stable_s:
            return {
                "stable": True,
                "changed": changed,
                "elapsed_ms": round((now - start) * 1000),
                "last_diff_ratio": round(last_ratio, 5),
            }


def _encode_capture_image(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    max_width: int = 1024,
    image_format: str = "jpeg",
    show_cursor: bool = True,
    grid: bool = False,
    grid_step: int = 200,
    grayscale: bool = False,
    save_path: str | None = None,
) -> CaptureResult:
    fmt = image_format.lower().strip()
    if fmt not in {"png", "jpeg", "jpg", "webp"}:
        raise ValueError("image_format must be 'png', 'jpeg', or 'webp'")

    cap_w, cap_h = img.size
    if grayscale:
        img = img.convert("L").convert("RGB")
    if show_cursor:
        _draw_cursor_marker(img, origin_x, origin_y, cap_w, cap_h)

    if max_width > 0 and cap_w > max_width:
        ratio = max_width / cap_w
        out_w = max_width
        out_h = max(1, round(cap_h * ratio))
        img = img.resize((out_w, out_h), Image.Resampling.BILINEAR)
    else:
        out_w, out_h = cap_w, cap_h

    if grid:
        _draw_coordinate_grid(img, origin_x, origin_y, cap_w, cap_h, step=grid_step)

    buf = io.BytesIO()
    if fmt in {"jpeg", "jpg"}:
        img.save(buf, format="JPEG", quality=72, optimize=False)
        mime_type = "image/jpeg"
    elif fmt == "webp":
        img.save(buf, format="WEBP", quality=75, method=0)
        mime_type = "image/webp"
    else:
        img.save(buf, format="PNG", compress_level=1, optimize=False)
        mime_type = "image/png"

    data = buf.getvalue()
    resolved_path: str | None = None
    if save_path:
        target = Path(save_path).expanduser().resolve()
        if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("save_path must end with .png, .jpg, .jpeg or .webp")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        resolved_path = str(target)

    return CaptureResult(
        image_bytes=data,
        mime_type=mime_type,
        origin_x=origin_x,
        origin_y=origin_y,
        captured_width=cap_w,
        captured_height=cap_h,
        output_width=out_w,
        output_height=out_h,
        scale_x=cap_w / out_w,
        scale_y=cap_h / out_h,
        saved_path=resolved_path,
    )


def capture_screen(
    monitor_id: int = 0,
    region: dict[str, int] | None = None,
    max_width: int = 1024,
    image_format: str = "jpeg",
    show_cursor: bool = True,
    grid: bool = False,
    grid_step: int = 200,
    grayscale: bool = False,
    save_path: str | None = None,
) -> CaptureResult:
    """Capture a monitor or explicit {left, top, width, height} region."""
    ensure_dpi_aware()
    img, origin_x, origin_y = _grab_pil_image(monitor_id=monitor_id, region=region)
    return _encode_capture_image(
        img=img,
        origin_x=origin_x,
        origin_y=origin_y,
        max_width=max_width,
        image_format=image_format,
        show_cursor=show_cursor,
        grid=grid,
        grid_step=grid_step,
        grayscale=grayscale,
        save_path=save_path,
    )


def get_window_capture_region(hwnd: int) -> dict[str, int]:
    """Return the visible virtual-screen-clamped region dict for a window handle."""
    ensure_dpi_aware()
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        raise ValueError(f"Window handle {hwnd} does not exist")

    left, top, right, bottom = get_window_rect(hwnd)
    vx, vy, vw, vh = get_virtual_screen_bounds()
    c_left = max(left, vx)
    c_top = max(top, vy)
    c_right = min(right, vx + vw)
    c_bottom = min(bottom, vy + vh)

    if c_right <= c_left or c_bottom <= c_top:
        raise ValueError(f"Window {hwnd} is minimized or outside the visible virtual screen")

    return {
        "left": c_left,
        "top": c_top,
        "width": c_right - c_left,
        "height": c_bottom - c_top,
    }


def resolve_content_region(
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    monitor_id: int = 1,
    exclude_top_px: int = 0,
    content_only: bool = False,
) -> dict[str, int] | None:
    """Optionally trim top window chrome / browser tabs+URL bar from a region, window, or monitor."""
    trim = max(0, int(exclude_top_px or 0))
    if not content_only and trim <= 0:
        return region

    if region is not None:
        base = {
            "left": int(region["left"]),
            "top": int(region["top"]),
            "width": int(region["width"]),
            "height": int(region["height"]),
        }
    elif hwnd is not None:
        base = get_window_capture_region(hwnd)
    else:
        sct = _get_mss()
        if monitor_id < 0 or monitor_id >= len(sct.monitors):
            raise ValueError(
                f"Invalid monitor_id={monitor_id}; available: 0..{len(sct.monitors) - 1}"
            )
        mon = sct.monitors[monitor_id]
        base = {
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": int(mon["width"]),
            "height": int(mon["height"]),
        }

    if trim <= 0 and content_only:
        dpi_scale = _get_monitor_dpi_scale(base["left"] + 1, base["top"] + 1) or 1.0
        proc = ""
        if hwnd is not None:
            try:
                proc = get_process_name(get_window_pid(hwnd)).lower()
            except Exception:
                proc = ""
        base_chrome_px = 105 if proc in BROWSER_PROCESSES else 44
        trim = round(base_chrome_px * dpi_scale)

    max_trim = max(0, base["height"] - 40)
    applied = min(trim, max_trim)
    if applied <= 0:
        return base
    return {
        "left": base["left"],
        "top": base["top"] + applied,
        "width": base["width"],
        "height": base["height"] - applied,
    }


def _crop_dwm_frame(img: Image.Image, win_left: int, win_top: int, hwnd: int) -> tuple[Image.Image, int, int]:
    """Crop invisible Win11 shadow border to align bitmap origin/size with DWM extended frame bounds."""
    w, h_px = img.size
    try:
        dwm_l, dwm_t, dwm_r, dwm_b = get_window_rect(hwnd)
    except OSError:
        return img, win_left, win_top
    crop_l = max(0, dwm_l - win_left)
    crop_t = max(0, dwm_t - win_top)
    crop_r = min(w, dwm_r - win_left)
    crop_b = min(h_px, dwm_b - win_top)
    if crop_r > crop_l and crop_b > crop_t:
        if (crop_l, crop_t, crop_r, crop_b) != (0, 0, w, h_px):
            img = img.crop((crop_l, crop_t, crop_r, crop_b))
        return img, win_left + crop_l, win_top + crop_t
    return img, win_left, win_top


_wgc_loop_lock = threading.Lock()
_wgc_loop: asyncio.AbstractEventLoop | None = None
_wgc_thread: threading.Thread | None = None


def _get_wgc_loop() -> asyncio.AbstractEventLoop:
    """Keep a single warm background asyncio loop for WGC surface copies."""
    global _wgc_loop, _wgc_thread
    if _wgc_loop is not None and _wgc_thread is not None and _wgc_thread.is_alive():
        return _wgc_loop
    with _wgc_loop_lock:
        if _wgc_loop is not None and _wgc_thread is not None and _wgc_thread.is_alive():
            return _wgc_loop
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        t = threading.Thread(target=_runner, name="ControlMCPWGC", daemon=True)
        t.start()
        ready.wait(timeout=1.0)
        _wgc_loop = loop
        _wgc_thread = t
        return loop


async def _copy_surface(surface: Any) -> Any:
    # A WinRT async operation is awaitable but not a coroutine, so it needs this wrapper.
    import winrt.windows.graphics.imaging as wgi

    return await wgi.SoftwareBitmap.create_copy_from_surface_async(surface)


def _run_async_coro(coro: Any) -> Any:
    return asyncio.run_coroutine_threadsafe(coro, _get_wgc_loop()).result(timeout=3.0)


_wgc_lock = threading.Lock()
_wgc_device_cache: Any = None


def _get_wgc_direct3d_device() -> Any:
    """Create and cache a WinRT IDirect3DDevice backed by D3D11 BGRA support."""
    global _wgc_device_cache
    if _wgc_device_cache is not None:
        return _wgc_device_cache
    with _wgc_lock:
        if _wgc_device_cache is not None:
            return _wgc_device_cache
        import winrt._winrt as w_rt
        import winrt.windows.graphics.directx.direct3d11 as wgdd

        d3d11 = ctypes.WinDLL("d3d11")
        dev = ctypes.c_void_p()
        hr = d3d11.D3D11CreateDevice(None, 1, None, 0x20, None, 0, 7, ctypes.byref(dev), None, None)
        if hr != 0 or not dev.value:
            raise OSError(f"D3D11CreateDevice failed: {hr:#x}")
        insp = ctypes.c_void_p()
        hr2 = d3d11.CreateDirect3D11DeviceFromDXGIDevice(dev, ctypes.byref(insp))
        if hr2 != 0 or not insp.value:
            raise OSError(f"CreateDirect3D11DeviceFromDXGIDevice failed: {hr2:#x}")

        cap_fn = ctypes.pythonapi.PyCapsule_New
        cap_fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        cap_fn.restype = ctypes.py_object
        capsule = cap_fn(insp.value, b"winrt.interface", None)
        _wgc_device_cache = w_rt.wrap_interface(capsule, wgdd.IDirect3DDevice)
        return _wgc_device_cache


def _grab_window_wgc(hwnd: int, timeout_s: float = 0.45) -> tuple[Image.Image, int, int] | None:
    """Capture a window via Windows.Graphics.Capture (supports occluded and GPU/DirectX windows)."""
    from .winapi import RECT

    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h) or user32.IsIconic(h):
        return None
    win_rect = RECT()
    if not user32.GetWindowRect(h, ctypes.byref(win_rect)):
        return None

    try:
        import winrt.windows.graphics.capture as wgc
        import winrt.windows.graphics.directx as wgdx
        import winrt.windows.storage.streams as wss

        item = wgc.GraphicsCaptureItem.try_create_from_window_id((int(hwnd),))
        if item is None or item.size.width <= 0 or item.size.height <= 0:
            return None

        dev = _get_wgc_direct3d_device()
        pool = wgc.Direct3D11CaptureFramePool.create_free_threaded(
            dev,
            wgdx.DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED,
            1,
            item.size,
        )
        session = pool.create_capture_session(item)
        for attr, val in (("is_border_required", False), ("is_cursor_capture_enabled", False)):
            try:
                setattr(session, attr, val)
            except Exception:
                pass
        try:
            session.start_capture()
            deadline = time.perf_counter() + timeout_s
            frame = None
            while time.perf_counter() < deadline:
                frame = pool.try_get_next_frame()
                if frame is not None:
                    break
                time.sleep(0.01)
            if frame is None:
                return None
            with frame:
                sb = _run_async_coro(_copy_surface(frame.surface))
                w_px, h_px = int(sb.pixel_width), int(sb.pixel_height)
                buf = wss.Buffer(w_px * h_px * 4)
                sb.copy_to_buffer(buf)
                img = Image.frombytes("RGB", (w_px, h_px), bytes(buf), "raw", "BGRX")
                if img.getbbox() is None:
                    return None
                return _crop_dwm_frame(img, win_rect.left, win_rect.top, hwnd)
        finally:
            try:
                session.close()
            except Exception:
                pass
            try:
                pool.close()
            except Exception:
                pass
    except Exception as exc:
        logger.warning("WGC capture of hwnd=%s failed: %s: %s", hwnd, type(exc).__name__, exc)
        return None


def _grab_window_printwindow(hwnd: int) -> tuple[Image.Image, int, int] | None:
    """Capture a window via PrintWindow(PW_RENDERFULLCONTENT=2), working even when occluded."""
    from .winapi import BITMAPINFOHEADER, RECT, gdi32

    PW_RENDERFULLCONTENT = 2
    BI_RGB = 0
    DIB_RGB_COLORS = 0

    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h) or user32.IsIconic(h):
        return None

    win_rect = RECT()
    if not user32.GetWindowRect(h, ctypes.byref(win_rect)):
        return None
    w = win_rect.right - win_rect.left
    h_px = win_rect.bottom - win_rect.top
    if w <= 0 or h_px <= 0:
        return None

    hwnd_dc = user32.GetWindowDC(h)
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h_px)
    old_bmp = None
    try:
        if not mem_dc or not bmp:
            return None
        old_bmp = gdi32.SelectObject(mem_dc, bmp)
        ok = user32.PrintWindow(h, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            return None

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h_px  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h_px * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, h_px, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines != h_px:
            return None
        img = Image.frombytes("RGB", (w, h_px), buf.raw, "raw", "BGRX")
        if img.getbbox() is None:
            return None

        return _crop_dwm_frame(img, win_rect.left, win_rect.top, hwnd)
    finally:
        if old_bmp and mem_dc:
            gdi32.SelectObject(mem_dc, old_bmp)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(h, hwnd_dc)


def _crop_image_to_region(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    region: dict[str, int],
) -> tuple[Image.Image, int, int] | None:
    """Crop an occluded window capture to a screen-coordinate region if it overlaps."""
    rl = int(region["left"])
    rt = int(region["top"])
    rr = rl + int(region["width"])
    rb = rt + int(region["height"])
    cl = max(0, rl - origin_x)
    ct = max(0, rt - origin_y)
    cr = min(img.width, rr - origin_x)
    cb = min(img.height, rb - origin_y)
    if cr <= cl or cb <= ct:
        return None
    return img.crop((cl, ct, cr, cb)), origin_x + cl, origin_y + ct


def grab_window_or_screen(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    capture_occluded: bool = False,
) -> tuple[Image.Image, int, int, str]:
    """Grab an image of a window, region, or monitor, returning (img, origin_x, origin_y, method)."""
    ensure_dpi_aware()
    if hwnd is not None and capture_occluded:
        for method_name, grabber in (("wgc", _grab_window_wgc), ("printwindow", _grab_window_printwindow)):
            try:
                cap_res = grabber(hwnd)
            except Exception as exc:
                logger.warning("%s capture of hwnd=%s failed: %s: %s", method_name, hwnd, type(exc).__name__, exc)
                continue
            if cap_res is None:
                continue
            cap_img, cap_ox, cap_oy = cap_res
            if region is None:
                return cap_img, cap_ox, cap_oy, method_name
            cropped = _crop_image_to_region(cap_img, cap_ox, cap_oy, region)
            if cropped is not None:
                return cropped[0], cropped[1], cropped[2], method_name

    if hwnd is not None and region is None:
        region = get_window_capture_region(hwnd)
    img, ox, oy = _grab_pil_image(monitor_id=monitor_id, region=region)
    return img, ox, oy, "mss"


def capture_window(
    hwnd: int,
    max_width: int = 1280,
    image_format: str = "jpeg",
    show_cursor: bool = True,
    grid: bool = False,
    grid_step: int = 200,
    grayscale: bool = False,
    capture_occluded: bool = False,
    save_path: str | None = None,
) -> CaptureResult:
    """Capture a window handle. Set `capture_occluded=True` to use WGC/PrintWindow even if overlapped."""
    img, origin_x, origin_y, _method = grab_window_or_screen(
        hwnd=hwnd,
        capture_occluded=capture_occluded,
    )
    return _encode_capture_image(
        img=img,
        origin_x=origin_x,
        origin_y=origin_y,
        max_width=max_width,
        image_format=image_format,
        show_cursor=show_cursor,
        grid=grid,
        grid_step=grid_step,
        grayscale=grayscale,
        save_path=save_path,
    )


def _score_patch(hay_patch: np.ndarray, tpl_arr: np.ndarray) -> float:
    """Compute similarity score in [0..1] combining ZNCC and L1 accuracy."""
    mad_score = 1.0 - float(np.mean(np.abs(hay_patch - tpl_arr))) / 255.0
    t_std = float(np.std(tpl_arr))
    if t_std < 2.0:
        return max(0.0, mad_score)
    h_mean = float(np.mean(hay_patch))
    h_std = float(np.std(hay_patch))
    if h_std < 1e-5:
        return 0.0
    zncc = float(np.mean((hay_patch - h_mean) * (tpl_arr - float(np.mean(tpl_arr))))) / (h_std * t_std)
    return max(0.0, min(1.0, 0.5 * max(0.0, zncc) + 0.5 * mad_score))


def _fast_len(n: int) -> int:
    """Smallest 5-smooth number >= n (FFT sizes that numpy handles quickly)."""
    while True:
        rest = n
        for prime in (2, 3, 5):
            while rest % prime == 0:
                rest //= prime
        if rest == 1:
            return n
        n += 1


def _window_sums(arr: np.ndarray, th: int, tw: int) -> np.ndarray:
    """Sum of every th x tw window, via an integral image."""
    integral = np.zeros((arr.shape[0] + 1, arr.shape[1] + 1), dtype=np.float64)
    np.cumsum(arr, axis=0, out=integral[1:, 1:])
    np.cumsum(integral[1:, 1:], axis=1, out=integral[1:, 1:])
    out = integral[th:, tw:] - integral[:-th, tw:]
    out -= integral[th:, :-tw]
    out += integral[:-th, :-tw]
    return out


def _similarity_map(hay: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """Per-position ranking score (zero-mean normalized cross-correlation) for a grayscale pair."""
    th, tw = tpl.shape
    height, width = hay.shape
    n = th * tw
    tpl_mean = float(tpl.mean())
    tpl_zero = tpl - tpl_mean
    tpl_norm = float(np.sqrt(np.sum(tpl_zero * tpl_zero)))

    shifted = hay - float(hay.mean())
    sums = _window_sums(shifted.astype(np.float64), th, tw)
    var_sum = _window_sums(np.square(shifted, dtype=np.float64), th, tw) - sums * sums / n
    np.maximum(var_sum, 0.0, out=var_sum)

    if tpl_norm / np.sqrt(n) < 2.0:  # flat template: correlation is meaningless, compare levels
        mean = sums / n + float(hay.mean())
        return (1.0 - (np.abs(mean - tpl_mean) + np.sqrt(var_sum / n)) / 255.0).astype(np.float32)

    shape = (_fast_len(height + th - 1), _fast_len(width + tw - 1))
    spectrum = np.fft.rfft2(shifted, shape)
    spectrum *= np.fft.rfft2(tpl_zero[::-1, ::-1], shape)
    corr = np.fft.irfft2(spectrum, shape)[th - 1 : height, tw - 1 : width]
    denom = np.sqrt(var_sum, out=var_sum)
    denom *= tpl_norm
    score = np.zeros(corr.shape, dtype=np.float32)
    np.divide(corr, denom, out=score, where=denom > tpl_norm, casting="unsafe")
    return score


def find_image_in_pil(
    haystack_img: Image.Image,
    template_img: Image.Image,
    origin_x: int = 0,
    origin_y: int = 0,
    threshold: float = 0.88,
    max_results: int = 5,
    grayscale: bool = True,
) -> dict[str, Any]:
    """Locate occurrences of `template_img` inside `haystack_img`."""
    t0 = time.perf_counter()
    tw, th = template_img.size
    hw, hh = haystack_img.size
    if tw <= 0 or th <= 0:
        raise ValueError("Template image dimensions must be positive")
    if tw > hw or th > hh:
        raise ValueError(f"Template ({tw}x{th}) is larger than target capture ({hw}x{hh})")

    hay_gray = np.asarray(haystack_img.convert("L"), dtype=np.float32)
    tpl_gray = np.asarray(template_img.convert("L"), dtype=np.float32)
    score_map = _similarity_map(hay_gray, tpl_gray)

    # _score_patch averages correlation with absolute accuracy (<= 1), which bounds the correlation.
    flat = score_map.ravel()
    candidates = np.flatnonzero(flat >= max(0.0, 2.0 * threshold - 1.0) - 0.02)
    if candidates.size > 4000:
        candidates = candidates[np.argpartition(flat[candidates], -4000)[-4000:]]
    candidates = candidates[np.argsort(-flat[candidates], kind="stable")]

    mode = "L" if grayscale else "RGB"
    hay_arr = hay_gray if grayscale else np.asarray(haystack_img.convert(mode), dtype=np.float32)
    tpl_arr = tpl_gray if grayscale else np.asarray(template_img.convert(mode), dtype=np.float32)

    hits: list[tuple[float, int, int]] = []
    tried: list[tuple[int, int]] = []
    limit = max(40, max_results * 10)
    for index in candidates:
        py, px = divmod(int(index), score_map.shape[1])
        if any(abs(px - x) < max(2, tw // 2) and abs(py - y) < max(2, th // 2) for x, y in tried):
            continue
        tried.append((px, py))
        score = _score_patch(hay_arr[py : py + th, px : px + tw], tpl_arr)
        if score >= threshold:
            hits.append((score, px, py))
        if len(tried) >= limit:
            break

    hits.sort(key=lambda item: item[0], reverse=True)
    matches: list[dict[str, Any]] = []
    for score, px, py in hits[:max_results]:
        left = origin_x + px
        top = origin_y + py
        matches.append(
            {
                "score": round(score, 4),
                "x": left + tw // 2,
                "y": top + th // 2,
                "rect": {"left": left, "top": top, "right": left + tw, "bottom": top + th},
            }
        )

    return {
        "found": bool(matches),
        "match_count": len(matches),
        "matches": matches,
        "best": matches[0] if matches else None,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _load_template_copy(template_path: str) -> Image.Image:
    tpl_file = Path(template_path).expanduser()
    if not tpl_file.exists():
        raise FileNotFoundError(f"Template image not found: {tpl_file}")
    with Image.open(tpl_file) as opened:
        return opened.copy()


def find_image(
    template_path: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    threshold: float = 0.88,
    max_results: int = 5,
    grayscale: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Search the screen, monitor, or window for a template PNG/BMP/JPEG image."""
    tpl_img = _load_template_copy(template_path)
    hay_img, ox, oy, _method = grab_window_or_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        capture_occluded=capture_occluded,
    )
    return find_image_in_pil(
        haystack_img=hay_img,
        template_img=tpl_img,
        origin_x=ox,
        origin_y=oy,
        threshold=threshold,
        max_results=max_results,
        grayscale=grayscale,
    )


def wait_for_image(
    template_path: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    threshold: float = 0.88,
    timeout_ms: int = 8000,
    poll_ms: int = 200,
    grayscale: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Poll until `template_path` appears on screen or inside `hwnd`. Skips unchanged frames."""
    tpl_img = _load_template_copy(template_path)

    deadline = time.perf_counter() + max(0.1, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.05, min(poll_ms, 2000) / 1000.0)
    start = time.perf_counter()
    last_digest: bytes | None = None
    while True:
        check_abort()
        hay_img, ox, oy, _ = grab_window_or_screen(
            monitor_id=monitor_id,
            region=region,
            hwnd=hwnd,
            capture_occluded=capture_occluded,
        )
        digest = hashlib.blake2b(hay_img.tobytes(), digest_size=16).digest()
        if digest != last_digest:
            res = find_image_in_pil(
                haystack_img=hay_img,
                template_img=tpl_img,
                origin_x=ox,
                origin_y=oy,
                threshold=threshold,
                max_results=1,
                grayscale=grayscale,
            )
            if res["found"]:
                return {
                    "found": True,
                    **res["best"],
                    "elapsed_ms": round((time.perf_counter() - start) * 1000),
                }
            last_digest = digest
        if time.perf_counter() >= deadline:
            return {"found": False, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        interruptible_sleep(poll_s)


def get_pixel_color(x: int, y: int) -> dict[str, Any]:
    """Read exact RGB color of a single virtual-screen pixel `(x, y)`."""
    ensure_dpi_aware()
    img, _, _ = _grab_pil_image(region={"left": int(x), "top": int(y), "width": 1, "height": 1})
    r, g, b = img.getpixel((0, 0))[:3]
    return {"x": int(x), "y": int(y), "r": int(r), "g": int(g), "b": int(b), "hex": f"#{r:02X}{g:02X}{b:02X}"}


def wait_pixel_color(
    x: int,
    y: int,
    target_rgb: tuple[int, int, int] | None = None,
    tolerance: int = 12,
    wait_for_change: bool = False,
    timeout_ms: int = 5000,
    poll_ms: int = 80,
) -> dict[str, Any]:
    """Wait until pixel `(x, y)` matches `target_rgb` (within tolerance) or changes from initial color."""
    if target_rgb is None and not wait_for_change:
        raise ValueError("Provide target_rgb or set wait_for_change=True")

    start = time.perf_counter()
    deadline = start + max(0.05, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.03, min(poll_ms, 1000) / 1000.0)
    initial = get_pixel_color(x, y)
    tol = max(0, int(tolerance))

    def _matches(cur: dict[str, Any], ref: tuple[int, int, int]) -> bool:
        return (
            abs(cur["r"] - ref[0]) <= tol
            and abs(cur["g"] - ref[1]) <= tol
            and abs(cur["b"] - ref[2]) <= tol
        )

    while True:
        cur = get_pixel_color(x, y)
        if target_rgb is not None and _matches(cur, target_rgb):
            return {"matched": True, "pixel": cur, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        if wait_for_change and not _matches(cur, (initial["r"], initial["g"], initial["b"])):
            return {
                "matched": True,
                "changed": True,
                "initial": initial,
                "pixel": cur,
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
            }
        if time.perf_counter() >= deadline:
            return {"matched": False, "pixel": cur, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        interruptible_sleep(poll_s)


def wait_cursor_idle(
    timeout_ms: int = 10000,
    stable_ms: int = 200,
    poll_ms: int = 80,
) -> dict[str, Any]:
    """Wait until Windows cursor is no longer busy (IDC_WAIT / IDC_APPSTARTING) for `stable_ms`."""
    start = time.perf_counter()
    deadline = start + max(0.1, min(timeout_ms, 30000) / 1000.0)
    stable_s = max(0.05, min(stable_ms, 5000) / 1000.0)
    poll_s = max(0.03, min(poll_ms, 1000) / 1000.0)
    idle_since: float | None = None

    while True:
        check_abort()
        status = get_cursor_status()
        now = time.perf_counter()
        if not status["is_busy"]:
            if idle_since is None:
                idle_since = now
            if now - idle_since >= stable_s:
                return {"idle": True, "cursor": status, "elapsed_ms": round((now - start) * 1000)}
        else:
            idle_since = None
        if now >= deadline:
            return {"idle": False, "cursor": status, "elapsed_ms": round((now - start) * 1000)}
        interruptible_sleep(poll_s)


def wait_content_ready(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    timeout_ms: int = 8000,
    stable_ms: int = 350,
    poll_ms: int = 120,
    min_std: float = 6.0,
    noise_threshold: float = 0.004,
    any_text: list[str] | None = None,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Wait until target region/window has non-blank visual content, settles, and optionally matches `any_text`."""
    ensure_dpi_aware()
    start = time.perf_counter()
    deadline = start + max(0.1, min(timeout_ms, 25000) / 1000.0)
    stable_s = max(0.08, min(stable_ms, 5000) / 1000.0)
    poll_s = max(0.05, min(poll_ms, 1000) / 1000.0)

    def _grab_thumb_and_std() -> tuple[Image.Image, float]:
        img, _, _, _ = grab_window_or_screen(
            monitor_id=monitor_id,
            region=region,
            hwnd=hwnd,
            capture_occluded=capture_occluded,
        )
        thumb = img.resize((160, 90), Image.Resampling.BILINEAR)
        std_val = float(np.std(np.asarray(thumb.convert("L"), dtype=np.float32)))
        return thumb, std_val

    prev_thumb, cur_std = _grab_thumb_and_std()
    stable_since: float | None = time.perf_counter() if cur_std >= min_std else None

    while True:
        check_abort()
        now = time.perf_counter()
        if cur_std >= min_std and stable_since is not None and now - stable_since >= stable_s:
            matched_text: str | None = None
            if any_text:
                from .ocr import first_visible_text

                matched_text = first_visible_text(
                    any_text,
                    monitor_id=monitor_id,
                    region=region,
                    hwnd=hwnd,
                    capture_occluded=capture_occluded,
                )
                if matched_text is None:
                    stable_since = None
                else:
                    return {
                        "ready": True,
                        "std_dev": round(cur_std, 2),
                        "matched_text": matched_text,
                        "elapsed_ms": round((now - start) * 1000),
                    }
            else:
                return {
                    "ready": True,
                    "std_dev": round(cur_std, 2),
                    "elapsed_ms": round((now - start) * 1000),
                }

        if now >= deadline:
            return {
                "ready": False,
                "std_dev": round(cur_std, 2),
                "elapsed_ms": round((now - start) * 1000),
            }
        interruptible_sleep(poll_s)
        curr_thumb, cur_std = _grab_thumb_and_std()
        now = time.perf_counter()
        if cur_std < min_std:
            stable_since = None
        else:
            diff_ratio = _frame_changed_ratio(prev_thumb, curr_thumb)
            if diff_ratio > noise_threshold or stable_since is None:
                stable_since = now
        prev_thumb = curr_thumb


def scroll_until_image(
    template_path: str,
    x: int | None = None,
    y: int | None = None,
    clicks_per_step: int = -5,
    max_scrolls: int = 10,
    settle_ms: int = 180,
    horizontal: bool = False,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    threshold: float = 0.88,
    grayscale: bool = True,
    capture_occluded: bool = False,
    click: bool = False,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    """Scroll repeatedly until `template_path` appears on screen/window, optionally clicking it."""
    from .input_ctrl import mouse_click, mouse_scroll

    steps = max(1, min(int(max_scrolls), 30))
    settle_s = max(0.05, min(int(settle_ms), 2000) / 1000.0)
    for i in range(steps + 1):
        check_abort()
        res = find_image(
            template_path=template_path,
            hwnd=hwnd,
            monitor_id=monitor_id,
            region=region,
            threshold=threshold,
            max_results=1,
            grayscale=grayscale,
            capture_occluded=capture_occluded,
        )
        if res["found"]:
            best = dict(res["best"])
            tx, ty = int(best["x"]) + int(offset_x), int(best["y"]) + int(offset_y)
            out: dict[str, Any] = {"found": True, "scrolls_done": i, **best, "x": tx, "y": ty}
            if click:
                out.update(mouse_click(x=tx, y=ty))
            return out
        if i < steps:
            mouse_scroll(clicks=clicks_per_step, x=x, y=y, horizontal=horizontal)
            interruptible_sleep(settle_s)
    return {"found": False, "scrolls_done": steps}
