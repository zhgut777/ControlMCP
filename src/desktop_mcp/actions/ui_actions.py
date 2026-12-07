"""Windows UI Automation: reading and acting on controls."""

from __future__ import annotations

from typing import Any

from .. import uia
from ..safety import check_window_allowed, check_window_process
from . import action


def _guard_window(p: dict[str, Any]) -> None:
    check_window_allowed(p.get("hwnd"))


@action("window_state")
def window_state(
    hwnd: int | None = None,
    include_tree: bool = True,
    include_ocr: bool = False,
    interactive_only: bool = True,
    max_depth: int = 5,
    max_nodes: int = 80,
) -> dict[str, Any]:
    check_window_process(hwnd)
    return uia.get_window_state(
        hwnd=hwnd,
        include_tree=include_tree,
        include_ocr=include_ocr,
        interactive_only=interactive_only,
        max_depth=max_depth,
        max_nodes=max_nodes,
    )


@action("ui_tree")
def ui_tree(
    hwnd: int | None = None,
    max_depth: int = 4,
    max_nodes: int = 180,
    interactive_only: bool = False,
) -> dict[str, Any]:
    check_window_process(hwnd)
    return uia.get_ui_tree(
        hwnd=hwnd, max_depth=max_depth, max_nodes=max_nodes, interactive_only=interactive_only
    )


@action("find_elements")
def find_elements(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    max_depth: int = 6,
    max_results: int = 20,
) -> list[dict[str, Any]]:
    check_window_process(hwnd)
    return uia.find_ui_elements(
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        max_depth=max_depth,
        max_results=max_results,
    )


@action("uia_read")
def uia_read(
    hwnd: int | None = None,
    element_index: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    max_children: int = 40,
) -> dict[str, Any]:
    check_window_process(hwnd)
    return uia.uia_read_control(
        hwnd=hwnd,
        element_index=element_index,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
        max_children=max_children,
    )


@action("uia_invoke", mutates=True, guard=_guard_window)
def uia_invoke(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    element_index: int | None = None,
    fallback_click: bool = True,
) -> dict[str, Any]:
    return uia.uia_invoke(
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
        element_index=element_index,
        fallback_click=fallback_click,
    )


@action("uia_set_value", mutates=True, guard=_guard_window, redact=("value",))
def uia_set_value(
    value: str,
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
) -> dict[str, Any]:
    return uia.uia_set_value(
        value=value,
        hwnd=hwnd,
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        index=index,
    )


@action("uia_set_by_index", mutates=True, guard=_guard_window, redact=("value",))
def uia_set_by_index(hwnd: int, element_index: int, value: str) -> dict[str, Any]:
    return uia.set_value_by_index(hwnd=hwnd, element_index=element_index, value=value)


@action("uia_scroll", mutates=True, guard=_guard_window)
def uia_scroll(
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
