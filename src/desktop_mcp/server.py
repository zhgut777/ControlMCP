"""MCP server: a small set of tools over the action registry in `desktop_mcp.actions`."""

from __future__ import annotations

import functools
import json
from typing import Any, Callable

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ImageContent, TextContent, ToolAnnotations

from . import actions as registry
from . import macros, overlay, screen
from .actions import REGISTRY, make_region, run
from .actions.batch import run_batch
from .safety import (
    audit_action,
    check_window_process,
    configure_logging,
    configure_safety_policy,
    get_safety_policy,
    log_tool_error,
    read_recent_logs,
)
from .winapi import ensure_dpi_aware

INSTRUCTIONS = """\
Windows desktop screen reading and control.
1. Open or focus an app or URL in one call: desktop_app(action='ensure', ...) or "ensure_window" in desktop_batch.
2. Keep the chat visible: desktop_window(action='arrange'); protect it: desktop_control(action='policy', protect_chat=true).
3. Read with desktop_ui (indexed UIA controls) or desktop_ocr before taking screenshots. For final prices, totals, or
   currency symbols (OCR can misread ₽ as 2/?/P/e), verify directly with desktop_screenshot or capture_after=true.
4. On streaming/meta-search pages (flights, hotels, marketplaces), loader disappearance is NOT search completion: wait
   with stable_ms=2500..4000 (content_only=false so tab-title prices and progress bars settle) before reading results.
5. Chain steps in desktop_batch ($last_hwnd, $last_x/$last_y, save_as, if_*, optional, retries). A wait or search
   step that does not succeed stops the batch unless it is optional.
6. Physical ESC stops automation. Only the user can resume it (Ctrl+Alt+R): stop and tell the user.
"""

mcp = MCPServer(
    name="desktop-mcp",
    title="Windows Desktop Control",
    description="Capture screens/windows, inspect Windows UI Automation trees, and control mouse, keyboard, and clipboard.",
    instructions=INSTRUCTIONS,
    version="0.2.0",
)


def _content(result: Any) -> list[TextContent | ImageContent]:
    """Compact JSON: indentation and a duplicate structured copy only cost context."""
    if isinstance(result, list) and result and isinstance(result[0], TextContent | ImageContent):
        return result
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
    return [TextContent(type="text", text=text)]


