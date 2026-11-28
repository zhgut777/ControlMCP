"""Windows enumeration, focus management, and UI Automation inspection/actions."""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
from typing import Any

import uiautomation as auto

from .winapi import (
    SW_MAXIMIZE,
    SW_MINIMIZE,
    SW_RESTORE,
    WNDENUMPROC,
    ensure_dpi_aware,
    get_process_name,
    get_window_class,
    get_window_pid,
    get_window_rect,
    get_window_title,
    get_work_area,
    is_window_maximized,
    kernel32,
    move_resize_window,
    set_window_topmost,
    user32,
)

WM_CLOSE = 0x0010

_SAVED_LAYOUT: dict[int, tuple[int, int, int, int, bool]] = {}
_IGNORED_AUTO_TARGET_PROCS = {
    "antigravity.exe",
    "ip-widget.exe",
    "nahimic3.exe",
    "applicationframehost.exe",
    "textinputhost.exe",
}
_IGNORED_AUTO_TARGET_CLASSES = {"Progman", "Shell_TrayWnd", "WorkerW"}

INTERACTIVE_CONTROL_TYPES = {
    "ButtonControl",
    "CheckBoxControl",
    "ComboBoxControl",
    "EditControl",
    "HyperlinkControl",
    "ListItemControl",
    "MenuItemControl",
    "RadioButtonControl",
    "ScrollBarControl",
    "SliderControl",
    "SpinnerControl",
    "SplitButtonControl",
    "TabItemControl",
    "TreeItemControl",
}


def list_windows(
    only_visible: bool = True,
    title_contains: str | None = None,
    include_untitled: bool = False,
) -> list[dict[str, Any]]:
    """Enumerate top-level windows with handles, process names, and bounds."""
    ensure_dpi_aware()
    needle = title_contains.lower() if title_contains else None
    foreground = int(user32.GetForegroundWindow() or 0)
    pid_cache: dict[int, str] = {}
    windows: list[dict[str, Any]] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        visible = bool(user32.IsWindowVisible(hwnd))
        if only_visible and not visible:
            return True

        title = get_window_title(hwnd)
        if not include_untitled and not title.strip():
            return True
        if needle and needle not in title.lower():
            return True

        try:
            left, top, right, bottom = get_window_rect(hwnd)
        except OSError:
            return True

        width = right - left
        height = bottom - top
        if only_visible and (width <= 0 or height <= 0):
            return True

        pid = get_window_pid(hwnd)
        if pid not in pid_cache:
            pid_cache[pid] = get_process_name(pid)

        windows.append(
            {
                "hwnd": int(hwnd),
                "title": title,
                "process": pid_cache[pid],
                "pid": pid,
                "class_name": get_window_class(hwnd),
                "is_visible": visible,
                "is_minimized": bool(user32.IsIconic(hwnd)),
                "is_foreground": int(hwnd) == foreground,
                "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
                "width": width,
                "height": height,
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return windows


def focus_window(hwnd: int, restore_if_minimized: bool = True) -> dict[str, Any]:
    """Bring a window to the foreground, restoring it first if minimized."""
    ensure_dpi_aware()
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h):
        raise ValueError(f"Window handle {hwnd} does not exist")

    if restore_if_minimized and user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)

    fg_hwnd = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0

    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(h)
        ok = bool(user32.SetForegroundWindow(h))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    return {
        "hwnd": int(hwnd),
        "title": get_window_title(hwnd),
        "focused": ok or int(user32.GetForegroundWindow() or 0) == int(hwnd),
    }


def window_action(hwnd: int, action: str) -> dict[str, Any]:
    """Perform a lifecycle action on a window: minimize, maximize, restore, or close."""
    ensure_dpi_aware()
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h):
        raise ValueError(f"Window handle {hwnd} does not exist")

    act = action.lower().strip()
    if act == "minimize":
        user32.ShowWindow(h, SW_MINIMIZE)
    elif act == "maximize":
        user32.ShowWindow(h, SW_MAXIMIZE)
    elif act == "restore":
        user32.ShowWindow(h, SW_RESTORE)
    elif act == "close":
        user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostMessageW(h, WM_CLOSE, 0, 0)
    else:
        raise ValueError("action must be one of: minimize, maximize, restore, close")

    return {"hwnd": int(hwnd), "action": act, "title": get_window_title(hwnd)}


