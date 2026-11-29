"""MCP server exposing Windows desktop screen reading, UI Automation, and input control."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ImageContent, TextContent

from . import apps, input_ctrl, ocr, overlay, screen, uia
from .safety import (
    audit_action,
    check_hotkey_allowed,
    check_point_allowed,
    check_process_allowed,
    configure_logging,
    configure_safety_policy,
    get_safety_policy,
    is_dry_run,
)
from .winapi import (
    ensure_dpi_aware,
    get_cursor_pos,
    get_cursor_status,
    get_keyboard_layout,
    get_process_name,
    get_window_pid,
    get_window_rect,
    is_window_hung,
    list_processes,
    set_keyboard_layout,
    terminate_process,
    user32,
)

INSTRUCTIONS = """\
Windows desktop screen reading and full control server.
Recommended fast & chat-safe workflow:
1. Launch or discover installed/running apps directly via `desktop_list_apps` / `desktop_launch_app` (or `"launch_app"` in `desktop_batch`) without Win+R menus.
2. Before interacting with a full-screen window, call `desktop_arrange_workspace` (or `"arrange_workspace"` inside `desktop_batch`) so the Antigravity chat stays visible side-by-side without overlapping the target window. Use `desktop_safety_policy(protect_chat=True)` to forbid accidental clicks on Antigravity.
3. Active control automatically shows a non-blocking click-through screen overlay (hidden from OCR/screenshots via `WDA_EXCLUDEFROMCAPTURE`). The user can press physical `ESC` at any moment to abort immediately; use `desktop_overlay(action='start'|'stop'|'reset'|'status')` to manage session mode or clear an `ESC` abort latch.
4. Prefer `desktop_window_state` (returns `focused_element`, compact indexed UIA tree `[idx]`, and optional OCR), `desktop_ocr` (`compact=True` or `diff_from_previous=True`), or `desktop_ocr_near` BEFORE taking screenshots. You can pass `element_index`, `ocr_index`, or window-relative `(x, y)` with `hwnd` directly to `desktop_mouse_click` or `desktop_batch`.
5. For icon toolbars or non-text controls, use `desktop_find_image` / `"click_image"`. Use `desktop_uia_read`, `desktop_uia_invoke`, `desktop_uia_scroll`, and `desktop_wait_dialog` for native controls/dialogs without moving the mouse.
6. Use `desktop_batch` with conditional steps (`if_text_exists`, `if_window_exists`, `optional`, `retries`) and waits (`wait_stable`, `wait_text`, `wait_text_gone`, `wait_window_closed`, `wait_cursor_idle`, `wait_pixel`, `wait_dialog`) to run multi-step workflows in ONE call with per-step `elapsed_ms`.
7. Use `capture_occluded=True` (Windows.Graphics.Capture + PrintWindow fallback) when reading or screenshotting an obscured or GPU-rendered window.
"""

mcp = MCPServer(
    name="desktop-mcp",
    title="Windows Desktop Control",
    description="Capture screens/windows, inspect Windows UI Automation trees, and control mouse, keyboard, and clipboard.",
    instructions=INSTRUCTIONS,
    version="0.1.0",
)


def _check_hwnd_process(hwnd: int | None) -> None:
    target = hwnd if hwnd is not None else int(user32.GetForegroundWindow() or 0)
    if target:
        proc = get_process_name(get_window_pid(target))
        if proc:
            check_process_allowed(proc)


def _capture_to_mcp_content(
    res: screen.CaptureResult,
    return_image: bool = True,
) -> list[TextContent | ImageContent]:
    items: list[TextContent | ImageContent] = [
        TextContent(type="text", text=json.dumps(res.to_metadata(), ensure_ascii=False))
    ]
    if return_image:
        if res.mime_type == "image/webp":
            fmt = "webp"
        elif res.mime_type == "image/jpeg":
            fmt = "jpeg"
        else:
            fmt = "png"
        items.append(Image(data=res.image_bytes, format=fmt).to_image_content())
    return items


@mcp.tool()
def desktop_get_monitors() -> list[dict[str, Any]]:
    """List connected monitors, their virtual-desktop coordinates, dimensions, and DPI scale."""
    return screen.get_monitors()


@mcp.tool()
def desktop_capture_screen(
    monitor_id: int = 0,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    max_width: int = 1024,
    image_format: str = "jpeg",
    show_cursor: bool = True,
    grid: bool = False,
    grid_step: int = 200,
    grayscale: bool = False,
    save_path: str | None = None,
    return_image: bool = True,
) -> list[TextContent | ImageContent]:
    """Capture the full virtual desktop (monitor_id=0), a specific monitor, or an explicit region."""
    region: dict[str, int] | None = None
    if any(v is not None for v in (left, top, width, height)):
        if None in (left, top, width, height):
            raise ValueError("Provide all four of left, top, width, height when capturing a region")
        region = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}

    res = screen.capture_screen(
        monitor_id=monitor_id,
        region=region,
        max_width=max_width,
        image_format=image_format,
        show_cursor=show_cursor,
        grid=grid,
        grid_step=grid_step,
        grayscale=grayscale,
        save_path=save_path,
    )
    audit_action("desktop_capture_screen", res.to_metadata())
    return _capture_to_mcp_content(res, return_image=return_image)


@mcp.tool()
def desktop_capture_window(
    hwnd: int,
    max_width: int = 1024,
    image_format: str = "jpeg",
    show_cursor: bool = True,
    grid: bool = False,
    grid_step: int = 200,
    grayscale: bool = False,
    save_path: str | None = None,
    return_image: bool = True,
    capture_occluded: bool = False,
) -> list[TextContent | ImageContent]:
    """Capture a screenshot of a specific window by its HWND (supports occluded capture via PrintWindow)."""
    _check_hwnd_process(hwnd)
    res = screen.capture_window(
        hwnd=hwnd,
        max_width=max_width,
        image_format=image_format,
        show_cursor=show_cursor,
        grid=grid,
        grid_step=grid_step,
        grayscale=grayscale,
        save_path=save_path,
        capture_occluded=capture_occluded,
    )
    audit_action("desktop_capture_window", {"hwnd": hwnd, "capture_occluded": capture_occluded, **res.to_metadata()})
    return _capture_to_mcp_content(res, return_image=return_image)


@mcp.tool()
def desktop_ocr(
    hwnd: int | None = None,
    monitor_id: int = 1,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = True,
    capture_occluded: bool = False,
    diff_from_previous: bool = False,
) -> dict[str, Any]:
    """Run fast local Windows OCR on a window, monitor, or region. Supports compact '[idx] text @ x,y' and diffs."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    region: dict[str, int] | None = None
    if any(v is not None for v in (left, top, width, height)):
        if None in (left, top, width, height):
            raise ValueError("Provide all four of left, top, width, height when running OCR on a region")
        region = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
    return ocr.ocr_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        language=language,
        include_words=include_words,
        compact=compact,
        capture_occluded=capture_occluded,
        diff_from_previous=diff_from_previous,
    )