def _slim_schema(node: Any) -> Any:
    """Drop titles and `... | null` wrappers from the advertised input schema."""
    if isinstance(node, list):
        return [_slim_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {k: _slim_schema(v) for k, v in node.items() if k != "title" or isinstance(v, dict)}
    options = out.get("anyOf")
    if isinstance(options, list):
        real = [o for o in options if o != {"type": "null"}]
        if len(real) == 1 and len(options) == 2:
            del out["anyOf"]
            out.update(real[0])
            if out.get("default", 0) is None:
                del out["default"]
    return out


def tool(*, read_only: bool = False) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return _content(fn(*args, **kwargs))
            except Exception as exc:
                log_tool_error(fn.__name__, exc)
                raise

        mcp.tool(
            annotations=ToolAnnotations(read_only_hint=read_only, destructive_hint=not read_only),
            structured_output=False,
        )(wrapper)
        registered = mcp._tool_manager.get_tool(fn.__name__)
        registered.parameters = _slim_schema(registered.parameters)
        return wrapper

    return decorate


def _call(action_name: str, /, **params: Any) -> Any:
    """Run an action with the parameters it knows; omitted (None) ones keep their defaults."""
    accepted = REGISTRY[action_name].params
    return run(action_name, **{k: v for k, v in params.items() if v is not None and k in accepted})


def _pick(kind: str, value: str, table: dict[str, str]) -> str:
    key = value.lower().strip()
    if key not in table:
        raise ValueError(f"{kind} must be one of: {', '.join(table)}")
    return table[key]


def _region(
    hwnd: int | None,
    monitor_id: int,
    left: int | None,
    top: int | None,
    width: int | None,
    height: int | None,
    content_only: bool = False,
    exclude_top_px: int = 0,
) -> dict[str, int] | None:
    return screen.resolve_content_region(
        region=make_region(left, top, width, height),
        hwnd=hwnd,
        monitor_id=monitor_id,
        exclude_top_px=exclude_top_px,
        content_only=content_only,
    )


def _image_content(res: screen.CaptureResult) -> ImageContent:
    fmt = {"image/webp": "webp", "image/png": "png"}.get(res.mime_type, "jpeg")
    return Image(data=res.image_bytes, format=fmt).to_image_content()


# --- reading -----------------------------------------------------------------------------


@tool(read_only=True)
def desktop_screenshot(
    hwnd: int | None = None,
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
    capture_occluded: bool = False,
) -> Any:
    """Screenshot of a window (hwnd), a monitor (0 = all) or a region. Image to screen: screen_x = origin_x + image_x * scale_x (same for y)."""
    options: dict[str, Any] = {
        "max_width": max_width,
        "image_format": image_format,
        "show_cursor": show_cursor,
        "grid": grid,
        "grid_step": grid_step,
        "grayscale": grayscale,
        "save_path": save_path,
    }
    if hwnd is not None:
        check_window_process(hwnd)
        res = screen.capture_window(hwnd=hwnd, capture_occluded=capture_occluded, **options)
    else:
        res = screen.capture_screen(
            monitor_id=monitor_id, region=make_region(left, top, width, height), **options
        )
    if save_path:
        audit_action("desktop_screenshot", {"hwnd": hwnd, "saved_path": res.saved_path})
    items: list[TextContent | ImageContent] = list(_content(res.to_metadata()))
    if return_image:
        items.append(_image_content(res))
    return items


@tool(read_only=True)
def desktop_ocr(
    hwnd: int | None = None,
    monitor_id: int = 1,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    anchor_text: str | None = None,
    x: int | None = None,
    y: int | None = None,
    radius_x: int = 350,
    radius_y: int = 200,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = True,
    capture_occluded: bool = False,
    diff_from_previous: bool = False,
    content_only: bool = False,
    exclude_top_px: int = 0,
) -> Any:
    """Offline OCR as '[idx] text @ x,y' lines (Russian + English by default). Give anchor_text or x,y to read only around that spot. Click a line with desktop_mouse(ocr_index=..., ocr_snapshot_id=...). Verify final prices/currency (₽ can OCR as 2/?/P/e) with desktop_screenshot."""
    params: dict[str, Any] = {
        "hwnd": hwnd,
        "monitor_id": monitor_id,
        "language": language,
        "compact": compact,
        "capture_occluded": capture_occluded,
    }
    if anchor_text is not None or x is not None or y is not None:
        return _call(
            "ocr_near", anchor_text=anchor_text, x=x, y=y, radius_x=radius_x, radius_y=radius_y, **params
        )
    return _call(
        "ocr",
        region=_region(hwnd, monitor_id, left, top, width, height, content_only, exclude_top_px),
        include_words=include_words,
        diff_from_previous=diff_from_previous,
        **params,
    )


@tool(read_only=True)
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
) -> Any:
    """Locate a template image (icon) on screen or in a window; wait_timeout_ms > 0 polls until it appears."""
    params: dict[str, Any] = {
        "template_path": template_path,
        "hwnd": hwnd,
        "monitor_id": monitor_id,
        "region": make_region(left, top, width, height),
        "threshold": threshold,
        "grayscale": grayscale,
        "capture_occluded": capture_occluded,
    }
    if wait_timeout_ms > 0:
        return _call("wait_image", timeout_ms=wait_timeout_ms, **params)
    return _call("find_image", max_results=max_results, **params)


@tool(read_only=True)
def desktop_ui(
    mode: str = "state",
    hwnd: int | None = None,
    include_tree: bool = True,
    include_ocr: bool = False,
    interactive_only: bool | None = None,
    max_depth: int | None = None,
    max_nodes: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    element_index: int | None = None,
    max_results: int = 20,
    max_children: int = 40,
) -> Any:
    """Read UI Automation (default: foreground window). mode: 'state' (focused element + indexed controls), 'tree', 'find' (by name/control_type/automation_id), 'read' (one control: value, toggle, grid, children)."""
    target = _pick("mode", mode, {"state": "window_state", "tree": "ui_tree", "find": "find_elements", "read": "uia_read"})
    return _call(
        target,
        hwnd=hwnd,
        include_tree=include_tree,
        include_ocr=include_ocr,
        interactive_only=interactive_only,
        max_depth=max_depth,
        max_nodes=max_nodes,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
        element_index=element_index,
        max_results=max_results,
        max_children=max_children,
    )


