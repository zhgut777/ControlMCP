"""MCP server exposing Windows desktop screen reading, UI Automation, and input control."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ImageContent, TextContent

from . import apps, input_ctrl, ocr, screen, uia
from .safety import audit_action, check_process_allowed, configure_logging, is_dry_run
from .winapi import ensure_dpi_aware, get_cursor_pos, get_process_name, get_window_pid, get_window_rect, user32

INSTRUCTIONS = """\
Windows desktop screen reading and full control server.
Recommended fast & chat-safe workflow:
1. Launch or discover installed/running apps directly via `desktop_list_apps` / `desktop_launch_app` (or `"launch_app"` in `desktop_batch`) without Win+R menus.
2. Before interacting with a full-screen window, call `desktop_arrange_workspace` (or `"arrange_workspace"` inside `desktop_batch`) so the Antigravity chat stays visible side-by-side without overlapping the target window.
3. Prefer `desktop_window_state` (returns `focused_element`, compact indexed UIA tree `[idx]`, and optional OCR in one compact payload) or `desktop_ocr` (`compact=True` returns `[idx] text @ x,y`) BEFORE taking screenshots. You can pass `element_index`, `ocr_index`, or window-relative `(x, y)` with `hwnd` directly to `desktop_mouse_click` or `desktop_batch`.
4. Use `desktop_batch` to execute multi-step sequences (`launch_app`, `arrange_workspace`, `open_url`, `focus_window`, `window_state`, `click`, `click_text`, `type`, `hotkey`, `scroll`, `wait_stable`, `wait_text`, `ocr`) in ONE tool call. Use `capture_occluded=True` when reading or screenshotting an obscured window.
5. When a visual screenshot is needed, pass `grid=True` (and `region` / `desktop_capture_window` instead of full monitor when possible). If `save_path` is passed with `return_image=False`, only the file path is returned so a fast `flash`/`flash_lite` subagent can inspect it without bloating the main context.
6. All mouse coordinates are physical virtual-desktop pixels unless `hwnd` + `relative=True` is passed. If a screenshot was resized (`scale_x != 1` or `scale_y != 1`), convert image coordinates via:
   screen_x = origin_x + round(image_x * scale_x)
   screen_y = origin_y + round(image_y * scale_y)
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
) -> dict[str, Any]:
    """Run fast local Windows OCR on a window, monitor, or region. Compact mode returns '[idx] text @ x,y' inline."""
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
    )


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
) -> dict[str, Any]:
    """Invoke/toggle/select a UI element via Windows UI Automation without moving the mouse."""
    _check_hwnd_process(hwnd)
    audit_action(
        "desktop_uia_invoke",
        {
            "hwnd": hwnd,
            "name": name,
            "control_type": control_type,
            "automation_id": automation_id,
            "index": index,
        },
    )
    if is_dry_run():
        return {"dry_run": True, "name": name, "automation_id": automation_id}
    return uia.uia_invoke(
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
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
    dry: bool = False,
) -> dict[str, Any]:
    """Shared click resolver supporting absolute, window-relative, UIA element_index, and ocr_index targets."""
    if hwnd is not None:
        _check_hwnd_process(hwnd)
    else:
        _check_hwnd_process(None)

    if dry:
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
        }

    if hwnd is not None and activate_window:
        uia.focus_window(hwnd)

    if element_index is not None:
        if hwnd is None:
            raise ValueError("hwnd is required when clicking by element_index")
        return uia.click_by_index(
            hwnd=hwnd,
            element_index=element_index,
            button=button,
            clicks=clicks,
        )

    if ocr_index is not None:
        cache_key = ocr_cache_key if ocr_cache_key is not None else (hwnd if hwnd is not None else 0)
        tx, ty = ocr.get_cached_ocr_point(cache_key=cache_key, ocr_index=ocr_index)
        res = input_ctrl.mouse_click(x=tx, y=ty, button=button, clicks=clicks, interval_ms=interval_ms)
        return {"ocr_index": ocr_index, "cache_key": cache_key, **res}

    tx = x
    ty = y
    if relative and hwnd is not None and tx is not None and ty is not None:
        left, top, _r, _b = get_window_rect(hwnd)
        tx = left + tx
        ty = top + ty

    return input_ctrl.mouse_click(x=tx, y=ty, button=button, clicks=clicks, interval_ms=interval_ms)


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
) -> dict[str, Any]:
    """Click mouse button at screen (x, y), window-relative (x, y with hwnd + relative=True), UIA element_index, or ocr_index."""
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
        },
    )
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
    audit_action("desktop_mouse_drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button})
    if is_dry_run():
        return {"dry_run": True, "from": [x1, y1], "to": [x2, y2], "button": button}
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
        return {"dry_run": True, "clicks": clicks, "horizontal": horizontal}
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
        return {"dry_run": True, "typed_chars": len(text), "pressed_enter": press_enter, "paste": paste}
    return input_ctrl.type_text(text=text, interval_ms=interval_ms, press_enter=press_enter, paste=paste)


@mcp.tool()
def desktop_press_hotkey(keys: list[str]) -> dict[str, Any]:
    """Press a key or simultaneous shortcut (e.g. ['ctrl', 'c'], ['alt', 'tab'], ['enter'])."""
    _check_hwnd_process(None)
    audit_action("desktop_press_hotkey", {"keys": keys})
    if is_dry_run():
        return {"dry_run": True, "keys": keys}
    pressed = input_ctrl.press_hotkey(keys)
    return {"keys": pressed}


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
def desktop_wait(ms: int = 500) -> dict[str, int]:
    """Pause execution for up to 10000 ms while waiting for UI updates."""
    clamped = max(0, min(int(ms), 10000))
    time.sleep(clamped / 1000.0)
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
    """Execute multiple desktop actions in a single MCP call to eliminate round-trip latency.

    Each item in `actions` must include `"action"`:
    - `{"action": "launch_app", "app": "AutoCAD", "args": "..."}`
    - `{"action": "arrange_workspace", "target_hwnd": 12345, "chat_side": "left", "chat_ratio": 0.30}`
    - `{"action": "focus_window", "hwnd": 12345, "restore_if_minimized": true}`
    - `{"action": "window_state", "hwnd": 12345, "include_tree": true, "include_ocr": false}`
    - `{"action": "open_url", "url": "https://...", "app": "chrome"}`
    - `{"action": "click", "x": 100, "y": 200, "button": "left", "clicks": 1, "hwnd": 12345, "relative": false, "element_index": 0, "ocr_index": 0}`
    - `{"action": "click_text", "text": "Submit", "hwnd": 12345, "button": "left", "clicks": 1, "capture_occluded": false}`
    - `{"action": "move", "x": 100, "y": 200}`
    - `{"action": "drag", "x1": 10, "y1": 10, "x2": 200, "y2": 200}`
    - `{"action": "scroll", "clicks": -4, "x": 500, "y": 500, "horizontal": false}`
    - `{"action": "type", "text": "hello", "interval_ms": 0, "press_enter": false, "paste": false}`
    - `{"action": "hotkey", "keys": ["ctrl", "a"]}`
    - `{"action": "uia_invoke", "hwnd": 12345, "name": "OK"}`
    - `{"action": "uia_set_value", "hwnd": 12345, "automation_id": "1001", "value": "text"}`
    - `{"action": "uia_set_by_index", "hwnd": 12345, "element_index": 3, "value": "text"}`
    - `{"action": "ocr", "hwnd": 12345, "compact": true, "capture_occluded": false, "include_words": false}`
    - `{"action": "wait", "ms": 300}`
    - `{"action": "wait_stable", "timeout_ms": 5000, "stable_ms": 350, "require_change": true}`
    - `{"action": "wait_window", "title_contains": "Chrome", "timeout_ms": 5000}`
    - `{"action": "wait_text", "text": "Ready", "hwnd": 12345, "timeout_ms": 8000}`
    """
    if not actions:
        raise ValueError("actions must not be empty")
    if len(actions) > 50:
        raise ValueError("actions list cannot exceed 50 steps per batch")

    dry = is_dry_run()
    results: list[dict[str, Any]] = []

    for idx, step in enumerate(actions):
        act = str(step.get("action", "")).lower().strip()
        if not act:
            raise ValueError(f"Step {idx} is missing 'action'")

        if act == "launch_app":
            app_name = str(step["app"])
            app_args = step.get("args")
            if dry:
                res: Any = {"dry_run": True, "app": app_name, "args": app_args}
            else:
                res = apps.launch_app(app=app_name, args=str(app_args) if app_args is not None else None)
        elif act == "arrange_workspace":
            t_hwnd = int(step["target_hwnd"]) if step.get("target_hwnd") is not None else None
            if t_hwnd is not None:
                _check_hwnd_process(t_hwnd)
            if dry:
                res = {"dry_run": True, "target_hwnd": t_hwnd}
            else:
                res = uia.arrange_workspace(
                    target_hwnd=t_hwnd,
                    chat_side=str(step.get("chat_side", "left")),
                    chat_ratio=float(step.get("chat_ratio", 0.30)),
                    keep_chat_topmost=bool(step.get("keep_chat_topmost", False)),
                )
        elif act == "focus_window":
            hwnd = int(step["hwnd"])
            _check_hwnd_process(hwnd)
            if dry:
                res = {"dry_run": True, "hwnd": hwnd}
            else:
                res = uia.focus_window(
                    hwnd=hwnd,
                    restore_if_minimized=bool(step.get("restore_if_minimized", True)),
                )
        elif act == "window_state":
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "hwnd": hwnd_opt}
            else:
                res = uia.get_window_state(
                    hwnd=hwnd_opt,
                    include_tree=bool(step.get("include_tree", True)),
                    include_ocr=bool(step.get("include_ocr", False)),
                    interactive_only=bool(step.get("interactive_only", True)),
                    max_depth=int(step.get("max_depth", 5)),
                    max_nodes=int(step.get("max_nodes", 80)),
                )
        elif act == "open_url":
            res = desktop_open_url(
                url=str(step["url"]),
                app=str(step.get("app", "chrome")),
            )
        elif act == "click":
            x = step.get("x")
            y = step.get("y")
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            elem_idx = int(step["element_index"]) if step.get("element_index") is not None else None
            ocr_idx = int(step["ocr_index"]) if step.get("ocr_index") is not None else None
            ocr_key = int(step["ocr_cache_key"]) if step.get("ocr_cache_key") is not None else None
            res = _execute_click(
                x=int(x) if x is not None else None,
                y=int(y) if y is not None else None,
                button=str(step.get("button", "left")),
                clicks=int(step.get("clicks", 1)),
                interval_ms=int(step.get("interval_ms", 25)),
                hwnd=hwnd_opt,
                relative=bool(step.get("relative", False)),
                element_index=elem_idx,
                ocr_index=ocr_idx,
                ocr_cache_key=ocr_key,
                activate_window=bool(step.get("activate_window", True)),
                dry=dry,
            )
        elif act == "click_text":
            target_text = str(step["text"])
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            if hwnd_opt is not None:
                _check_hwnd_process(hwnd_opt)
            else:
                _check_hwnd_process(None)
            if dry:
                res = {"dry_run": True, "text": target_text, "hwnd": hwnd_opt}
            else:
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
                if hwnd_opt is not None and bool(step.get("activate_window", True)):
                    uia.focus_window(hwnd_opt)
                clicked = input_ctrl.mouse_click(
                    x=found_pt["x"],
                    y=found_pt["y"],
                    button=str(step.get("button", "left")),
                    clicks=int(step.get("clicks", 1)),
                    interval_ms=int(step.get("interval_ms", 25)),
                )
                res = {**found_pt, **clicked}
        elif act == "move":
            x, y = int(step["x"]), int(step["y"])
            if dry:
                res = {"dry_run": True, "x": x, "y": y}
            else:
                nx, ny = input_ctrl.mouse_move(x, y)
                res = {"x": nx, "y": ny}
        elif act == "drag":
            _check_hwnd_process(None)
            if dry:
                res = {"dry_run": True, "from": [step["x1"], step["y1"]], "to": [step["x2"], step["y2"]]}
            else:
                res = input_ctrl.mouse_drag(
                    x1=int(step["x1"]),
                    y1=int(step["y1"]),
                    x2=int(step["x2"]),
                    y2=int(step["y2"]),
                    button=str(step.get("button", "left")),
                    steps=int(step.get("steps", 8)),
                    duration_ms=int(step.get("duration_ms", 100)),
                )
        elif act == "scroll":
            _check_hwnd_process(None)
            if dry:
                res = {"dry_run": True, "clicks": int(step["clicks"])}
            else:
                x = step.get("x")
                y = step.get("y")
                res = input_ctrl.mouse_scroll(
                    clicks=int(step["clicks"]),
                    x=int(x) if x is not None else None,
                    y=int(y) if y is not None else None,
                    horizontal=bool(step.get("horizontal", False)),
                )
        elif act == "type":
            _check_hwnd_process(None)
            text = str(step["text"])
            press_enter = bool(step.get("press_enter", False))
            paste_mode = bool(step.get("paste", False))
            if dry:
                res = {"dry_run": True, "typed_chars": len(text), "pressed_enter": press_enter, "paste": paste_mode}
            else:
                res = input_ctrl.type_text(
                    text=text,
                    interval_ms=int(step.get("interval_ms", 0)),
                    press_enter=press_enter,
                    paste=paste_mode,
                )
        elif act == "hotkey":
            _check_hwnd_process(None)
            keys = [str(k) for k in step["keys"]]
            if dry:
                res = {"dry_run": True, "keys": keys}
            else:
                res = {"keys": input_ctrl.press_hotkey(keys)}
        elif act == "uia_invoke":
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "name": step.get("name"), "automation_id": step.get("automation_id")}
            else:
                res = uia.uia_invoke(
                    hwnd=hwnd_opt,
                    name=step.get("name"),
                    control_type=step.get("control_type"),
                    automation_id=step.get("automation_id"),
                    index=int(step.get("index", 0)),
                )
        elif act == "uia_set_value":
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "value_len": len(str(step["value"]))}
            else:
                res = uia.uia_set_value(
                    value=str(step["value"]),
                    hwnd=hwnd_opt,
                    name=step.get("name"),
                    control_type=step.get("control_type"),
                    automation_id=step.get("automation_id"),
                    index=int(step.get("index", 0)),
                )
        elif act == "uia_set_by_index":
            hwnd = int(step["hwnd"])
            _check_hwnd_process(hwnd)
            elem_idx = int(step["element_index"])
            val = str(step["value"])
            if dry:
                res = {"dry_run": True, "hwnd": hwnd, "element_index": elem_idx, "value_len": len(val)}
            else:
                res = uia.set_value_by_index(hwnd=hwnd, element_index=elem_idx, value=val)
        elif act == "wait":
            ms = max(0, min(int(step.get("ms", 200)), 10000))
            if not dry:
                time.sleep(ms / 1000.0)
            res = {"waited_ms": ms}
        elif act == "wait_stable":
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            if hwnd_opt is not None:
                _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "stable": True, "hwnd": hwnd_opt}
            else:
                res = screen.wait_until_stable(
                    monitor_id=int(step.get("monitor_id", monitor_id)),
                    region=step.get("region"),
                    hwnd=hwnd_opt,
                    timeout_ms=int(step.get("timeout_ms", 5000)),
                    stable_ms=int(step.get("stable_ms", 350)),
                    poll_ms=int(step.get("poll_ms", 100)),
                    require_change=bool(step.get("require_change", True)),
                    noise_threshold=float(step.get("noise_threshold", 0.004)),
                )
        elif act == "wait_window":
            title_sub = str(step["title_contains"])
            timeout_s = max(0.1, min(int(step.get("timeout_ms", 5000)), 15000) / 1000.0)
            if dry:
                res = {"dry_run": True, "title_contains": title_sub}
            else:
                deadline = time.perf_counter() + timeout_s
                found: list[dict[str, Any]] = []
                while time.perf_counter() < deadline:
                    found = uia.list_windows(only_visible=True, title_contains=title_sub)
                    if found:
                        break
                    time.sleep(0.05)
                res = {"found": bool(found), "windows": found[:3]}
        elif act == "wait_text":
            target_text = str(step["text"])
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            if hwnd_opt is not None:
                _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "text": target_text, "hwnd": hwnd_opt}
            else:
                res = ocr.wait_for_text(
                    text=target_text,
                    hwnd=hwnd_opt,
                    monitor_id=int(step.get("monitor_id", monitor_id)),
                    region=step.get("region"),
                    timeout_ms=int(step.get("timeout_ms", 8000)),
                    poll_ms=int(step.get("poll_ms", 250)),
                    match_case=bool(step.get("match_case", False)),
                    capture_occluded=bool(step.get("capture_occluded", False)),
                )
        elif act == "ocr":
            hwnd_opt = int(step["hwnd"]) if step.get("hwnd") is not None else None
            if hwnd_opt is not None:
                _check_hwnd_process(hwnd_opt)
            if dry:
                res = {"dry_run": True, "hwnd": hwnd_opt}
            else:
                res = ocr.ocr_screen(
                    monitor_id=int(step.get("monitor_id", monitor_id)),
                    region=step.get("region"),
                    hwnd=hwnd_opt,
                    language=step.get("language"),
                    include_words=bool(step.get("include_words", False)),
                    compact=bool(step.get("compact", True)),
                    capture_occluded=bool(step.get("capture_occluded", False)),
                )
        else:
            raise ValueError(f"Unsupported batch action at step {idx}: {act!r}")

        delay_ms = int(
            step.get(
                "delay_ms",
                5 if act not in {"wait", "wait_stable", "wait_window", "wait_text", "ocr", "window_state"} else 0,
            )
        )
        if delay_ms > 0 and not dry:
            time.sleep(min(delay_ms, 2000) / 1000.0)

        results.append({"step": idx, "action": act, "result": res})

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