@mcp.tool()
def desktop_ocr_near(
    anchor_text: str | None = None,
    x: int | None = None,
    y: int | None = None,
    radius_x: int = 350,
    radius_y: int = 200,
    hwnd: int | None = None,
    monitor_id: int = 1,
    language: str | None = None,
    compact: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Run tight OCR only around `anchor_text` or `(x, y)` within `radius_x` x `radius_y` pixels."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    return ocr.ocr_near(
        anchor_text=anchor_text,
        x=x,
        y=y,
        radius_x=radius_x,
        radius_y=radius_y,
        hwnd=hwnd,
        monitor_id=monitor_id,
        language=language,
        compact=compact,
        capture_occluded=capture_occluded,
    )


@mcp.tool()
def desktop_find_image(
    template_path: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    threshold: float = 0.88,
    max_results: int = 5,
    grayscale: bool = True,
    capture_occluded: bool = False,
    wait_timeout_ms: int = 0,
) -> dict[str, Any]:
    """Locate a template icon/image on screen or inside `hwnd` (pass wait_timeout_ms > 0 to poll)."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    region: dict[str, int] | None = None
    if any(v is not None for v in (left, top, width, height)):
        if None in (left, top, width, height):
            raise ValueError("Provide all four of left, top, width, height when specifying a region")
        region = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
    if wait_timeout_ms > 0:
        return screen.wait_for_image(
            template_path=template_path,
            hwnd=hwnd,
            monitor_id=monitor_id,
            region=region,
            threshold=threshold,
            timeout_ms=wait_timeout_ms,
            grayscale=grayscale,
            capture_occluded=capture_occluded,
        )
    return screen.find_image(
        template_path=template_path,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        threshold=threshold,
        max_results=max_results,
        grayscale=grayscale,
        capture_occluded=capture_occluded,
    )


@mcp.tool()
def desktop_get_pixel(
    x: int,
    y: int,
    target_r: int | None = None,
    target_g: int | None = None,
    target_b: int | None = None,
    tolerance: int = 12,
    wait_for_change: bool = False,
    timeout_ms: int = 0,
) -> dict[str, Any]:
    """Read pixel color at `(x, y)` or wait until it matches target RGB / changes."""
    target_rgb = (
        (int(target_r), int(target_g), int(target_b))
        if None not in (target_r, target_g, target_b)
        else None
    )
    if timeout_ms > 0 or target_rgb is not None or wait_for_change:
        return screen.wait_pixel_color(
            x=x,
            y=y,
            target_rgb=target_rgb,
            tolerance=tolerance,
            wait_for_change=wait_for_change,
            timeout_ms=max(100, timeout_ms) if timeout_ms > 0 else 5000,
        )
    return screen.get_pixel_color(x=x, y=y)


@mcp.tool()
def desktop_wait_cursor_idle(
    timeout_ms: int = 10000,
    stable_ms: int = 200,
    poll_ms: int = 80,
) -> dict[str, Any]:
    """Wait until the Windows cursor is no longer busy (hourglass/app-starting) for `stable_ms`."""
    if timeout_ms <= 0:
        return get_cursor_status()
    return screen.wait_cursor_idle(timeout_ms=timeout_ms, stable_ms=stable_ms, poll_ms=poll_ms)


@mcp.tool()
def desktop_arrange_workspace(
    target_hwnd: int | None = None,
    chat_side: str = "left",
    chat_ratio: float = 0.30,
    keep_chat_topmost: bool = False,
) -> dict[str, Any]:
    """Tile the Antigravity chat on one side of the screen and the target window on the other so chat stays visible."""
    if target_hwnd is not None:
        _check_hwnd_process(target_hwnd)
    audit_action(
        "desktop_arrange_workspace",
        {"target_hwnd": target_hwnd, "chat_side": chat_side, "chat_ratio": chat_ratio},
    )
    if is_dry_run():
        return {"dry_run": True, "target_hwnd": target_hwnd, "chat_side": chat_side}
    return uia.arrange_workspace(
        target_hwnd=target_hwnd,
        chat_side=chat_side,
        chat_ratio=chat_ratio,
        keep_chat_topmost=keep_chat_topmost,
    )


@mcp.tool()
def desktop_set_topmost(hwnd: int | None = None, enabled: bool = True) -> dict[str, Any]:
    """Pin or unpin a window (defaults to Antigravity chat window) always-on-top."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    audit_action("desktop_set_topmost", {"hwnd": hwnd, "enabled": enabled})
    if is_dry_run():
        return {"dry_run": True, "hwnd": hwnd, "topmost": enabled}
    return uia.set_topmost(hwnd=hwnd, enabled=enabled)


@mcp.tool()
def desktop_restore_layout() -> dict[str, Any]:
    """Restore window positions and unpin topmost state after finishing desktop automation."""
    audit_action("desktop_restore_layout", {})
    if is_dry_run():
        return {"dry_run": True, "restored_count": 0}
    return uia.restore_layout()


@mcp.tool()
def desktop_list_windows(
    only_visible: bool = True,
    title_contains: str | None = None,
    include_untitled: bool = False,
) -> list[dict[str, Any]]:
    """List top-level Windows windows with HWND, process name, title, and bounding rect."""
    return uia.list_windows(
        only_visible=only_visible,
        title_contains=title_contains,
        include_untitled=include_untitled,
    )


@mcp.tool()
def desktop_focus_window(hwnd: int, restore_if_minimized: bool = True) -> dict[str, Any]:
    """Bring a window to the foreground (restoring it if minimized)."""
    _check_hwnd_process(hwnd)
    audit_action("desktop_focus_window", {"hwnd": hwnd, "restore_if_minimized": restore_if_minimized})
    if is_dry_run():
        return {"dry_run": True, "hwnd": hwnd, "focused": False}
    return uia.focus_window(hwnd=hwnd, restore_if_minimized=restore_if_minimized)


@mcp.tool()
def desktop_window_action(hwnd: int, action: str) -> dict[str, Any]:
    """Perform a window action: 'minimize', 'maximize', 'restore', or 'close'."""
    _check_hwnd_process(hwnd)
    audit_action("desktop_window_action", {"hwnd": hwnd, "action": action})
    if is_dry_run():
        return {"dry_run": True, "hwnd": hwnd, "action": action}
    return uia.window_action(hwnd=hwnd, action=action)


@mcp.tool()
def desktop_list_apps(
    query: str | None = None,
    running_only: bool = False,
) -> list[dict[str, Any]]:
    """List running Windows apps (with open windows) and installed launchable apps (App Paths + Start Menu)."""
    return apps.list_apps(query=query, running_only=running_only)