# --- acting ------------------------------------------------------------------------------


@tool()
def desktop_ui_action(
    action: str = "invoke",
    hwnd: int | None = None,
    element_index: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    value: str | None = None,
    fallback_click: bool = True,
    direction: str = "down",
    amount: str = "page",
    count: int = 1,
    scroll_into_view: bool = False,
) -> Any:
    """Act on a control without aiming the mouse. action: 'invoke' (press/toggle/select), 'set_value', 'scroll'. Pick the control by element_index (from desktop_ui) or by filters."""
    target = _pick("action", action, {"invoke": "uia_invoke", "set_value": "uia_set_value", "scroll": "uia_scroll"})
    if target == "uia_set_value" and element_index is not None:
        target = "uia_set_by_index"
    return _call(
        target,
        hwnd=hwnd,
        element_index=element_index,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
        value=value,
        fallback_click=fallback_click,
        direction=direction,
        amount=amount,
        count=count,
        scroll_into_view=scroll_into_view,
    )


@tool()
def desktop_mouse(
    action: str = "click",
    x: int | None = None,
    y: int | None = None,
    x2: int | None = None,
    y2: int | None = None,
    button: str = "left",
    clicks: int | None = None,
    hwnd: int | None = None,
    relative: bool = False,
    element_index: int | None = None,
    ocr_index: int | None = None,
    ocr_snapshot_id: int | None = None,
    activate_window: bool = True,
    modifiers: list[str] | None = None,
    offset_x: int = 0,
    offset_y: int = 0,
    direction: str | None = None,
    horizontal: bool = False,
    interval_ms: int | None = None,
    duration_ms: int | None = None,
    steps: int | None = None,
) -> Any:
    """action: 'click', 'move', 'drag' (x,y to x2,y2), 'scroll' (clicks = wheel notches, + up / - down), 'down', 'up', 'position'. Click by x,y, element_index or ocr_index."""
    target = _pick(
        "action",
        action,
        {"click": "click", "move": "move", "drag": "drag", "scroll": "scroll", "down": "mouse_down", "up": "mouse_up", "position": "cursor_pos"},
    )
    return _call(
        target,
        x=x,
        y=y,
        x1=x,
        y1=y,
        x2=x2,
        y2=y2,
        button=button,
        clicks=clicks,
        hwnd=hwnd,
        relative=relative,
        element_index=element_index,
        ocr_index=ocr_index,
        ocr_snapshot_id=ocr_snapshot_id,
        activate_window=activate_window,
        modifiers=modifiers,
        offset_x=offset_x,
        offset_y=offset_y,
        direction=direction,
        horizontal=horizontal,
        interval_ms=interval_ms,
        duration_ms=duration_ms,
        steps=steps,
    )


@tool()
def desktop_keyboard(
    action: str = "type",
    text: str | None = None,
    press_enter: bool = False,
    paste: bool = False,
    interval_ms: int = 0,
    keys: list[str] | None = None,
    confirm_dangerous: bool = False,
    layout: str | None = None,
    hwnd: int | None = None,
) -> Any:
    """action: 'type' (Unicode text into the focused window; paste=true for long text), 'hotkey' (keys like ['ctrl','s']), 'get_layout', 'set_layout' ('en'/'ru')."""
    target = _pick(
        "action",
        action,
        {"type": "type", "hotkey": "hotkey", "get_layout": "get_keyboard_layout", "set_layout": "set_keyboard_layout"},
    )
    return _call(
        target,
        text=text,
        press_enter=press_enter,
        paste=paste,
        interval_ms=interval_ms,
        keys=keys,
        confirm_dangerous=confirm_dangerous,
        layout=layout,
        hwnd=hwnd,
    )


@tool()
def desktop_clipboard(
    action: str = "get",
    text: str | None = None,
    paths: list[str] | None = None,
    image_path: str | None = None,
) -> Any:
    """action: 'get', 'set' (text), 'get_files', 'set_files' (paths), 'set_image' (image_path)."""
    target = _pick(
        "action",
        action,
        {
            "get": "clipboard_get",
            "set": "clipboard_set",
            "get_files": "clipboard_get_files",
            "set_files": "clipboard_set_files",
            "set_image": "clipboard_set_image",
        },
    )
    return _call(target, text=text, paths=paths, image_path=image_path)


