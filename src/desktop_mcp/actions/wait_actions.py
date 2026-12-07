"""Waiting for time, pictures, text, windows and dialogs."""

from __future__ import annotations

import time
from typing import Any

from .. import ocr, overlay, screen, uia
from ..safety import check_window_process, is_dry_run
from ..winapi import get_cursor_status
from . import action


def _check(hwnd: int | None) -> None:
    if hwnd is not None:
        check_window_process(hwnd)


@action("wait")
def wait(ms: int = 200) -> dict[str, int]:
    clamped = max(0, min(ms, 30000))
    if is_dry_run():
        overlay.check_abort()
    else:
        overlay.interruptible_sleep(clamped / 1000.0)
    return {"waited_ms": clamped}


@action("wait_stable")
def wait_stable(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    timeout_ms: int = 5000,
    stable_ms: int = 350,
    poll_ms: int = 100,
    require_change: bool = True,
    noise_threshold: float = 0.004,
) -> dict[str, Any]:
    _check(hwnd)
    return screen.wait_until_stable(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        timeout_ms=timeout_ms,
        stable_ms=stable_ms,
        poll_ms=poll_ms,
        require_change=require_change,
        noise_threshold=noise_threshold,
    )


@action("wait_content_ready")
def wait_content_ready(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    timeout_ms: int = 8000,
    stable_ms: int = 350,
    poll_ms: int = 120,
    min_std: float = 6.0,
    any_text: list[str] | None = None,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    _check(hwnd)
    return screen.wait_content_ready(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        timeout_ms=timeout_ms,
        stable_ms=stable_ms,
        poll_ms=poll_ms,
        min_std=min_std,
        any_text=any_text,
        capture_occluded=capture_occluded,
    )


def _wait_windows(title_contains: str, timeout_ms: int, want_open: bool) -> list[dict[str, Any]]:
    deadline = time.perf_counter() + max(0.1, min(timeout_ms, 15000) / 1000.0)
    while True:
        overlay.check_abort()
        found = uia.list_windows(only_visible=True, title_contains=title_contains)
        if bool(found) == want_open or time.perf_counter() >= deadline:
            return found
        overlay.interruptible_sleep(0.05)


@action("wait_window")
def wait_window(title_contains: str, timeout_ms: int = 5000) -> dict[str, Any]:
    found = _wait_windows(title_contains, timeout_ms, want_open=True)
    return {"found": bool(found), "windows": found[:3]}


@action("wait_window_closed")
def wait_window_closed(title_contains: str, timeout_ms: int = 5000) -> dict[str, Any]:
    found = _wait_windows(title_contains, timeout_ms, want_open=False)
    return {"closed": not found, "remaining": len(found)}


@action("wait_text")
def wait_text(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    timeout_ms: int = 8000,
    poll_ms: int = 250,
    match_case: bool = False,
    capture_occluded: bool = False,
    language: str | None = None,
) -> dict[str, Any]:
    _check(hwnd)
    return ocr.wait_for_text(
        text=text,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
        match_case=match_case,
        capture_occluded=capture_occluded,
        language=language,
    )


@action("wait_text_gone")
def wait_text_gone(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    timeout_ms: int = 8000,
    poll_ms: int = 250,
    match_case: bool = False,
    capture_occluded: bool = False,
    language: str | None = None,
) -> dict[str, Any]:
    _check(hwnd)
    return ocr.wait_for_text_gone(
        text=text,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
        match_case=match_case,
        capture_occluded=capture_occluded,
        language=language,
    )


@action("wait_image")
def wait_image(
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
    _check(hwnd)
    return screen.wait_for_image(
        template_path=template_path,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        threshold=threshold,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
        grayscale=grayscale,
        capture_occluded=capture_occluded,
    )


@action("wait_cursor_idle")
def wait_cursor_idle(timeout_ms: int = 10000, stable_ms: int = 200, poll_ms: int = 80) -> dict[str, Any]:
    if timeout_ms <= 0:
        return get_cursor_status()
    return screen.wait_cursor_idle(timeout_ms=timeout_ms, stable_ms=stable_ms, poll_ms=poll_ms)


@action("wait_pixel")
def wait_pixel(
    x: int,
    y: int,
    rgb: list[int] | None = None,
    tolerance: int = 12,
    wait_for_change: bool | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 80,
) -> dict[str, Any]:
    """With `timeout_ms=0` just read the pixel."""
    if timeout_ms <= 0:
        return screen.get_pixel_color(x=x, y=y)
    if rgb is not None and len(rgb) != 3:
        raise ValueError("rgb must be [r, g, b]")
    return screen.wait_pixel_color(
        x=x,
        y=y,
        target_rgb=(rgb[0], rgb[1], rgb[2]) if rgb else None,
        tolerance=tolerance,
        wait_for_change=rgb is None if wait_for_change is None else wait_for_change,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
    )


@action("wait_dialog")
def wait_dialog(
    hwnd: int | None = None,
    pid: int | None = None,
    title_contains: str | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 100,
) -> dict[str, Any]:
    _check(hwnd)
    return uia.wait_dialog(
        hwnd=hwnd, pid=pid, title_contains=title_contains, timeout_ms=timeout_ms, poll_ms=poll_ms
    )