@mcp.tool()
def desktop_launch_app(
    app: str,
    args: str | None = None,
) -> dict[str, Any]:
    """Launch an installed or registered Windows application by name, executable, or path without Win+R."""
    audit_action("desktop_launch_app", {"app": app, "args": args})
    if is_dry_run():
        return {"dry_run": True, "app": app, "args": args}
    return apps.launch_app(app=app, args=args)


@mcp.tool()
def desktop_window_state(
    hwnd: int | None = None,
    include_tree: bool = True,
    include_ocr: bool = False,
    interactive_only: bool = True,
    max_depth: int = 5,
    max_nodes: int = 80,
) -> dict[str, Any]:
    """Get a compact indexed window snapshot: focused_element + '[idx]' interactive UIA controls + optional OCR."""
    _check_hwnd_process(hwnd)
    return uia.get_window_state(
        hwnd=hwnd,
        include_tree=include_tree,
        include_ocr=include_ocr,
        interactive_only=interactive_only,
        max_depth=max_depth,
        max_nodes=max_nodes,
    )


@mcp.tool()
def desktop_get_ui_tree(
    hwnd: int | None = None,
    max_depth: int = 4,
    max_nodes: int = 180,
    interactive_only: bool = False,
) -> dict[str, Any]:
    """Inspect the Windows UI Automation element tree for a window (defaults to foreground window)."""
    _check_hwnd_process(hwnd)
    return uia.get_ui_tree(
        hwnd=hwnd,
        max_depth=max_depth,
        max_nodes=max_nodes,
        interactive_only=interactive_only,
    )


@mcp.tool()
def desktop_find_elements(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    max_depth: int = 6,
    max_results: int = 20,
) -> list[dict[str, Any]]:
    """Search UI Automation elements in a window by name substring, control_type, or automation_id."""
    _check_hwnd_process(hwnd)
    return uia.find_ui_elements(
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        max_depth=max_depth,
        max_results=max_results,
    )


@mcp.tool()
def desktop_uia_invoke(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    element_index: int | None = None,
    fallback_click: bool = True,
) -> dict[str, Any]:
    """Invoke/toggle/select a UI element via UIA (by filter or cached `element_index`), falling back to click."""
    _check_hwnd_process(hwnd)
    audit_action(
        "desktop_uia_invoke",
        {
            "hwnd": hwnd,
            "name": name,
            "control_type": control_type,
            "automation_id": automation_id,
            "index": index,
            "element_index": element_index,
        },
    )
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "name": name, "automation_id": automation_id, "element_index": element_index}
    with overlay.overlay_operation(f"UIA: {name or automation_id or element_index}", hwnd=hwnd):
        return uia.uia_invoke(
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            index=index,
            element_index=element_index,
            fallback_click=fallback_click,
        )


@mcp.tool()
def desktop_uia_read(
    hwnd: int | None = None,
    element_index: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    max_children: int = 40,
) -> dict[str, Any]:
    """Read detailed UIA control state (value, toggle, selection, grid size, immediate children) without clicking."""
    _check_hwnd_process(hwnd)
    return uia.uia_read_control(
        hwnd=hwnd,
        element_index=element_index,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
        max_children=max_children,
    )


@mcp.tool()
def desktop_uia_scroll(
    hwnd: int | None = None,
    element_index: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    direction: str = "down",
    amount: str = "page",
    count: int = 1,
    scroll_into_view: bool = False,
) -> dict[str, Any]:
    """Scroll a UIA ScrollPattern container or bring a cached/filtered item into view without moving the mouse."""
    _check_hwnd_process(hwnd)
    audit_action("desktop_uia_scroll", {"hwnd": hwnd, "element_index": element_index, "direction": direction})
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "hwnd": hwnd, "direction": direction, "scroll_into_view": scroll_into_view}
    with overlay.overlay_operation(f"Прокрутка UIA ({direction})", hwnd=hwnd):
        return uia.uia_scroll_control(
            hwnd=hwnd,
            element_index=element_index,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            index=index,
            direction=direction,
            amount=amount,
            count=count,
            scroll_into_view=scroll_into_view,
        )


@mcp.tool()
def desktop_wait_dialog(
    hwnd: int | None = None,
    pid: int | None = None,
    title_contains: str | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 100,
) -> dict[str, Any]:
    """List or wait for modal/owned child dialogs belonging to `hwnd` or `pid` (pass timeout_ms=0 to list)."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    return uia.wait_dialog(
        hwnd=hwnd,
        pid=pid,
        title_contains=title_contains,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
    )


@mcp.tool()
def desktop_uia_set_value(
    value: str,
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
) -> dict[str, Any]:
    """Set text value directly on a UI Automation element supporting ValuePattern."""
    _check_hwnd_process(hwnd)
    audit_action(
        "desktop_uia_set_value",
        {
            "hwnd": hwnd,
            "name": name,
            "control_type": control_type,
            "automation_id": automation_id,
            "index": index,
            "value_len": len(value),
        },
    )
    if is_dry_run():
        return {"dry_run": True, "value_len": len(value)}
    return uia.uia_set_value(
        value=value,
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
    )


@mcp.tool()
def desktop_get_cursor_pos() -> dict[str, int]:
    """Get current cursor position (x, y) in virtual-desktop physical pixels."""
    x, y = get_cursor_pos()
    return {"x": x, "y": y}


@mcp.tool()
def desktop_mouse_move(x: int, y: int) -> dict[str, int]:
    """Move mouse cursor to virtual-desktop coordinates (x, y)."""
    audit_action("desktop_mouse_move", {"x": x, "y": y})
    if is_dry_run():
        return {"x": x, "y": y}
    nx, ny = input_ctrl.mouse_move(x, y)
    return {"x": nx, "y": ny}


def _execute_click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    hwnd: int | None = None,
    relative: bool = False,
    element_index: int | None = None,
    ocr_index: int | None = None,
    ocr_cache_key: int | None = None,
    activate_window: bool = True,
    modifiers: list[str] | None = None,
    dry: bool = False,
) -> dict[str, Any]:
    """Shared click resolver supporting absolute, window-relative, element_index, ocr_index, and modifiers."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    else:
        _check_hwnd_process(None)

    if dry:
        check_point_allowed(x, y)
        return {
            "dry_run": True,
            "x": x,
            "y": y,
            "button": button,
            "clicks": clicks,
            "hwnd": hwnd,
            "relative": relative,
            "element_index": element_index,
            "ocr_index": ocr_index,
            "modifiers": modifiers,
        }

    if hwnd is not None and activate_window:
        uia.focus_window(hwnd)

    if element_index is not None:
        if hwnd is None:
            raise ValueError("hwnd is required when clicking by element_index")
        elem = uia.get_cached_element(hwnd, element_index)
        c = elem["center"]
        check_point_allowed(c["x"], c["y"])
        if modifiers:
            res = input_ctrl.mouse_click(
                x=c["x"],
                y=c["y"],
                button=button,
                clicks=clicks,
                interval_ms=interval_ms,
                modifiers=modifiers,
            )
            return {"element_index": element_index, "name": elem["name"], **res}
        return uia.click_by_index(
            hwnd=hwnd,
            element_index=element_index,
            button=button,
            clicks=clicks,
        )

    if ocr_index is not None:
        cache_key = ocr_cache_key if ocr_cache_key is not None else (hwnd if hwnd is not None else 0)
        tx, ty = ocr.get_cached_ocr_point(cache_key=cache_key, ocr_index=ocr_index)
        check_point_allowed(tx, ty)
        click_kw: dict[str, Any] = {"x": tx, "y": ty, "button": button, "clicks": clicks, "interval_ms": interval_ms}
        if modifiers:
            click_kw["modifiers"] = modifiers
        res = input_ctrl.mouse_click(**click_kw)
        return {"ocr_index": ocr_index, "cache_key": cache_key, **res}

    tx = x
    ty = y
    if relative and hwnd is not None and tx is not None and ty is not None:
        left, top, _r, _b = get_window_rect(hwnd)
        tx = left + tx
        ty = top + ty

    check_point_allowed(tx, ty)
    click_kw = {"x": tx, "y": ty, "button": button, "clicks": clicks, "interval_ms": interval_ms}
    if modifiers:
        click_kw["modifiers"] = modifiers
    return input_ctrl.mouse_click(**click_kw)