@tool()
def desktop_window(
    action: str = "list",
    hwnd: int | None = None,
    title_contains: str | None = None,
    include_untitled: bool = False,
    chat_side: str = "left",
    chat_ratio: float = 0.30,
    chat_monitor_id: int | None = None,
    target_monitor_id: int | None = None,
    keep_chat_topmost: bool = False,
    enabled: bool = True,
) -> Any:
    """action: 'list', 'focus', 'minimize', 'maximize', 'restore', 'close', 'arrange' (chat beside target hwnd), 'set_topmost' (default: chat window), 'restore_layout'."""
    key = action.lower().strip()
    if key in {"minimize", "maximize", "restore", "close"}:
        return _call("window_action", hwnd=hwnd, operation=key)
    target = _pick(
        "action",
        action,
        {"list": "list_windows", "focus": "focus_window", "arrange": "arrange_workspace", "set_topmost": "set_topmost", "restore_layout": "restore_layout"},
    )
    return _call(
        target,
        hwnd=hwnd,
        target_hwnd=hwnd,
        title_contains=title_contains,
        include_untitled=include_untitled,
        chat_side=chat_side,
        chat_ratio=chat_ratio,
        chat_monitor_id=chat_monitor_id,
        target_monitor_id=target_monitor_id,
        keep_chat_topmost=keep_chat_topmost,
        enabled=enabled,
    )


@tool()
def desktop_app(
    action: str = "ensure",
    app: str | None = None,
    url: str | None = None,
    title_contains: str | None = None,
    args: str | None = None,
    arrange: bool = True,
    chat_side: str = "left",
    chat_ratio: float = 0.30,
    chat_monitor_id: int | None = None,
    target_monitor_id: int | None = None,
    include_state: bool = True,
    timeout_ms: int = 8000,
    query: str | None = None,
    running_only: bool = True,
    limit: int = 30,
) -> Any:
    """action: 'ensure' (reuse the window matching title_contains, else launch app / open url, arrange, return hwnd + controls), 'launch', 'open_url', 'list' (running apps; running_only=false for installed)."""
    target = _pick("action", action, {"ensure": "ensure_window", "launch": "launch_app", "open_url": "open_url", "list": "list_apps"})
    return _call(
        target,
        app=app,
        url=url,
        title_contains=title_contains,
        args=args,
        arrange=arrange,
        chat_side=chat_side,
        chat_ratio=chat_ratio,
        chat_monitor_id=chat_monitor_id,
        target_monitor_id=target_monitor_id,
        include_state=include_state,
        timeout_ms=timeout_ms,
        query=query,
        running_only=running_only,
        limit=limit,
    )


@tool(read_only=True)
def desktop_wait(
    until: str = "time",
    ms: int = 500,
    text: str | None = None,
    title_contains: str | None = None,
    template_path: str | None = None,
    hwnd: int | None = None,
    monitor_id: int = 1,
    left: int | None = None,
    top: int | None = None,
    width: int | None = None,
    height: int | None = None,
    content_only: bool = False,
    exclude_top_px: int = 0,
    timeout_ms: int | None = None,
    stable_ms: int | None = None,
    require_change: bool = True,
    any_text: list[str] | None = None,
    x: int | None = None,
    y: int | None = None,
    rgb: list[int] | None = None,
    tolerance: int = 12,
    pid: int | None = None,
    capture_occluded: bool = False,
    language: str | None = None,
    match_case: bool = False,
) -> Any:
    """until: 'time' (ms), 'stable' (screen changed and settled; use stable_ms=2500..4000 and content_only=False on streaming meta-search pages), 'content' (non-blank, optional any_text), 'text', 'text_gone', 'window', 'window_closed' (title_contains), 'image' (template_path), 'pixel' (x,y,rgb; timeout_ms=0 reads it), 'cursor_idle', 'dialog'."""
    names = {
        "time": "wait",
        "stable": "wait_stable",
        "content": "wait_content_ready",
        "text": "wait_text",
        "text_gone": "wait_text_gone",
        "window": "wait_window",
        "window_closed": "wait_window_closed",
        "image": "wait_image",
        "pixel": "wait_pixel",
        "cursor_idle": "wait_cursor_idle",
        "dialog": "wait_dialog",
    }
    target = _pick("until", until, names)
    region = None
    if "region" in REGISTRY[target].params:
        region = _region(hwnd, monitor_id, left, top, width, height, content_only, exclude_top_px)
    return _call(
        target,
        ms=ms,
        text=text,
        title_contains=title_contains,
        template_path=template_path,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        timeout_ms=timeout_ms,
        stable_ms=stable_ms,
        require_change=require_change,
        any_text=any_text,
        x=x,
        y=y,
        rgb=rgb,
        tolerance=tolerance,
        pid=pid,
        capture_occluded=capture_occluded,
        language=language,
        match_case=match_case,
    )


