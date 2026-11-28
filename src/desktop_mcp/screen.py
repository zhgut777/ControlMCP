"""Monitor inspection and screenshot capture with DPI & coordinate scaling metadata."""

from __future__ import annotations

from dataclasses import dataclass
import io
from pathlib import Path
import threading
import time
from typing import Any

import mss
from PIL import Image, ImageChops, ImageDraw

from .winapi import ensure_dpi_aware, get_cursor_pos, get_virtual_screen_bounds, get_window_rect, user32
from ctypes import wintypes
import ctypes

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
            "coord_formula": (
                "screen_x = origin_x + round(image_x * scale_x); "
                "screen_y = origin_y + round(image_y * scale_y)"
            ),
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
    return img, int(grab_box["left"]), int(grab_box["top"])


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

    timeout_s = max(0.1, min(timeout_ms, 15000) / 1000.0)
    stable_s = max(0.1, min(stable_ms, 5000) / 1000.0)
    poll_s = max(0.04, min(poll_ms, 1000) / 1000.0)
    thresh = max(0.0, min(float(noise_threshold), 1.0))

    def _thumb() -> Image.Image:
        img, _, _ = _grab_pil_image(monitor_id=monitor_id, region=region)
        return img.resize((160, 90), Image.Resampling.NEAREST)

    start = time.perf_counter()
    initial = _thumb()
    prev = initial
    changed = not require_change
    stable_since = start
    last_ratio = 0.0

    while True:
        now = time.perf_counter()
        if now - start >= timeout_s:
            return {
                "stable": False,
                "changed": changed,
                "elapsed_ms": round((now - start) * 1000),
                "last_diff_ratio": round(last_ratio, 5),
            }
        time.sleep(poll_s)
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

        # Crop invisible Win11 shadow border to match DWM bounds
        dwm_l, dwm_t, dwm_r, dwm_b = get_window_rect(hwnd)
        crop_l = max(0, dwm_l - win_rect.left)
        crop_t = max(0, dwm_t - win_rect.top)
        crop_r = min(w, dwm_r - win_rect.left)
        crop_b = min(h_px, dwm_b - win_rect.top)
        if crop_r > crop_l and crop_b > crop_t:
            if (crop_l, crop_t, crop_r, crop_b) != (0, 0, w, h_px):
                img = img.crop((crop_l, crop_t, crop_r, crop_b))
            return img, win_rect.left + crop_l, win_rect.top + crop_t
        return img, win_rect.left, win_rect.top
    finally:
        if old_bmp and mem_dc:
            gdi32.SelectObject(mem_dc, old_bmp)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(h, hwnd_dc)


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
    """Capture a window handle. Set `capture_occluded=True` to use PrintWindow even if overlapped."""
    if capture_occluded:
        grabbed = _grab_window_printwindow(hwnd)
        if grabbed is not None:
            img, origin_x, origin_y = grabbed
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

    region = get_window_capture_region(hwnd)
    return capture_screen(
        region=region,
        max_width=max_width,
        image_format=image_format,
        show_cursor=show_cursor,
        grid=grid,
        grid_step=grid_step,
        grayscale=grayscale,
        save_path=save_path,
    )