@mcp.tool()
def desktop_mouse_click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    hwnd: int | None = None,
    relative: bool = False,
    element_index: int | None = None,
    ocr_index: int | None = None,
    ocr_cache_key: int | None = None,
    activate_window: bool = True,
    modifiers: list[str] | None = None,
) -> dict[str, Any]:
    """Click mouse at (x, y), window-relative (hwnd + relative=True), element_index, or ocr_index (supports modifiers)."""
    audit_action(
        "desktop_mouse_click",
        {
            "x": x,
            "y": y,
            "button": button,
            "clicks": clicks,
            "hwnd": hwnd,
            "relative": relative,
            "element_index": element_index,
            "ocr_index": ocr_index,
            "modifiers": modifiers,
        },
    )
    with overlay.overlay_operation("Клик мышью", hwnd=hwnd):
        return _execute_click(
            x=x,
            y=y,
            button=button,
            clicks=clicks,
            interval_ms=interval_ms,
            hwnd=hwnd,
            relative=relative,
            element_index=element_index,
            ocr_index=ocr_index,
            ocr_cache_key=ocr_cache_key,
            activate_window=activate_window,
            modifiers=modifiers,
            dry=is_dry_run(),
        )


@mcp.tool()
def desktop_mouse_drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    button: str = "left",
    steps: int = 16,
    duration_ms: int = 250,
) -> dict[str, Any]:
    """Drag mouse from (x1, y1) to (x2, y2)."""
    _check_hwnd_process(None)
    check_point_allowed(x1, y1)
    check_point_allowed(x2, y2)
    audit_action("desktop_mouse_drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button})
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "from": [x1, y1], "to": [x2, y2], "button": button}
    with overlay.overlay_operation(f"Перетаскивание {x1},{y1} → {x2},{y2}"):
        return input_ctrl.mouse_drag(
            x1=x1, y1=y1, x2=x2, y2=y2, button=button, steps=steps, duration_ms=duration_ms
        )


@mcp.tool()
def desktop_mouse_scroll(
    clicks: int,
    x: int | None = None,
    y: int | None = None,
    horizontal: bool = False,
) -> dict[str, Any]:
    """Scroll mouse wheel. Positive clicks = up/right, negative = down/left."""
    _check_hwnd_process(None)
    audit_action("desktop_mouse_scroll", {"clicks": clicks, "x": x, "y": y, "horizontal": horizontal})
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "clicks": clicks, "horizontal": horizontal}
    with overlay.overlay_operation("Прокрутка колеса"):
        return input_ctrl.mouse_scroll(clicks=clicks, x=x, y=y, horizontal=horizontal)


@mcp.tool()
def desktop_type_text(
    text: str,
    interval_ms: int = 0,
    press_enter: bool = False,
    paste: bool = False,
) -> dict[str, Any]:
    """Type Unicode text into the focused window (pass paste=True for instant clipboard Ctrl+V on long text)."""
    _check_hwnd_process(None)
    audit_action("desktop_type_text", {"length": len(text), "press_enter": press_enter, "paste": paste})
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "typed_chars": len(text), "pressed_enter": press_enter, "paste": paste}
    with overlay.overlay_operation(f"Ввод текста ({len(text)} симв.)"):
        return input_ctrl.type_text(text=text, interval_ms=interval_ms, press_enter=press_enter, paste=paste)


@mcp.tool()
def desktop_press_hotkey(keys: list[str], confirm_dangerous: bool = False) -> dict[str, Any]:
    """Press a key or simultaneous shortcut (e.g. ['ctrl', 'c'], ['alt', 'tab'], ['enter'])."""
    _check_hwnd_process(None)
    check_hotkey_allowed(keys, confirm_dangerous=confirm_dangerous)
    audit_action("desktop_press_hotkey", {"keys": keys, "confirm_dangerous": confirm_dangerous})
    if is_dry_run():
        overlay.check_abort()
        return {"dry_run": True, "keys": keys}
    with overlay.overlay_operation(f"Хоткей: {'+'.join(keys)}"):
        pressed = input_ctrl.press_hotkey(keys)
    return {"keys": pressed}