@tool()
def desktop_scroll_until(
    text: str | None = None,
    template_path: str | None = None,
    x: int | None = None,
    y: int | None = None,
    clicks_per_step: int = -5,
    max_scrolls: int = 10,
    settle_ms: int = 180,
    horizontal: bool = False,
    hwnd: int | None = None,
    monitor_id: int = 1,
    click: bool = False,
    offset_x: int = 0,
    offset_y: int = 0,
    capture_occluded: bool = False,
    content_only: bool = False,
    exclude_top_px: int = 0,
) -> Any:
    """Scroll until `text` (OCR) or `template_path` (image) is visible, optionally clicking it."""
    if not text and not template_path:
        raise ValueError("Provide either text or template_path")
    return _call(
        "scroll_until_image" if template_path else "scroll_until_text",
        text=text,
        template_path=template_path,
        x=x,
        y=y,
        clicks_per_step=clicks_per_step,
        max_scrolls=max_scrolls,
        settle_ms=settle_ms,
        horizontal=horizontal,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=_region(hwnd, monitor_id, None, None, None, None, content_only, exclude_top_px),
        click=click,
        offset_x=offset_x,
        offset_y=offset_y,
        capture_occluded=capture_occluded,
    )


@tool()
def desktop_file_dialog(
    path: str, hwnd: int | None = None, submit: bool = True, timeout_ms: int = 4000
) -> Any:
    """Type `path` into a Windows Open/Save dialog (of window hwnd) and confirm it."""
    return _call("handle_file_dialog", path=path, hwnd=hwnd, submit=submit, timeout_ms=timeout_ms)


@tool()
def desktop_process(
    action: str = "list",
    name: str | None = None,
    pid: int | None = None,
    hwnd: int | None = None,
    limit: int = 40,
) -> Any:
    """action: 'list' (filter by name), 'is_hung' (hwnd), 'kill' (pid or exact name)."""
    target = _pick("action", action, {"list": "process_list", "is_hung": "process_is_hung", "kill": "process_kill"})
    return _call(target, name=name, pid=pid, hwnd=hwnd, limit=limit)


# --- batching and control ----------------------------------------------------------------


@tool()
def desktop_batch(
    actions: list[dict[str, Any]],
    capture_after: bool = False,
    capture_on_error: bool = True,
    monitor_id: int = 1,
    capture_region: dict[str, int] | None = None,
    grid: bool = True,
    max_width: int = 1024,
    image_format: str = "jpeg",
    grayscale: bool = False,
    save_path: str | None = None,
    return_image: bool = True,
) -> Any:
    """Run up to 50 steps in one call. Each step is {"action": name, ...parameters}.

    Actions: ensure_window, launch_app, open_url, focus_window, window_action (operation), arrange_workspace, window_state,
    wait_dialog, handle_file_dialog; click (x/y, hwnd+relative, element_index, ocr_index, offset_x/y, modifiers),
    click_text, click_image, hover, mouse_down, mouse_up, move, drag, scroll, scroll_until_text,
    scroll_until_image, type (paste), hotkey, set_keyboard_layout; uia_invoke, uia_set_value, uia_set_by_index,
    uia_read, uia_scroll, ocr, ocr_near; wait, wait_stable, wait_content_ready, wait_window, wait_window_closed,
    wait_text, wait_text_gone, wait_image, wait_cursor_idle, wait_pixel.
    Step controls: save_as, $last_hwnd, $last_dialog, $last_x, $last_y, "$alias.field + N" ($$ = literal $),
    optional, retries, delay_ms, if_text_exists, if_text_missing, if_window_exists, if_window_missing,
    left/top/width/height, content_only. A failed wait/search stops the batch unless optional.
    """
    payload = run_batch(actions, monitor_id=monitor_id)
    wanted = capture_after if payload["ok"] else capture_on_error and not payload.get("aborted")
    capture: screen.CaptureResult | None = None
    if wanted:
        try:
            capture = screen.capture_screen(
                monitor_id=monitor_id,
                region=capture_region,
                max_width=max_width,
                image_format=image_format,
                grid=grid,
                grayscale=grayscale,
                save_path=save_path,
            )
            payload["capture"] = capture.to_metadata()
        except Exception as exc:
            payload["capture_error"] = str(exc)
    items: list[TextContent | ImageContent] = list(_content(payload))
    if capture is not None and return_image:
        items.append(_image_content(capture))
    return items


