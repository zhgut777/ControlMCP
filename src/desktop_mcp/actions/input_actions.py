"""Mouse, keyboard and clipboard."""

from __future__ import annotations

from typing import Any

from .. import input_ctrl, ocr, screen, uia
from ..safety import (
    check_hotkey_allowed,
    check_point_allowed,
    check_window_allowed,
    check_window_process,
)
from ..winapi import get_cursor_pos, get_keyboard_layout, get_window_rect, set_keyboard_layout
from . import action


def _check_point_or_cursor(x: int | None, y: int | None) -> None:
    if x is None or y is None:
        x, y = get_cursor_pos()
    check_point_allowed(x, y)


def _click_at(
    x: int | None,
    y: int | None,
    button: str,
    clicks: int,
    interval_ms: int,
    modifiers: list[str] | None,
) -> dict[str, Any]:
    _check_point_or_cursor(x, y)
    kwargs: dict[str, Any] = {"x": x, "y": y, "button": button, "clicks": clicks, "interval_ms": interval_ms}
    if modifiers:
        kwargs["modifiers"] = modifiers
    return input_ctrl.mouse_click(**kwargs)


def _guard_click(p: dict[str, Any]) -> None:
    if p.get("hwnd") is not None:
        check_window_allowed(p["hwnd"])
    if not p.get("relative"):
        check_point_allowed(p.get("x"), p.get("y"))


def _guard_optional_window(p: dict[str, Any]) -> None:
    if p.get("hwnd") is not None:
        check_window_allowed(p["hwnd"])
    else:
        check_window_process(None)


@action("click", mutates=True, guard=_guard_click)
def click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    hwnd: int | None = None,
    relative: bool = False,
    element_index: int | None = None,
    ocr_index: int | None = None,
    ocr_snapshot_id: int | None = None,
    ocr_cache_key: int | None = None,
    activate_window: bool = True,
    modifiers: list[str] | None = None,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    if hwnd is not None and activate_window:
        uia.ensure_focus(hwnd)

    if element_index is not None:
        if hwnd is None:
            raise ValueError("hwnd is required when clicking by element_index")
        if not (modifiers or offset_x or offset_y):
            return uia.click_by_index(hwnd=hwnd, element_index=element_index, button=button, clicks=clicks)
        elem = uia.get_cached_element(hwnd, element_index)
        center = elem["center"]
        res = _click_at(
            center["x"] + offset_x, center["y"] + offset_y, button, clicks, interval_ms, modifiers
        )
        return {"element_index": element_index, "name": elem["name"], **res}

    if ocr_index is not None:
        key = ocr_cache_key if ocr_cache_key is not None else (hwnd if hwnd is not None else 0)
        tx, ty = ocr.get_cached_ocr_point(cache_key=key, ocr_index=ocr_index, snapshot_id=ocr_snapshot_id)
        res = _click_at(tx + offset_x, ty + offset_y, button, clicks, interval_ms, modifiers)
        return {"ocr_index": ocr_index, **res}

    if relative and hwnd is not None and x is not None and y is not None:
        left, top, _right, _bottom = get_window_rect(hwnd)
        x, y = left + x, top + y
    if x is not None and y is not None:
        x, y = x + offset_x, y + offset_y
    return _click_at(x, y, button, clicks, interval_ms, modifiers)