def find_antigravity_window() -> dict[str, Any] | None:
    """Locate the primary visible Antigravity chat/IDE window."""
    windows = list_windows(only_visible=True)
    for win in windows:
        if win["process"].lower() == "antigravity.exe" and win["width"] >= 300 and win["height"] >= 300:
            return win
    for win in windows:
        if "antigravity" in win["title"].lower():
            return win
    return None


def _save_window_state(hwnd: int) -> None:
    if hwnd in _SAVED_LAYOUT or not user32.IsWindow(wintypes.HWND(hwnd)):
        return
    try:
        l, t, r, b = get_window_rect(hwnd)
        _SAVED_LAYOUT[hwnd] = (l, t, r, b, is_window_maximized(hwnd))
    except OSError:
        pass


def arrange_workspace(
    target_hwnd: int | None = None,
    chat_side: str = "left",
    chat_ratio: float = 0.30,
    keep_chat_topmost: bool = False,
) -> dict[str, Any]:
    """Tile the Antigravity chat window on one side and the target app on the other so chat stays visible."""
    ensure_dpi_aware()
    side = chat_side.lower().strip()
    if side not in {"left", "right"}:
        raise ValueError("chat_side must be 'left' or 'right'")

    ratio = max(0.20, min(float(chat_ratio), 0.50))
    w_left, w_top, w_right, w_bottom = get_work_area()
    work_w = max(600, w_right - w_left)
    work_h = max(400, w_bottom - w_top)

    chat_w = max(420, round(work_w * ratio))
    target_w = work_w - chat_w
    if side == "left":
        chat_box = (w_left, w_top, chat_w, work_h)
        target_box = (w_left + chat_w, w_top, target_w, work_h)
    else:
        target_box = (w_left, w_top, target_w, work_h)
        chat_box = (w_left + target_w, w_top, chat_w, work_h)

    chat_win = find_antigravity_window()
    chat_hwnd = int(chat_win["hwnd"]) if chat_win else None

    if target_hwnd is None:
        for win in list_windows(only_visible=True):
            if chat_hwnd and win["hwnd"] == chat_hwnd:
                continue
            if win["process"].lower() in _IGNORED_AUTO_TARGET_PROCS:
                continue
            if win["class_name"] in _IGNORED_AUTO_TARGET_CLASSES:
                continue
            if win["width"] >= 200 and win["height"] >= 200 or win["is_minimized"]:
                target_hwnd = int(win["hwnd"])
                break
    elif not user32.IsWindow(wintypes.HWND(target_hwnd)):
        raise ValueError(f"Target window handle {target_hwnd} does not exist")

    result: dict[str, Any] = {
        "work_area": {"left": w_left, "top": w_top, "right": w_right, "bottom": w_bottom},
        "chat_side": side,
    }

    if chat_hwnd is not None:
        _save_window_state(chat_hwnd)
        move_resize_window(
            chat_hwnd,
            chat_box[0],
            chat_box[1],
            chat_box[2],
            chat_box[3],
            topmost=True if keep_chat_topmost else False,
            activate=False,
        )
        result["chat_window"] = {
            "hwnd": chat_hwnd,
            "rect": {"left": chat_box[0], "top": chat_box[1], "width": chat_box[2], "height": chat_box[3]},
            "topmost": keep_chat_topmost,
        }

    if target_hwnd is not None:
        _save_window_state(target_hwnd)
        move_resize_window(
            target_hwnd,
            target_box[0],
            target_box[1],
            target_box[2],
            target_box[3],
            topmost=False,
            activate=True,
        )
        result["target_window"] = {
            "hwnd": int(target_hwnd),
            "title": get_window_title(target_hwnd),
            "rect": {
                "left": target_box[0],
                "top": target_box[1],
                "width": target_box[2],
                "height": target_box[3],
            },
        }

    return result


def set_topmost(hwnd: int | None = None, enabled: bool = True) -> dict[str, Any]:
    """Pin or unpin a window (defaults to the Antigravity window) as always-on-top."""
    ensure_dpi_aware()
    target = hwnd
    if target is None:
        chat_win = find_antigravity_window()
        if chat_win is None:
            raise LookupError("Could not find visible Antigravity window")
        target = int(chat_win["hwnd"])
    elif not user32.IsWindow(wintypes.HWND(target)):
        raise ValueError(f"Window handle {target} does not exist")

    set_window_topmost(target, enabled=enabled)
    return {"hwnd": int(target), "title": get_window_title(target), "topmost": bool(enabled)}