@mcp.tool()
def desktop_keyboard_layout(
    action: str = "get",
    layout: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    """Get or set Windows input keyboard layout ('en', 'ru', or KLID) for `hwnd` or foreground window."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    act = action.lower().strip()
    if act == "get":
        return get_keyboard_layout(hwnd=hwnd)
    if act == "set":
        if not layout:
            raise ValueError("layout is required when action='set'")
        audit_action("desktop_keyboard_layout", {"layout": layout, "hwnd": hwnd})
        if is_dry_run():
            return {"dry_run": True, "requested": layout, "hwnd": hwnd}
        return set_keyboard_layout(layout=layout, hwnd=hwnd)
    raise ValueError("action must be 'get' or 'set'")


@mcp.tool()
def desktop_clipboard_get() -> dict[str, str]:
    """Read current Unicode text from the Windows clipboard."""
    return {"text": input_ctrl.clipboard_get()}


@mcp.tool()
def desktop_clipboard_set(text: str) -> dict[str, Any]:
    """Set Unicode text on the Windows clipboard."""
    audit_action("desktop_clipboard_set", {"length": len(text)})
    if is_dry_run():
        return {"dry_run": True, "length": len(text)}
    return input_ctrl.clipboard_set(text)


@mcp.tool()
def desktop_clipboard_extra(
    action: str = "get_files",
    image_path: str | None = None,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    """Manage image (CF_DIB) and file-list (CF_HDROP) clipboard content: 'set_image', 'set_files', or 'get_files'."""
    act = action.lower().strip()
    audit_action("desktop_clipboard_extra", {"action": act})
    if act == "get_files":
        return {"files": input_ctrl.clipboard_get_files()}
    if act == "set_image":
        if not image_path:
            raise ValueError("image_path is required for action='set_image'")
        if is_dry_run():
            return {"dry_run": True, "action": act, "image_path": image_path}
        return input_ctrl.clipboard_set_image(image_path)
    if act == "set_files":
        if not paths:
            raise ValueError("paths is required for action='set_files'")
        if is_dry_run():
            return {"dry_run": True, "action": act, "count": len(paths)}
        return input_ctrl.clipboard_set_files(paths)
    raise ValueError("action must be 'get_files', 'set_image', or 'set_files'")


@mcp.tool()
def desktop_process_control(
    action: str = "list",
    name: str | None = None,
    pid: int | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    """Inspect Windows processes ('list'), check unresponsive windows ('is_hung'), or terminate ('kill')."""
    act = action.lower().strip()
    if act == "list":
        procs = list_processes(name_contains=name)
        return {"count": len(procs), "processes": procs[:100]}
    if act == "is_hung":
        if hwnd is None:
            raise ValueError("hwnd is required for action='is_hung'")
        _check_hwnd_process(hwnd)
        return {"hwnd": int(hwnd), "is_hung": is_window_hung(hwnd)}
    if act == "kill":
        if name:
            check_process_allowed(name)
        audit_action("desktop_process_control", {"action": "kill", "pid": pid, "name": name})
        if is_dry_run():
            return {"dry_run": True, "action": "kill", "pid": pid, "name": name}
        return terminate_process(pid=pid, name=name)
    raise ValueError("action must be 'list', 'is_hung', or 'kill'")


@mcp.tool()
def desktop_safety_policy(
    protect_chat: bool | None = None,
    protected_hwnds: list[int] | None = None,
    protected_regions: list[dict[str, int]] | None = None,
    confirm_dangerous: bool | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Get or update protected regions/chat protection and dangerous hotkey confirmation guardrails."""
    if any(v is not None for v in (protect_chat, protected_hwnds, protected_regions, confirm_dangerous)) or clear:
        return configure_safety_policy(
            protect_chat=protect_chat,
            protected_hwnds=protected_hwnds,
            protected_regions=protected_regions,
            confirm_dangerous=confirm_dangerous,
            clear=clear,
        )
    return get_safety_policy()


@mcp.tool()
def desktop_overlay(
    action: str = "status",
    hwnd: int | None = None,
    message: str | None = None,
    auto_show: bool | None = None,
) -> dict[str, Any]:
    """Manage the click-through screen overlay & physical ESC abort state ('status', 'start', 'stop', 'reset', 'update', 'abort')."""
    ctrl = overlay.get_overlay_controller()
    act = action.lower().strip()
    if act == "status":
        return ctrl.status()
    if act == "start":
        if hwnd is not None:
            _check_hwnd_process(hwnd)
        return ctrl.start(hwnd=hwnd, message=message, auto_show=auto_show)
    if act == "stop":
        return ctrl.stop()
    if act == "reset":
        return ctrl.reset(auto_show=auto_show)
    if act == "update":
        return ctrl.update(message=message, hwnd=hwnd)
    if act == "abort":
        return ctrl.trigger_abort(reason=message or "Остановлено вручную")
    raise ValueError("action must be 'status', 'start', 'stop', 'reset', 'update', or 'abort'")


@mcp.tool()
def desktop_wait(ms: int = 500) -> dict[str, int]:
    """Pause execution for up to 10000 ms while waiting for UI updates (interruptible via physical ESC)."""
    clamped = max(0, min(int(ms), 10000))
    overlay.interruptible_sleep(clamped / 1000.0)
    return {"waited_ms": clamped}


@mcp.tool()
def desktop_wait_stable(
    monitor_id: int = 1,
    hwnd: int | None = None,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    timeout_ms: int = 5000,
    stable_ms: int = 350,
    poll_ms: int = 100,
    require_change: bool = True,
    noise_threshold: float = 0.004,
) -> dict[str, Any]:
    """Wait until the screen or target window changes and settles below `noise_threshold`."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    region: dict[str, int] | None = None
    if any(v is not None for v in (left, top, width, height)):
        if None in (left, top, width, height):
            raise ValueError("Provide all four of left, top, width, height when specifying a region")
        region = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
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


@mcp.tool()
def desktop_open_url(url: str, app: str = "chrome") -> dict[str, Any]:
    """Open an http(s) URL directly via Windows shell / Chrome without typing in the address bar."""
    clean = url.strip()
    if not clean.lower().startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https://")
    audit_action("desktop_open_url", {"url": clean, "app": app})
    if is_dry_run():
        return {"dry_run": True, "url": clean, "app": app}

    if app.lower().strip() == "chrome":
        subprocess.Popen(["cmd", "/c", "start", "", "chrome", clean], shell=False)
    else:
        os.startfile(clean)
    return {"opened": True, "url": clean, "app": app}


def _evaluate_step_condition(step: dict[str, Any], monitor_id: int) -> tuple[bool, str | None]:
    """Evaluate optional `if_*` step guards (`if_text_exists`, `if_text_missing`, `if_window_exists`, `if_window_missing`)."""
    if "if_window_exists" in step:
        sub = str(step["if_window_exists"])
        if not uia.list_windows(only_visible=True, title_contains=sub):
            return False, f"if_window_exists({sub!r})=False"
    if "if_window_missing" in step:
        sub = str(step["if_window_missing"])
        if uia.list_windows(only_visible=True, title_contains=sub):
            return False, f"if_window_missing({sub!r})=False"

    hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
    if "if_text_exists" in step:
        txt = str(step["if_text_exists"])
        try:
            ocr.find_text_center(
                text=txt,
                hwnd=hwnd_opt,
                monitor_id=int(step.get("monitor_id", monitor_id)),
                region=step.get("region"),
                capture_occluded=bool(step.get("capture_occluded", False)),
            )
        except LookupError:
            return False, f"if_text_exists({txt!r})=False"
    if "if_text_missing" in step:
        txt = str(step["if_text_missing"])
        try:
            ocr.find_text_center(
                text=txt,
                hwnd=hwnd_opt,
                monitor_id=int(step.get("monitor_id", monitor_id)),
                region=step.get("region"),
                capture_occluded=bool(step.get("capture_occluded", False)),
            )
            return False, f"if_text_missing({txt!r})=False"
        except LookupError:
            pass
    return True, None


def _execute_batch_step(act: str, step: dict[str, Any], monitor_id: int, dry: bool) -> Any:
    """Dispatch a single step inside `desktop_batch` cleanly."""
    if act == "launch_app":
        app_name = str(step["app"])
        app_args = step.get("args")
        if dry:
            return {"dry_run": True, "app": app_name, "args": app_args}
        return apps.launch_app(app=app_name, args=str(app_args) if app_args is not None else None)

    if act == "arrange_workspace":
        t_hwnd = int(step["target_hwnd"]) if step.get("target_hwnd") is not None else None
        if t_hwnd is not None:
            _check_hwnd_process(t_hwnd)
        if dry:
            return {"dry_run": True, "target_hwnd": t_hwnd}
        return uia.arrange_workspace(
            target_hwnd=t_hwnd,
            chat_side=str(step.get("chat_side", "left")),
            chat_ratio=float(step.get("chat_ratio", 0.30)),
            keep_chat_topmost=bool(step.get("keep_chat_topmost", False)),
        )

    if act == "focus_window":
        hwnd = int(step["hwnd"])
        _check_hwnd_process(hwnd)
        if dry:
            return {"dry_run": True, "hwnd": hwnd}
        return uia.focus_window(hwnd=hwnd, restore_if_minimized=bool(step.get("restore_if_minimized", True)))

    if act == "window_state":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "hwnd": hwnd_opt}
        return uia.get_window_state(
            hwnd=hwnd_opt,
            include_tree=bool(step.get("include_tree", True)),
            include_ocr=bool(step.get("include_ocr", False)),
            interactive_only=bool(step.get("interactive_only", True)),
            max_depth=int(step.get("max_depth", 5)),
            max_nodes=int(step.get("max_nodes", 80)),
        )

    if act == "open_url":
        return desktop_open_url(url=str(step["url"]), app=str(step.get("app", "chrome")))

    if act == "click":
        x, y = step.get("x"), step.get("y")
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        return _execute_click(
            x=int(x) if x is not None else None,
            y=int(y) if y is not None else None,
            button=str(step.get("button", "left")),
            clicks=int(step.get("clicks", 1)),
            interval_ms=int(step.get("interval_ms", 25)),
            hwnd=hwnd_opt,
            relative=bool(step.get("relative", False)),
            element_index=int(step["element_index"]) if step.get("element_index") is not None else None,
            ocr_index=int(step["ocr_index"]) if step.get("ocr_index") is not None else None,
            ocr_cache_key=int(step["ocr_cache_key"]) if step.get("ocr_cache_key") is not None else None,
            activate_window=bool(step.get("activate_window", True)),
            modifiers=[str(m) for m in step["modifiers"]] if step.get("modifiers") else None,
            dry=dry,
        )

    if act == "click_text":
        target_text = str(step["text"])
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "text": target_text, "hwnd": hwnd_opt}
        found_pt = ocr.find_text_center(
            text=target_text,
            hwnd=hwnd_opt,
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            language=step.get("language"),
            match_case=bool(step.get("match_case", False)),
            index=int(step.get("index", 0)),
            capture_occluded=bool(step.get("capture_occluded", False)),
        )
        check_point_allowed(found_pt["x"], found_pt["y"])
        if hwnd_opt is not None and bool(step.get("activate_window", True)):
            uia.focus_window(hwnd_opt)
        clicked = input_ctrl.mouse_click(
            x=found_pt["x"],
            y=found_pt["y"],
            button=str(step.get("button", "left")),
            clicks=int(step.get("clicks", 1)),
            interval_ms=int(step.get("interval_ms", 25)),
            modifiers=[str(m) for m in step["modifiers"]] if step.get("modifiers") else None,
        )
        return {**found_pt, **clicked}

    if act == "click_image":
        tpl = str(step["template_path"])
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "template_path": tpl, "hwnd": hwnd_opt}
        res_img = screen.find_image(
            template_path=tpl,
            hwnd=hwnd_opt,
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            threshold=float(step.get("threshold", 0.88)),
            max_results=1,
            grayscale=bool(step.get("grayscale", True)),
            capture_occluded=bool(step.get("capture_occluded", False)),
        )
        if not res_img["found"]:
            raise LookupError(f"Template image {tpl!r} not found above threshold={step.get('threshold', 0.88)}")
        hit = res_img["best"]
        check_point_allowed(hit["x"], hit["y"])
        if hwnd_opt is not None and bool(step.get("activate_window", True)):
            uia.focus_window(hwnd_opt)
        clicked = input_ctrl.mouse_click(
            x=hit["x"],
            y=hit["y"],
            button=str(step.get("button", "left")),
            clicks=int(step.get("clicks", 1)),
            interval_ms=int(step.get("interval_ms", 25)),
            modifiers=[str(m) for m in step["modifiers"]] if step.get("modifiers") else None,
        )
        return {**hit, **clicked}

    if act in {"hover", "mouse_down", "mouse_up"}:
        _check_hwnd_process(None)
        x = int(step["x"]) if step.get("x") is not None else None
        y = int(step["y"]) if step.get("y") is not None else None
        check_point_allowed(x, y)
        sub_act = "hover" if act == "hover" else ("down" if act == "mouse_down" else "up")
        if dry:
            return {"dry_run": True, "action": sub_act, "x": x, "y": y}
        return input_ctrl.mouse_button_action(
            action=sub_act, x=x, y=y, button=str(step.get("button", "left"))
        )

    if act == "move":
        x, y = int(step["x"]), int(step["y"])
        if dry:
            return {"dry_run": True, "x": x, "y": y}
        nx, ny = input_ctrl.mouse_move(x, y)
        return {"x": nx, "y": ny}

    if act == "drag":
        _check_hwnd_process(None)
        x1, y1, x2, y2 = int(step["x1"]), int(step["y1"]), int(step["x2"]), int(step["y2"])
        check_point_allowed(x1, y1)
        check_point_allowed(x2, y2)
        if dry:
            return {"dry_run": True, "from": [x1, y1], "to": [x2, y2]}
        return input_ctrl.mouse_drag(
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
            button=str(step.get("button", "left")),
            steps=int(step.get("steps", 8)),
            duration_ms=int(step.get("duration_ms", 100)),
        )

    if act == "scroll":
        _check_hwnd_process(None)
        if dry:
            return {"dry_run": True, "clicks": int(step["clicks"])}
        x, y = step.get("x"), step.get("y")
        return input_ctrl.mouse_scroll(
            clicks=int(step["clicks"]),
            x=int(x) if x is not None else None,
            y=int(y) if y is not None else None,
            horizontal=bool(step.get("horizontal", False)),
        )

    if act == "type":
        _check_hwnd_process(None)
        text = str(step["text"])
        press_enter = bool(step.get("press_enter", False))
        paste_mode = bool(step.get("paste", False))
        if dry:
            return {"dry_run": True, "typed_chars": len(text), "pressed_enter": press_enter, "paste": paste_mode}
        return input_ctrl.type_text(
            text=text,
            interval_ms=int(step.get("interval_ms", 0)),
            press_enter=press_enter,
            paste=paste_mode,
        )

    if act == "hotkey":
        _check_hwnd_process(None)
        keys = [str(k) for k in step["keys"]]
        check_hotkey_allowed(keys, confirm_dangerous=bool(step.get("confirm_dangerous", False)))
        if dry:
            return {"dry_run": True, "keys": keys}
        return {"keys": input_ctrl.press_hotkey(keys)}

    if act == "set_keyboard_layout":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        layout = str(step["layout"])
        if dry:
            return {"dry_run": True, "layout": layout, "hwnd": hwnd_opt}
        return set_keyboard_layout(layout=layout, hwnd=hwnd_opt)

    if act == "uia_invoke":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        elem_idx = int(step["element_index"]) if step.get("element_index") is not None else None
        if dry:
            return {"dry_run": True, "name": step.get("name"), "element_index": elem_idx}
        return uia.uia_invoke(
            hwnd=hwnd_opt,
            name=step.get("name"),
            control_type=step.get("control_type"),
            automation_id=step.get("automation_id"),
            index=int(step.get("index", 0)),
            element_index=elem_idx,
            fallback_click=bool(step.get("fallback_click", True)),
        )

    if act == "uia_set_value":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "value_len": len(str(step["value"]))}
        return uia.uia_set_value(
            value=str(step["value"]),
            hwnd=hwnd_opt,
            name=step.get("name"),
            control_type=step.get("control_type"),
            automation_id=step.get("automation_id"),
            index=int(step.get("index", 0)),
        )

    if act == "uia_set_by_index":
        hwnd = int(step["hwnd"])
        _check_hwnd_process(hwnd)
        elem_idx = int(step["element_index"])
        val = str(step["value"])
        if dry:
            return {"dry_run": True, "hwnd": hwnd, "element_index": elem_idx, "value_len": len(val)}
        return uia.set_value_by_index(hwnd=hwnd, element_index=elem_idx, value=val)

    if act == "uia_read":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "hwnd": hwnd_opt, "element_index": step.get("element_index")}
        return uia.uia_read_control(
            hwnd=hwnd_opt,
            element_index=int(step["element_index"]) if step.get("element_index") is not None else None,
            name=step.get("name"),
            control_type=step.get("control_type"),
            automation_id=step.get("automation_id"),
            index=int(step.get("index", 0)),
            max_children=int(step.get("max_children", 40)),
        )

    if act == "uia_scroll":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "hwnd": hwnd_opt, "direction": step.get("direction", "down")}
        return uia.uia_scroll_control(
            hwnd=hwnd_opt,
            element_index=int(step["element_index"]) if step.get("element_index") is not None else None,
            name=step.get("name"),
            control_type=step.get("control_type"),
            automation_id=step.get("automation_id"),
            index=int(step.get("index", 0)),
            direction=str(step.get("direction", "down")),
            amount=str(step.get("amount", "page")),
            count=int(step.get("count", 1)),
            scroll_into_view=bool(step.get("scroll_into_view", False)),
        )

    if act == "wait":
        ms = max(0, min(int(step.get("ms", 200)), 10000))
        if not dry:
            overlay.interruptible_sleep(ms / 1000.0)
        else:
            overlay.check_abort()
        return {"waited_ms": ms}

    if act == "wait_stable":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "stable": True, "hwnd": hwnd_opt}
        return screen.wait_until_stable(
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            hwnd=hwnd_opt,
            timeout_ms=int(step.get("timeout_ms", 5000)),
            stable_ms=int(step.get("stable_ms", 350)),
            poll_ms=int(step.get("poll_ms", 100)),
            require_change=bool(step.get("require_change", True)),
            noise_threshold=float(step.get("noise_threshold", 0.004)),
        )

    if act in {"wait_window", "wait_window_closed"}:
        title_sub = str(step["title_contains"])
        timeout_s = max(0.1, min(int(step.get("timeout_ms", 5000)), 15000) / 1000.0)
        if dry:
            return {"dry_run": True, "title_contains": title_sub}
        want_open = act == "wait_window"
        deadline = time.perf_counter() + timeout_s
        found: list[dict[str, Any]] = []
        while time.perf_counter() < deadline:
            overlay.check_abort()
            found = uia.list_windows(only_visible=True, title_contains=title_sub)
            if (want_open and found) or (not want_open and not found):
                break
            overlay.interruptible_sleep(0.05)
        return (
            {"found": bool(found), "windows": found[:3]}
            if want_open
            else {"closed": not bool(found), "remaining": len(found)}
        )

    if act in {"wait_text", "wait_text_gone"}:
        target_text = str(step["text"])
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "text": target_text, "hwnd": hwnd_opt}
        fn = ocr.wait_for_text if act == "wait_text" else ocr.wait_for_text_gone
        return fn(
            text=target_text,
            hwnd=hwnd_opt,
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            timeout_ms=int(step.get("timeout_ms", 8000)),
            poll_ms=int(step.get("poll_ms", 250)),
            match_case=bool(step.get("match_case", False)),
            capture_occluded=bool(step.get("capture_occluded", False)),
        )

    if act == "wait_image":
        tpl = str(step["template_path"])
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "template_path": tpl, "hwnd": hwnd_opt}
        return screen.wait_for_image(
            template_path=tpl,
            hwnd=hwnd_opt,
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            threshold=float(step.get("threshold", 0.88)),
            timeout_ms=int(step.get("timeout_ms", 8000)),
            poll_ms=int(step.get("poll_ms", 200)),
            grayscale=bool(step.get("grayscale", True)),
            capture_occluded=bool(step.get("capture_occluded", False)),
        )

    if act == "wait_cursor_idle":
        if dry:
            return {"dry_run": True, "idle": True}
        return screen.wait_cursor_idle(
            timeout_ms=int(step.get("timeout_ms", 10000)),
            stable_ms=int(step.get("stable_ms", 200)),
            poll_ms=int(step.get("poll_ms", 80)),
        )

    if act == "wait_pixel":
        x, y = int(step["x"]), int(step["y"])
        if dry:
            return {"dry_run": True, "x": x, "y": y}
        rgb = step.get("rgb")
        target_rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2])) if isinstance(rgb, list | tuple) and len(rgb) == 3 else None
        return screen.wait_pixel_color(
            x=x,
            y=y,
            target_rgb=target_rgb,
            tolerance=int(step.get("tolerance", 12)),
            wait_for_change=bool(step.get("wait_for_change", target_rgb is None)),
            timeout_ms=int(step.get("timeout_ms", 5000)),
            poll_ms=int(step.get("poll_ms", 80)),
        )

    if act == "wait_dialog":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "hwnd": hwnd_opt}
        return uia.wait_dialog(
            hwnd=hwnd_opt,
            pid=int(step["pid"]) if step.get("pid") is not None else None,
            title_contains=step.get("title_contains"),
            timeout_ms=int(step.get("timeout_ms", 5000)),
            poll_ms=int(step.get("poll_ms", 100)),
        )

    if act == "ocr":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "hwnd": hwnd_opt}
        return ocr.ocr_screen(
            monitor_id=int(step.get("monitor_id", monitor_id)),
            region=step.get("region"),
            hwnd=hwnd_opt,
            language=step.get("language"),
            include_words=bool(step.get("include_words", False)),
            compact=bool(step.get("compact", True)),
            capture_occluded=bool(step.get("capture_occluded", False)),
            diff_from_previous=bool(step.get("diff_from_previous", False)),
        )

    if act == "ocr_near":
        hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
        if hwnd_opt is not None:
            _check_hwnd_process(hwnd_opt)
        if dry:
            return {"dry_run": True, "anchor_text": step.get("anchor_text"), "hwnd": hwnd_opt}
        return ocr.ocr_near(
            anchor_text=step.get("anchor_text"),
            x=int(step["x"]) if step.get("x") is not None else None,
            y=int(step["y"]) if step.get("y") is not None else None,
            radius_x=int(step.get("radius_x", 350)),
            radius_y=int(step.get("radius_y", 200)),
            hwnd=hwnd_opt,
            monitor_id=int(step.get("monitor_id", monitor_id)),
            language=step.get("language"),
            compact=bool(step.get("compact", True)),
            capture_occluded=bool(step.get("capture_occluded", False)),
        )

    raise ValueError(f"Unsupported batch action: {act!r}")


_NO_DELAY_BATCH_ACTS = {
    "wait",
    "wait_stable",
    "wait_window",
    "wait_window_closed",
    "wait_text",
    "wait_text_gone",
    "wait_image",
    "wait_cursor_idle",
    "wait_pixel",
    "wait_dialog",
    "ocr",
    "ocr_near",
    "window_state",
    "uia_read",
}


@mcp.tool()
def desktop_batch(
    actions: list[dict[str, Any]],
    capture_after: bool = False,
    monitor_id: int = 1,
    capture_region: dict[str, int] | None = None,
    grid: bool = True,
    max_width: int = 1024,
    image_format: str = "jpeg",
    grayscale: bool = False,
    save_path: str | None = None,
    return_image: bool = True,
) -> list[TextContent | ImageContent]:
    """Execute multiple desktop actions in a single MCP call with conditions, retries, diffs, and per-step timing.

    Supported `"action"` values:
    - Apps & Windows: `launch_app`, `arrange_workspace`, `focus_window`, `window_state`, `open_url`, `wait_dialog`
    - Mouse & Keyboard: `click` (x/y, hwnd+relative, element_index, ocr_index, modifiers), `click_text`, `click_image`, `hover`, `mouse_down`, `mouse_up`, `move`, `drag`, `scroll`, `type` (`paste`), `hotkey`, `set_keyboard_layout`
    - UIA & Screen/OCR: `uia_invoke` (supports `element_index`), `uia_set_value`, `uia_set_by_index`, `uia_read`, `uia_scroll`, `ocr` (`compact`, `capture_occluded`, `diff_from_previous`), `ocr_near`
    - Waits: `wait`, `wait_stable`, `wait_window`, `wait_window_closed`, `wait_text`, `wait_text_gone`, `wait_image`, `wait_cursor_idle`, `wait_pixel`
    - Step controls: `optional: true`, `retries: N`, `retry_delay_ms: M`, `if_text_exists`, `if_text_missing`, `if_window_exists`, `if_window_missing`
    """
    if not actions:
        raise ValueError("actions must not be empty")
    if len(actions) > 50:
        raise ValueError("actions list cannot exceed 50 steps per batch")

    dry = is_dry_run()
    results: list[dict[str, Any]] = []
    first_hwnd = next(
        (int(s["hwnd"]) for s in actions if s.get("hwnd") is not None),
        next((int(s["target_hwnd"]) for s in actions if s.get("target_hwnd") is not None), None),
    )

    with overlay.overlay_operation(f"Пакет (0/{len(actions)})", hwnd=first_hwnd):
        for idx, step in enumerate(actions):
            overlay.check_abort()
            act = str(step.get("action", "")).lower().strip()
            if not act:
                raise ValueError(f"Step {idx} is missing 'action'")

            step_hwnd = (
                int(step["hwnd"])
                if step.get("hwnd") is not None
                else (int(step["target_hwnd"]) if step.get("target_hwnd") is not None else None)
            )
            overlay.update_overlay(message=f"Шаг {idx + 1}/{len(actions)}: {act}", hwnd=step_hwnd)

            t_step = time.perf_counter()
            if not dry:
                cond_ok, reason = _evaluate_step_condition(step, monitor_id)
                if not cond_ok:
                    results.append(
                        {
                            "step": idx,
                            "action": act,
                            "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                            "result": {"skipped": True, "reason": reason},
                        }
                    )
                    continue

            optional = bool(step.get("optional", False))
            retries = max(0, min(int(step.get("retries", 0)), 5))
            retry_delay_s = max(0.05, min(int(step.get("retry_delay_ms", 200)), 2000) / 1000.0)

            attempt = 0
            while True:
                overlay.check_abort()
                try:
                    res = _execute_batch_step(act, step, monitor_id=monitor_id, dry=dry)
                    break
                except overlay.AutomationAbortedError:
                    raise
                except Exception as exc:
                    if not dry and attempt < retries:
                        attempt += 1
                        overlay.interruptible_sleep(retry_delay_s)
                        continue
                    if optional:
                        res = {"skipped": True, "error": str(exc), "attempts": attempt + 1}
                        break
                    raise

            delay_ms = int(step.get("delay_ms", 5 if act not in _NO_DELAY_BATCH_ACTS else 0))
            if delay_ms > 0 and not dry:
                overlay.interruptible_sleep(min(delay_ms, 2000) / 1000.0)

            results.append(
                {
                    "step": idx,
                    "action": act,
                    "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                    "result": res,
                }
            )

    audit_action("desktop_batch", {"steps": len(results), "capture_after": capture_after})
    payload: dict[str, Any] = {"steps_executed": len(results), "results": results}

    if not capture_after:
        return [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))]

    cap = screen.capture_screen(
        monitor_id=monitor_id,
        region=capture_region,
        max_width=max_width,
        image_format=image_format,
        show_cursor=True,
        grid=grid,
        grayscale=grayscale,
        save_path=save_path,
    )
    payload["capture"] = cap.to_metadata()
    items: list[TextContent | ImageContent] = [
        TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))
    ]
    if return_image:
        fmt = "webp" if cap.mime_type == "image/webp" else ("png" if cap.mime_type == "image/png" else "jpeg")
        items.append(Image(data=cap.image_bytes, format=fmt).to_image_content())
    return items


def run_server() -> None:
    configure_logging()
    ensure_dpi_aware()
    mcp.run(transport="stdio")