@action("click_text", mutates=True, guard=_guard_optional_window)
def click_text(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    match_case: bool = False,
    index: int = 0,
    capture_occluded: bool = False,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    modifiers: list[str] | None = None,
    activate_window: bool = True,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    if hwnd is not None and activate_window:
        uia.ensure_focus(hwnd)  # before reading, so another window cannot cover the target
    found = ocr.find_text_center(
        text=text,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        language=language,
        match_case=match_case,
        index=index,
        capture_occluded=capture_occluded,
    )
    clicked = _click_at(
        int(found["x"]) + offset_x, int(found["y"]) + offset_y, button, clicks, interval_ms, modifiers
    )
    return {**found, **clicked}


@action("click_image", mutates=True, guard=_guard_optional_window)
def click_image(
    template_path: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    threshold: float = 0.88,
    grayscale: bool = True,
    capture_occluded: bool = False,
    button: str = "left",
    clicks: int = 1,
    interval_ms: int = 50,
    modifiers: list[str] | None = None,
    activate_window: bool = True,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    if hwnd is not None and activate_window:
        uia.ensure_focus(hwnd)
    found = screen.find_image(
        template_path=template_path,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        threshold=threshold,
        max_results=1,
        grayscale=grayscale,
        capture_occluded=capture_occluded,
    )
    if not found["found"]:
        raise LookupError(f"Template image {template_path!r} not found above threshold={threshold}")
    hit = found["best"]
    clicked = _click_at(
        int(hit["x"]) + offset_x, int(hit["y"]) + offset_y, button, clicks, interval_ms, modifiers
    )
    return {**hit, **clicked}


def _guard_point(p: dict[str, Any]) -> None:
    _check_point_or_cursor(p.get("x"), p.get("y"))


@action("move", mutates=True)
def move(x: int, y: int) -> dict[str, Any]:
    nx, ny = input_ctrl.mouse_move(x, y)
    return {"x": nx, "y": ny}


@action("cursor_pos")
def cursor_pos() -> dict[str, int]:
    x, y = get_cursor_pos()
    return {"x": x, "y": y}


@action("hover", mutates=True, guard=_guard_point)
def hover(x: int | None = None, y: int | None = None, button: str = "left") -> dict[str, Any]:
    return input_ctrl.mouse_button_action(action="hover", x=x, y=y, button=button)


@action("mouse_down", mutates=True, guard=_guard_point)
def mouse_down(x: int | None = None, y: int | None = None, button: str = "left") -> dict[str, Any]:
    return input_ctrl.mouse_button_action(action="down", x=x, y=y, button=button)


@action("mouse_up", mutates=True, guard=_guard_point)
def mouse_up(x: int | None = None, y: int | None = None, button: str = "left") -> dict[str, Any]:
    return input_ctrl.mouse_button_action(action="up", x=x, y=y, button=button)


def _guard_drag(p: dict[str, Any]) -> None:
    check_point_allowed(p.get("x1"), p.get("y1"))
    check_point_allowed(p.get("x2"), p.get("y2"))


@action("drag", mutates=True, guard=_guard_drag)
def drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    button: str = "left",
    steps: int = 16,
    duration_ms: int = 250,
) -> dict[str, Any]:
    return input_ctrl.mouse_drag(
        x1=x1, y1=y1, x2=x2, y2=y2, button=button, steps=steps, duration_ms=duration_ms
    )


@action("scroll", mutates=True, guard=_guard_point)
def scroll(
    clicks: int,
    x: int | None = None,
    y: int | None = None,
    horizontal: bool = False,
    direction: str | None = None,
) -> dict[str, Any]:
    heading = (direction or "").lower().strip()
    if heading in {"up", "right"}:
        clicks = abs(clicks)
    elif heading in {"down", "left"}:
        clicks = -abs(clicks)
    if heading in {"left", "right"}:
        horizontal = True
    return input_ctrl.mouse_scroll(clicks=clicks, x=x, y=y, horizontal=horizontal)


def _guard_keyboard(_p: dict[str, Any]) -> None:
    check_window_allowed(None)


@action("type", mutates=True, guard=_guard_keyboard, redact=("text",))
def type_action(
    text: str, interval_ms: int = 0, press_enter: bool = False, paste: bool = False
) -> dict[str, Any]:
    return input_ctrl.type_text(text=text, interval_ms=interval_ms, press_enter=press_enter, paste=paste)


def _guard_hotkey(p: dict[str, Any]) -> None:
    check_window_allowed(None)
    check_hotkey_allowed(p["keys"], confirm_dangerous=bool(p.get("confirm_dangerous", False)))


@action("hotkey", mutates=True, guard=_guard_hotkey)
def hotkey(keys: list[str], confirm_dangerous: bool = False) -> dict[str, Any]:
    return {"keys": input_ctrl.press_hotkey(keys)}


@action("get_keyboard_layout")
def get_layout(hwnd: int | None = None) -> dict[str, Any]:
    return get_keyboard_layout(hwnd=hwnd)


def _guard_window(p: dict[str, Any]) -> None:
    check_window_allowed(p.get("hwnd"))


@action("set_keyboard_layout", mutates=True, guard=_guard_window)
def set_layout(layout: str, hwnd: int | None = None) -> dict[str, Any]:
    return set_keyboard_layout(layout=layout, hwnd=hwnd)


@action("clipboard_get")
def clipboard_get() -> dict[str, str]:
    return {"text": input_ctrl.clipboard_get()}


@action("clipboard_get_files")
def clipboard_get_files() -> dict[str, Any]:
    return {"files": input_ctrl.clipboard_get_files()}


@action("clipboard_set", mutates=True, redact=("text",))
def clipboard_set(text: str) -> dict[str, Any]:
    return input_ctrl.clipboard_set(text)


@action("clipboard_set_files", mutates=True)
def clipboard_set_files(paths: list[str]) -> dict[str, Any]:
    return input_ctrl.clipboard_set_files(paths)


@action("clipboard_set_image", mutates=True)
def clipboard_set_image(image_path: str) -> dict[str, Any]:
    return input_ctrl.clipboard_set_image(image_path)