def restore_layout() -> dict[str, Any]:
    """Restore previously saved bounds and unpin topmost state for arranged windows."""
    ensure_dpi_aware()
    restored: list[dict[str, Any]] = []
    for hwnd, (l, t, r, b, was_max) in list(_SAVED_LAYOUT.items()):
        if not user32.IsWindow(wintypes.HWND(hwnd)):
            continue
        set_window_topmost(hwnd, enabled=False)
        move_resize_window(hwnd, l, t, max(100, r - l), max(100, b - t), topmost=False, activate=False)
        if was_max:
            user32.ShowWindow(wintypes.HWND(hwnd), SW_MAXIMIZE)
        restored.append({"hwnd": int(hwnd), "title": get_window_title(hwnd), "maximized": was_max})
    _SAVED_LAYOUT.clear()
    return {"restored_count": len(restored), "windows": restored}


VALUE_CONTROL_TYPES = {
    "EditControl",
    "ComboBoxControl",
    "DocumentControl",
    "SpinnerControl",
    "SliderControl",
    "TextControl",
}


def _serialize_control(ctrl: auto.Control) -> dict[str, Any]:
    rect = ctrl.BoundingRectangle
    left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    w = max(0, right - left)
    h = max(0, bottom - top)
    ctype = ctrl.ControlTypeName
    node: dict[str, Any] = {
        "control_type": ctype,
        "name": ctrl.Name or "",
        "automation_id": ctrl.AutomationId or "",
        "class_name": ctrl.ClassName or "",
        "is_enabled": bool(ctrl.IsEnabled),
        "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
    }
    if w > 0 and h > 0:
        node["center"] = {"x": left + w // 2, "y": top + h // 2}

    if ctype in VALUE_CONTROL_TYPES:
        try:
            val_pat = ctrl.GetValuePattern()
            if val_pat is not None:
                val = val_pat.Value
                if val is not None:
                    node["value"] = val[:200]
        except Exception:
            pass

    return node


def _get_root_control(hwnd: int | None) -> auto.Control:
    if hwnd is not None:
        if not user32.IsWindow(wintypes.HWND(hwnd)):
            raise ValueError(f"Window handle {hwnd} does not exist")
        return auto.ControlFromHandle(hwnd)
    fg = user32.GetForegroundWindow()
    if fg:
        return auto.ControlFromHandle(fg)
    return auto.GetRootControl()


def get_ui_tree(
    hwnd: int | None = None,
    max_depth: int = 4,
    max_nodes: int = 180,
    interactive_only: bool = False,
) -> dict[str, Any]:
    """Return a bounded UI Automation tree for a window (or current foreground window)."""
    ensure_dpi_aware()
    max_depth = max(1, min(max_depth, 10))
    max_nodes = max(10, min(max_nodes, 600))

    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        root = _get_root_control(hwnd)
        count = 0
        truncated = False

        def _walk(ctrl: auto.Control, depth: int) -> dict[str, Any] | None:
            nonlocal count, truncated
            if count >= max_nodes:
                truncated = True
                return None

            is_interactive = ctrl.ControlTypeName in INTERACTIVE_CONTROL_TYPES
            children_nodes: list[dict[str, Any]] = []
            if depth < max_depth:
                for child in ctrl.GetChildren():
                    if count >= max_nodes:
                        truncated = True
                        break
                    serialized_child = _walk(child, depth + 1)
                    if serialized_child is not None:
                        children_nodes.append(serialized_child)

            if interactive_only and depth > 0 and not is_interactive and not children_nodes:
                return None

            count += 1
            node = _serialize_control(ctrl)
            if children_nodes:
                node["children"] = children_nodes
            return node

        tree = _walk(root, 0)
        return {
            "node_count": count,
            "truncated": truncated,
            "tree": tree,
        }


def find_ui_elements(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    max_depth: int = 6,
    max_results: int = 20,
) -> list[dict[str, Any]]:
    """Breadth-first search for UI Automation elements matching any combination of filters."""
    ensure_dpi_aware()
    max_depth = max(1, min(max_depth, 12))
    max_results = max(1, min(max_results, 100))

    name_l = name.lower() if name else None
    ct_l = control_type.lower() if control_type else None
    aid_l = automation_id.lower() if automation_id else None

    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        root = _get_root_control(hwnd)
        matches: list[dict[str, Any]] = []
        queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
        visited = 0
        max_visit = 1500

        while queue and len(matches) < max_results and visited < max_visit:
            ctrl, depth = queue.popleft()
            visited += 1

            c_name = (ctrl.Name or "").lower()
            c_type = (ctrl.ControlTypeName or "").lower()
            c_aid = (ctrl.AutomationId or "").lower()

            ok = True
            if name_l is not None and name_l not in c_name:
                ok = False
            if ok and ct_l is not None and ct_l not in c_type:
                ok = False
            if ok and aid_l is not None and aid_l != c_aid:
                ok = False

            if ok and depth > 0:
                entry = _serialize_control(ctrl)
                entry["match_index"] = len(matches)
                matches.append(entry)

            if depth < max_depth:
                try:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
                except Exception:
                    continue

        return matches


def _locate_control(
    hwnd: int | None,
    name: str | None,
    control_type: str | None,
    automation_id: str | None,
    index: int,
    max_depth: int = 7,
) -> auto.Control:
    if not any([name, control_type, automation_id]):
        raise ValueError("Provide at least one filter: name, control_type, or automation_id")

    name_l = name.lower() if name else None
    ct_l = control_type.lower() if control_type else None
    aid_l = automation_id.lower() if automation_id else None

    root = _get_root_control(hwnd)
    queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
    matches: list[auto.Control] = []
    visited = 0

    while queue and visited < 1500:
        ctrl, depth = queue.popleft()
        visited += 1
        c_name = (ctrl.Name or "").lower()
        c_type = (ctrl.ControlTypeName or "").lower()
        c_aid = (ctrl.AutomationId or "").lower()

        ok = True
        if name_l is not None and name_l not in c_name:
            ok = False
        if ok and ct_l is not None and ct_l not in c_type:
            ok = False
        if ok and aid_l is not None and aid_l != c_aid:
            ok = False

        if ok and depth > 0:
            if len(matches) == index:
                return ctrl
            matches.append(ctrl)

        if depth < max_depth:
            try:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue

    raise LookupError(
        f"UI element not found (name={name!r}, control_type={control_type!r}, "
        f"automation_id={automation_id!r}, index={index})"
    )


def uia_invoke(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
) -> dict[str, Any]:
    """Trigger an element via UI Automation patterns, falling back to clicking its center."""
    ensure_dpi_aware()
    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        ctrl = _locate_control(hwnd, name, control_type, automation_id, index)
        info = _serialize_control(ctrl)

        for pat_name, getter, method in (
            ("InvokePattern", ctrl.GetInvokePattern, "Invoke"),
            ("TogglePattern", ctrl.GetTogglePattern, "Toggle"),
            ("SelectionItemPattern", ctrl.GetSelectionItemPattern, "Select"),
            ("ExpandCollapsePattern", ctrl.GetExpandCollapsePattern, "Expand"),
        ):
            try:
                pat = getter()
                if pat is not None:
                    getattr(pat, method)()
                    info["invoked_via"] = pat_name
                    return info
            except Exception:
                continue

        center = info.get("center")
        if center:
            from .input_ctrl import mouse_click

            mouse_click(x=center["x"], y=center["y"], button="left", clicks=1)
            info["invoked_via"] = "mouse_click_fallback"
            return info

        raise RuntimeError(
            f"Element {info['control_type']} ({info['name']!r}) does not support "
            "Invoke/Toggle/SelectionItem/ExpandCollapse patterns and has no clickable bounds."
        )


def uia_set_value(
    value: str,
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
) -> dict[str, Any]:
    """Set text value of a UI element via UI Automation ValuePattern."""
    ensure_dpi_aware()
    with auto.UIAutomationInitializerInThread():
        ctrl = _locate_control(hwnd, name, control_type, automation_id, index)
        info = _serialize_control(ctrl)
        pat = ctrl.GetValuePattern()
        if pat is None:
            raise RuntimeError(
                f"Element {info['control_type']} ({info['name']!r}) does not support ValuePattern; "
                "click its center and use type_text."
            )
        pat.SetValue(value)
        info["value_set"] = value
        return info


_ELEMENT_CACHE: dict[int, list[dict[str, Any]]] = {}


def get_window_state(
    hwnd: int | None = None,
    include_tree: bool = True,
    include_ocr: bool = False,
    interactive_only: bool = True,
    max_depth: int = 5,
    max_nodes: int = 80,
) -> dict[str, Any]:
    """Return a compact, Codex-style indexed snapshot: focused_element + indexed tree + optional OCR."""
    ensure_dpi_aware()
    max_depth = max(1, min(max_depth, 10))
    max_nodes = max(10, min(max_nodes, 250))

    target_hwnd = hwnd if hwnd is not None else int(user32.GetForegroundWindow() or 0)
    if target_hwnd and not user32.IsWindow(wintypes.HWND(target_hwnd)):
        raise ValueError(f"Window handle {target_hwnd} does not exist")

    l, t, r, b = get_window_rect(target_hwnd) if target_hwnd else (0, 0, 0, 0)
    state: dict[str, Any] = {
        "hwnd": target_hwnd,
        "title": get_window_title(target_hwnd) if target_hwnd else "",
        "process": get_process_name(get_window_pid(target_hwnd)) if target_hwnd else "",
        "rect": {"left": l, "top": t, "right": r, "bottom": b},
    }

    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        try:
            focused = auto.GetFocusedControl()
            if focused is not None:
                f_info = _serialize_control(focused)
                state["focused_element"] = (
                    f"{f_info['control_type']} {f_info['name']!r}"
                    + (f" value={f_info['value']!r}" if "value" in f_info else "")
                    + (
                        f" @ {f_info['center']['x']},{f_info['center']['y']}"
                        if "center" in f_info
                        else ""
                    )
                )
        except Exception:
            state["focused_element"] = None

        if include_tree:
            root = _get_root_control(target_hwnd if target_hwnd else None)
            cached: list[dict[str, Any]] = []
            lines: list[str] = []
            queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
            visited = 0

            while queue and len(cached) < max_nodes and visited < 1200:
                ctrl, depth = queue.popleft()
                visited += 1
                ctype = ctrl.ControlTypeName
                is_inter = ctype in INTERACTIVE_CONTROL_TYPES
                name = (ctrl.Name or "").strip()

                if depth > 0 and (not interactive_only or is_inter or name):
                    info = _serialize_control(ctrl)
                    if "center" in info and (is_inter or name or "value" in info):
                        idx = len(cached)
                        cached.append(info)
                        cx, cy = info["center"]["x"], info["center"]["y"]
                        val_part = f" val={info['value']!r}" if "value" in info else ""
                        lines.append(f"[{idx}] {ctype} {name!r}{val_part} @ {cx},{cy}")

                if depth < max_depth:
                    try:
                        for child in ctrl.GetChildren():
                            queue.append((child, depth + 1))
                    except Exception:
                        continue

            _ELEMENT_CACHE[target_hwnd] = cached
            state["element_count"] = len(cached)
            state["elements_compact"] = lines

    if include_ocr and target_hwnd:
        from .ocr import ocr_screen

        ocr_res = ocr_screen(hwnd=target_hwnd, compact=True)
        state["ocr_lines"] = ocr_res.get("lines_compact", [])
        state["ocr_elapsed_ms"] = ocr_res.get("elapsed_ms")

    return state


def get_cached_element(hwnd: int, element_index: int) -> dict[str, Any]:
    """Return cached element metadata from the latest `get_window_state` snapshot for `hwnd`."""
    elements = _ELEMENT_CACHE.get(int(hwnd))
    if not elements:
        raise LookupError(f"No cached UI elements for hwnd={hwnd}; call desktop_window_state first")
    if element_index < 0 or element_index >= len(elements):
        raise IndexError(f"element_index={element_index} out of range 0..{len(elements) - 1}")
    return elements[element_index]


def click_by_index(
    hwnd: int,
    element_index: int,
    button: str = "left",
    clicks: int = 1,
) -> dict[str, Any]:
    """Click a cached UI element by its `[index]` from `desktop_window_state`."""
    from .input_ctrl import mouse_click

    info = get_cached_element(hwnd, element_index)
    center = info["center"]
    res = mouse_click(x=center["x"], y=center["y"], button=button, clicks=clicks)
    return {"element_index": element_index, "name": info["name"], **res}


def set_value_by_index(hwnd: int, element_index: int, value: str) -> dict[str, Any]:
    """Focus a cached editable element by index, select all, and type replacement text."""
    from .input_ctrl import mouse_click, press_hotkey, type_text

    info = get_cached_element(hwnd, element_index)
    center = info["center"]
    focus_window(hwnd)
    mouse_click(x=center["x"], y=center["y"], button="left", clicks=1)
    press_hotkey(["ctrl", "a"])
    typed = type_text(value)
    return {"element_index": element_index, "name": info["name"], **typed}