@tool()
def desktop_macro(
    action: str = "list",
    name: str | None = None,
    actions: list[dict[str, Any]] | None = None,
    params: dict[str, Any] | None = None,
    description: str = "",
    capture_after: bool = False,
) -> Any:
    """Saved desktop_batch recipes with ${param} placeholders. action: 'list', 'save', 'run', 'delete'."""
    verb = action.lower().strip()
    if verb == "list":
        return {"macros": macros.list_macros()}
    if not name:
        raise ValueError(f"name is required for action='{verb}'")
    if verb == "save":
        if not actions:
            raise ValueError("actions are required for action='save'")
        audit_action("desktop_macro", {"action": "save", "name": name, "steps": len(actions)})
        return macros.save_macro(name=name, actions=actions, description=description)
    if verb == "delete":
        audit_action("desktop_macro", {"action": "delete", "name": name})
        return macros.delete_macro(name=name)
    if verb == "run":
        expanded = macros.render_macro_actions(name=name, params=params)
        return desktop_batch(actions=expanded, capture_after=capture_after)
    raise ValueError("action must be 'list', 'save', 'delete', or 'run'")


@tool()
def desktop_control(
    action: str = "status",
    hwnd: int | None = None,
    message: str | None = None,
    auto_show: bool | None = None,
    protect_chat: bool | None = None,
    protected_hwnds: list[int] | None = None,
    protected_regions: list[dict[str, int]] | None = None,
    confirm_dangerous: bool | None = None,
    clear: bool = False,
    lines: int = 80,
    level: str | None = None,
) -> Any:
    """Server control. action: 'status' (overlay/ESC state), 'start'/'stop'/'update' (overlay session), 'abort', 'reset' (not after a user's ESC), 'policy' (read or tighten safety), 'monitors', 'logs'."""
    verb = action.lower().strip()
    controller = overlay.get_overlay_controller()
    if verb == "monitors":
        return _call("monitors")
    if verb == "logs":
        return read_recent_logs(lines=lines, level=level)
    if verb == "policy":
        changes = (protect_chat, protected_hwnds, protected_regions, confirm_dangerous)
        if any(v is not None for v in changes) or clear:
            audit_action("desktop_control", {"action": "policy", "clear": clear})
            return configure_safety_policy(
                protect_chat=protect_chat,
                protected_hwnds=protected_hwnds,
                protected_regions=protected_regions,
                confirm_dangerous=confirm_dangerous,
                clear=clear,
            )
        return get_safety_policy()
    if verb == "status":
        return controller.status()
    if verb == "start":
        if hwnd is not None:
            check_window_process(hwnd)
        return controller.start(hwnd=hwnd, message=message, auto_show=auto_show)
    if verb == "stop":
        return controller.stop()
    if verb == "reset":
        return controller.reset(auto_show=auto_show)
    if verb == "update":
        return controller.update(message=message, hwnd=hwnd)
    if verb == "abort":
        return controller.trigger_abort(reason=message or "Остановлено вручную", by_user=False)
    raise ValueError("action must be status, start, stop, update, abort, reset, policy, monitors or logs")


def run_server() -> None:
    configure_logging()
    ensure_dpi_aware()
    assert registry.REGISTRY, "action registry is empty"
    mcp.run(transport="stdio")
