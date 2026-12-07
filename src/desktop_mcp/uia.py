"""Windows enumeration, focus management, and UI Automation inspection/actions."""

from __future__ import annotations

from collections import deque
from ctypes import wintypes
import time
from typing import Any

import uiautomation as auto

from .overlay import check_abort, interruptible_sleep
from .safety import check_point_allowed, check_window_allowed

from .winapi import (
    GW_OWNER,
    SW_MAXIMIZE,
    SW_MINIMIZE,
    SW_RESTORE,
    WNDENUMPROC,
    ensure_dpi_aware,
    get_monitor_work_area,
    get_process_name,
    get_window_class,
    get_window_pid,
    get_window_rect,
    get_window_title,
    get_work_area,
    is_input_blocked_by_elevation,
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
_IGNORED_AUTO_TARGET_CLASSES = {"Progman", "Shell_TrayWnd", "WorkerW", "ControlMCPOverlayWindow"}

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


def ensure_focus(hwnd: int, restore_if_minimized: bool = True) -> None:
    """Focus `hwnd` or raise, so that input never lands in some other window."""
    for attempt in range(3):
        if focus_window(hwnd, restore_if_minimized=restore_if_minimized).get("focused"):
            break
        interruptible_sleep(0.05 * (attempt + 1))
    else:
        raise RuntimeError(
            f"Could not bring window hwnd={hwnd} to the foreground; no input was sent. "
            "Close blocking menus/dialogs or ask the user to click the window."
        )
    if is_input_blocked_by_elevation(hwnd):
        raise PermissionError(
            f"Window hwnd={hwnd} runs as administrator and this server does not: "
            "Windows would silently drop the input."
        )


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
    chat_monitor_id: int | None = None,
    target_monitor_id: int | None = None,
) -> dict[str, Any]:
    """Tile Antigravity chat and target window (on same monitor side-by-side or across two monitors)."""
    ensure_dpi_aware()
    side = chat_side.lower().strip()
    if side not in {"left", "right"}:
        raise ValueError("chat_side must be 'left' or 'right'")

    ratio = max(0.20, min(float(chat_ratio), 0.50))
    if chat_monitor_id is not None and target_monitor_id is not None and chat_monitor_id != target_monitor_id:
        c_l, c_t, c_r, c_b = get_monitor_work_area(monitor_id=chat_monitor_id)
        t_l, t_t, t_r, t_b = get_monitor_work_area(monitor_id=target_monitor_id)
        chat_box = (c_l, c_t, max(400, c_r - c_l), max(300, c_b - c_t))
        target_box = (t_l, t_t, max(400, t_r - t_l), max(300, t_b - t_t))
        w_left, w_top, w_right, w_bottom = t_l, t_t, t_r, t_b
    else:
        mon = target_monitor_id or chat_monitor_id
        w_left, w_top, w_right, w_bottom = (
            get_monitor_work_area(monitor_id=mon) if mon is not None else get_work_area()
        )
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


def _serialize_control(
    ctrl: auto.Control,
    *,
    ctype: str | None = None,
    name: str | None = None,
    check_button_toggle: bool = True,
) -> dict[str, Any]:
    rect = ctrl.BoundingRectangle
    left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    w = max(0, right - left)
    h = max(0, bottom - top)
    resolved_ctype = ctype if ctype is not None else (ctrl.ControlTypeName or "")
    resolved_name = name if name is not None else (ctrl.Name or "")
    node: dict[str, Any] = {
        "control_type": resolved_ctype,
        "name": resolved_name,
        "automation_id": ctrl.AutomationId or "",
        "class_name": ctrl.ClassName or "",
        "is_enabled": bool(ctrl.IsEnabled),
        "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
    }
    if w > 0 and h > 0:
        node["center"] = {"x": left + w // 2, "y": top + h // 2}

    if resolved_ctype in VALUE_CONTROL_TYPES:
        try:
            val_pat = ctrl.GetValuePattern()
            if val_pat is not None:
                val = val_pat.Value
                if val is not None:
                    node["value"] = val[:200]
        except Exception:
            pass

    toggle_types = {"CheckBoxControl", "RadioButtonControl", "ButtonControl"} if check_button_toggle else {"CheckBoxControl", "RadioButtonControl"}
    if resolved_ctype in toggle_types:
        try:
            tog = ctrl.GetTogglePattern()
            if tog is not None:
                node["is_checked"] = int(tog.ToggleState) == 1
        except Exception:
            pass

    if resolved_ctype in {"ListItemControl", "TabItemControl", "RadioButtonControl", "TreeItemControl"}:
        try:
            sel = ctrl.GetSelectionItemPattern()
            if sel is not None:
                node["is_selected"] = bool(sel.IsSelected)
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
    time_budget_ms: int = 3500,
) -> dict[str, Any]:
    """Return a bounded UI Automation tree for a window (or current foreground window)."""
    ensure_dpi_aware()
    max_depth = max(1, min(max_depth, 10))
    max_nodes = max(10, min(max_nodes, 600))
    deadline = time.perf_counter() + max(0.2, min(int(time_budget_ms), 15000) / 1000.0)

    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        root = _get_root_control(hwnd)
        count = 0
        visited = 0
        truncated = False
        timed_out = False

        def _walk(ctrl: auto.Control, depth: int) -> dict[str, Any] | None:
            nonlocal count, visited, truncated, timed_out
            if count >= max_nodes:
                truncated = True
                return None
            visited += 1
            if visited % 20 == 0:
                check_abort()
                if time.perf_counter() >= deadline:
                    truncated = True
                    timed_out = True
                    return None

            try:
                ctype = ctrl.ControlTypeName or ""
            except Exception:
                return None
            is_interactive = ctype in INTERACTIVE_CONTROL_TYPES
            children_nodes: list[dict[str, Any]] = []
            if depth < max_depth:
                try:
                    children = ctrl.GetChildren()
                except Exception:
                    children = []
                for child in children:
                    if count >= max_nodes or timed_out:
                        truncated = True
                        break
                    serialized_child = _walk(child, depth + 1)
                    if serialized_child is not None:
                        children_nodes.append(serialized_child)

            if interactive_only and depth > 0 and not is_interactive and not children_nodes:
                return None

            try:
                node = _serialize_control(ctrl, ctype=ctype, check_button_toggle=False)
            except Exception:
                return None
            count += 1
            if children_nodes:
                node["children"] = children_nodes
            return node

        tree = _walk(root, 0)
        out: dict[str, Any] = {
            "node_count": count,
            "truncated": truncated,
            "tree": tree,
        }
        if timed_out:
            out["truncated_by_timeout"] = True
        return out


def find_ui_elements(
    hwnd: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    max_depth: int = 6,
    max_results: int = 20,
    time_budget_ms: int = 4000,
) -> list[dict[str, Any]]:
    """Breadth-first search for UI Automation elements matching any combination of filters."""
    ensure_dpi_aware()
    max_depth = max(1, min(max_depth, 12))
    max_results = max(1, min(max_results, 100))
    deadline = time.perf_counter() + max(0.2, min(int(time_budget_ms), 15000) / 1000.0)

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
            if visited % 20 == 0:
                check_abort()
                if time.perf_counter() >= deadline:
                    break

            if depth > 0:
                try:
                    ok = True
                    fetched_ctype: str | None = None
                    fetched_name: str | None = None
                    if ct_l is not None:
                        fetched_ctype = ctrl.ControlTypeName or ""
                        if ct_l not in fetched_ctype.lower():
                            ok = False
                    if ok and name_l is not None:
                        fetched_name = ctrl.Name or ""
                        if name_l not in fetched_name.lower():
                            ok = False
                    if ok and aid_l is not None:
                        c_aid = (ctrl.AutomationId or "").lower()
                        if aid_l != c_aid:
                            ok = False

                    if ok:
                        entry = _serialize_control(ctrl, ctype=fetched_ctype, name=fetched_name)
                        entry["match_index"] = len(matches)
                        matches.append(entry)
                except Exception:
                    continue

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
    time_budget_ms: int = 4000,
) -> auto.Control:
    if not any([name, control_type, automation_id]):
        raise ValueError("Provide at least one filter: name, control_type, or automation_id")

    name_l = name.lower() if name else None
    ct_l = control_type.lower() if control_type else None
    aid_l = automation_id.lower() if automation_id else None
    deadline = time.perf_counter() + max(0.2, min(int(time_budget_ms), 15000) / 1000.0)

    root = _get_root_control(hwnd)
    queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
    matches: list[auto.Control] = []
    visited = 0

    while queue and visited < 1500:
        ctrl, depth = queue.popleft()
        visited += 1
        if visited % 20 == 0:
            check_abort()
            if time.perf_counter() >= deadline:
                break

        if depth > 0:
            try:
                ok = True
                if ct_l is not None and ct_l not in (ctrl.ControlTypeName or "").lower():
                    ok = False
                if ok and name_l is not None and name_l not in (ctrl.Name or "").lower():
                    ok = False
                if ok and aid_l is not None and aid_l != (ctrl.AutomationId or "").lower():
                    ok = False

                if ok:
                    if len(matches) == index:
                        return ctrl
                    matches.append(ctrl)
            except Exception:
                continue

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
    element_index: int | None = None,
    fallback_click: bool = True,
) -> dict[str, Any]:
    """Trigger an element via UI Automation patterns (by filter or cached element_index), falling back to click."""
    if element_index is not None:
        if hwnd is None:
            raise ValueError("hwnd is required when invoking by element_index")
        return uia_invoke_by_index(hwnd=hwnd, element_index=element_index, fallback_click=fallback_click)
    ensure_dpi_aware()
    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        ctrl = _locate_control(hwnd, name, control_type, automation_id, index)
        info = _serialize_control(ctrl)
        return _invoke_control_native_or_click(ctrl, info, fallback_click=fallback_click)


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
_ELEMENT_WINDOW_RECT: dict[int, tuple[int, int, int, int]] = {}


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
            seen_pos: set[tuple[str, str, int, int]] = set()
            has_bounds = r > l and b > t
            queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
            visited = 0
            tree_deadline = time.perf_counter() + 2.5
            timed_out = False

            while queue and len(cached) < max_nodes and visited < 1200:
                ctrl, depth = queue.popleft()
                visited += 1
                if visited % 20 == 0:
                    check_abort()
                    if time.perf_counter() >= tree_deadline:
                        timed_out = True
                        break
                try:
                    ctype = ctrl.ControlTypeName or ""
                    is_inter = ctype in INTERACTIVE_CONTROL_TYPES
                    name = (ctrl.Name or "").strip()
                except Exception:
                    continue

                if depth > 0 and (not interactive_only or is_inter or name):
                    try:
                        info = _serialize_control(
                            ctrl, ctype=ctype, name=name, check_button_toggle=False
                        )
                    except Exception:
                        info = {}
                    center = info.get("center")
                    if center and (is_inter or name or "value" in info):
                        cx, cy = int(center["x"]), int(center["y"])
                        aid = (info.get("automation_id") or "").strip()
                        in_bounds = not has_bounds or (l - 12 <= cx <= r + 12 and t - 12 <= cy <= b + 12)
                        noisy_empty = interactive_only and not name and "value" not in info and not aid and ctype in {
                            "CustomControl",
                            "ButtonControl",
                        }
                        dedup_key = (ctype, name, cx // 6, cy // 6)
                        if in_bounds and not noisy_empty and dedup_key not in seen_pos:
                            seen_pos.add(dedup_key)
                            idx = len(cached)
                            cached.append(info)
                            val_part = f" val={info['value']!r}" if "value" in info else ""
                            lines.append(f"[{idx}] {ctype} {name!r}{val_part} @ {cx},{cy}")

                if depth < max_depth:
                    try:
                        for child in ctrl.GetChildren():
                            queue.append((child, depth + 1))
                    except Exception:
                        continue

            _ELEMENT_CACHE[target_hwnd] = cached
            _ELEMENT_WINDOW_RECT[target_hwnd] = (l, t, r, b)
            state["element_count"] = len(cached)
            state["elements_compact"] = lines
            if timed_out:
                state["truncated_by_timeout"] = True

    if include_ocr and target_hwnd:
        from .ocr import ocr_screen

        ocr_res = ocr_screen(hwnd=target_hwnd, compact=True)
        state["ocr_lines"] = ocr_res.get("lines_compact", [])
        state["ocr_elapsed_ms"] = ocr_res.get("elapsed_ms")

    return state


def _snapshot_element(hwnd: int, element_index: int) -> dict[str, Any]:
    elements = _ELEMENT_CACHE.get(int(hwnd))
    if not elements:
        raise LookupError(f"No cached UI elements for hwnd={hwnd}; call desktop_ui(mode='state') first")
    if element_index < 0 or element_index >= len(elements):
        raise IndexError(f"element_index={element_index} out of range 0..{len(elements) - 1}")
    return elements[element_index]


def get_cached_element(hwnd: int, element_index: int) -> dict[str, Any]:
    """Element `[element_index]` of the latest snapshot, with its position brought up to date."""
    info = _snapshot_element(hwnd, element_index)
    saved = _ELEMENT_WINDOW_RECT.get(int(hwnd))
    if saved is None:
        return info
    try:
        now = get_window_rect(hwnd)
    except OSError:
        return info
    if now == saved:
        return info
    same_size = (now[2] - now[0], now[3] - now[1]) == (saved[2] - saved[0], saved[3] - saved[1])
    if same_size and "center" in info:
        dx, dy = now[0] - saved[0], now[1] - saved[1]
        return {**info, "center": {"x": info["center"]["x"] + dx, "y": info["center"]["y"] + dy}}
    with auto.UIAutomationInitializerInThread():  # resized: the layout may have reflowed
        fresh = _serialize_control(_find_live_control_for_cached(hwnd, info))
    if "center" not in fresh:
        raise LookupError(f"Element {element_index} is no longer visible; take a new snapshot")
    return fresh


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
    check_point_allowed(center["x"], center["y"])
    res = mouse_click(x=center["x"], y=center["y"], button=button, clicks=clicks)
    return {"element_index": element_index, "name": info["name"], **res}


def set_value_by_index(hwnd: int, element_index: int, value: str) -> dict[str, Any]:
    """Focus a cached editable element by index, select all, and type replacement text."""
    from .input_ctrl import mouse_click, press_hotkey, type_text

    info = get_cached_element(hwnd, element_index)
    center = info["center"]
    ensure_focus(hwnd)
    check_point_allowed(center["x"], center["y"])
    mouse_click(x=center["x"], y=center["y"], button="left", clicks=1)
    press_hotkey(["ctrl", "a"])
    typed = type_text(value)
    return {"element_index": element_index, "name": info["name"], **typed}


def _find_live_control_for_cached(hwnd: int, info: dict[str, Any], max_depth: int = 8) -> auto.Control:
    """Locate the live UIA control matching cached metadata from `get_window_state`."""
    root = _get_root_control(hwnd)
    target_aid = info.get("automation_id") or ""
    target_type = info.get("control_type") or ""
    target_name = info.get("name") or ""
    target_center = info.get("center") or {}
    tx, ty = target_center.get("x"), target_center.get("y")

    queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
    visited = 0
    best_ctrl: auto.Control | None = None
    deadline = time.perf_counter() + 4.0
    while queue and visited < 1500:
        ctrl, depth = queue.popleft()
        visited += 1
        if visited % 20 == 0:
            check_abort()
            if time.perf_counter() >= deadline:
                break
        if depth > 0:
            try:
                if (ctrl.ControlTypeName or "") == target_type and (ctrl.Name or "").strip() == target_name.strip():
                    if target_aid and (ctrl.AutomationId or "") == target_aid:
                        return ctrl
                    rect = ctrl.BoundingRectangle
                    cx = (int(rect.left) + int(rect.right)) // 2
                    cy = (int(rect.top) + int(rect.bottom)) // 2
                    if tx is not None and abs(cx - int(tx)) <= 6 and abs(cy - int(ty)) <= 6:
                        return ctrl
                    if best_ctrl is None:
                        best_ctrl = ctrl
            except Exception:
                continue
        if depth < max_depth:
            try:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue
    if best_ctrl is not None:
        return best_ctrl
    raise LookupError(f"Live control not found for cached element {target_type} {target_name!r}")


def _invoke_control_native_or_click(ctrl: auto.Control, info: dict[str, Any], fallback_click: bool = True) -> dict[str, Any]:
    for pat_name, getter_name, method in (
        ("InvokePattern", "GetInvokePattern", "Invoke"),
        ("TogglePattern", "GetTogglePattern", "Toggle"),
        ("SelectionItemPattern", "GetSelectionItemPattern", "Select"),
        ("ExpandCollapsePattern", "GetExpandCollapsePattern", "Expand"),
    ):
        try:
            getter = getattr(ctrl, getter_name, None)
            pat = getter() if getter is not None else None
            if pat is not None:
                getattr(pat, method)()
                return {**info, "invoked_via": pat_name}
        except Exception:
            continue

    center = info.get("center")
    if fallback_click and center:
        from .input_ctrl import mouse_click

        check_point_allowed(center["x"], center["y"])
        mouse_click(x=center["x"], y=center["y"], button="left", clicks=1)
        return {**info, "invoked_via": "mouse_click_fallback"}
    raise RuntimeError(f"Element {info['control_type']} ({info['name']!r}) has no supported invoke pattern")


def uia_invoke_by_index(
    hwnd: int,
    element_index: int,
    fallback_click: bool = True,
) -> dict[str, Any]:
    """Invoke/toggle/select cached element `[element_index]` natively via UIA, falling back to click."""
    ensure_dpi_aware()
    info = _snapshot_element(hwnd, element_index)
    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        ctrl = _find_live_control_for_cached(hwnd, info)
        out = _invoke_control_native_or_click(ctrl, _serialize_control(ctrl), fallback_click=fallback_click)
        out["element_index"] = element_index
        return out


def uia_read_control(
    hwnd: int | None = None,
    element_index: int | None = None,
    name: str | None = None,
    control_type: str | None = None,
    automation_id: str | None = None,
    index: int = 0,
    max_children: int = 40,
) -> dict[str, Any]:
    """Read detailed control state (value, toggle, selection, grid rows, immediate children) without clicking."""
    ensure_dpi_aware()
    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        if element_index is not None:
            if hwnd is None:
                raise ValueError("hwnd is required when reading by element_index")
            ctrl = _find_live_control_for_cached(hwnd, _snapshot_element(hwnd, element_index))
        else:
            ctrl = _locate_control(hwnd, name, control_type, automation_id, index)

        info = _serialize_control(ctrl)
        try:
            grid = ctrl.GetGridPattern()
            if grid is not None:
                info["grid"] = {"rows": int(grid.RowCount), "columns": int(grid.ColumnCount)}
        except Exception:
            pass

        children_summary: list[str] = []
        try:
            for ch in list(ctrl.GetChildren())[: max(1, min(int(max_children), 100))]:
                c_name = (ch.Name or "").strip()
                c_type = ch.ControlTypeName or ""
                if c_name or c_type in INTERACTIVE_CONTROL_TYPES:
                    children_summary.append(f"{c_type} {c_name!r}")
        except Exception:
            pass
        if children_summary:
            info["children_summary"] = children_summary
        return info


def uia_scroll_control(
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
    """Scroll a UIA ScrollPattern container or bring an item into view via ScrollItemPattern."""
    ensure_dpi_aware()
    with auto.UIAutomationInitializerInThread():
        auto.SetGlobalSearchTimeout(1.0)
        if element_index is not None:
            if hwnd is None:
                raise ValueError("hwnd is required when scrolling by element_index")
            ctrl = _find_live_control_for_cached(hwnd, _snapshot_element(hwnd, element_index))
        elif any([name, control_type, automation_id]):
            ctrl = _locate_control(hwnd, name, control_type, automation_id, index)
        else:
            ctrl = _get_root_control(hwnd)

        info = _serialize_control(ctrl)
        if scroll_into_view:
            item_pat = ctrl.GetScrollItemPattern()
            if item_pat is None:
                raise RuntimeError(f"Element {info['control_type']} ({info['name']!r}) does not support ScrollItemPattern")
            item_pat.ScrollIntoView()
            return {"scrolled_into_view": True, "element": info}

        scroll_pat = ctrl.GetScrollPattern()
        if scroll_pat is None:
            raise RuntimeError(f"Element {info['control_type']} ({info['name']!r}) does not support ScrollPattern")

        large = amount.lower().strip() != "small"
        no_amt = auto.ScrollAmount.NoAmount
        dec = auto.ScrollAmount.LargeDecrement if large else auto.ScrollAmount.SmallDecrement
        inc = auto.ScrollAmount.LargeIncrement if large else auto.ScrollAmount.SmallIncrement
        dir_map = {
            "up": (no_amt, dec),
            "down": (no_amt, inc),
            "left": (dec, no_amt),
            "right": (inc, no_amt),
        }
        d = direction.lower().strip()
        if d not in dir_map:
            raise ValueError("direction must be 'up', 'down', 'left', or 'right'")
        h_amt, v_amt = dir_map[d]
        steps = max(1, min(int(count), 20))
        for _ in range(steps):
            scroll_pat.Scroll(h_amt, v_amt)
        return {
            "scrolled": True,
            "direction": d,
            "amount": "large" if large else "small",
            "count": steps,
            "horizontal_percent": round(float(scroll_pat.HorizontalScrollPercent), 2),
            "vertical_percent": round(float(scroll_pat.VerticalScrollPercent), 2),
        }


def list_child_dialogs(
    hwnd: int | None = None,
    pid: int | None = None,
    title_contains: str | None = None,
    class_name: str | None = None,
) -> list[dict[str, Any]]:
    """Find visible modal/owned dialogs belonging to a parent `hwnd` or `pid` (or visible #32770 dialogs if both are omitted)."""
    target_pid = int(pid) if pid is not None else (get_window_pid(hwnd) if hwnd is not None else 0)
    unscoped = hwnd is None and pid is None
    needle = title_contains.lower().strip() if title_contains else None
    dialogs: list[dict[str, Any]] = []
    for win in list_windows(only_visible=True, include_untitled=False):
        w_hwnd = int(win["hwnd"])
        if hwnd is not None and w_hwnd == int(hwnd):
            continue
        owner = int(user32.GetWindow(wintypes.HWND(w_hwnd), GW_OWNER) or 0)
        cls = win.get("class_name")
        if class_name is not None and cls != class_name:
            continue
        if unscoped:
            proc = (win.get("process") or "").lower()
            if proc in _IGNORED_AUTO_TARGET_PROCS or cls in _IGNORED_AUTO_TARGET_CLASSES:
                continue
            if class_name is None and cls != "#32770":
                continue
        else:
            same_owner = hwnd is not None and owner == int(hwnd)
            same_pid = target_pid > 0 and int(win["pid"]) == target_pid
            is_dialog_cls = cls == "#32770" or same_owner
            if not (same_owner or (same_pid and is_dialog_cls)):
                continue
        if needle and needle not in win["title"].lower():
            continue
        dialogs.append({**win, "owner_hwnd": owner})
    # Prioritize standard #32770 file/modal dialogs over generic owned windows
    dialogs.sort(key=lambda d: (0 if d.get("class_name") == "#32770" else 1))
    return dialogs


def wait_dialog(
    hwnd: int | None = None,
    pid: int | None = None,
    title_contains: str | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 100,
    class_name: str | None = None,
) -> dict[str, Any]:
    """Poll until a child/owned dialog appears for `hwnd` or `pid` (pass timeout_ms=0 to list immediately)."""
    start = time.perf_counter()
    if timeout_ms <= 0:
        found = list_child_dialogs(
            hwnd=hwnd, pid=pid, title_contains=title_contains, class_name=class_name
        )
        return {"found": bool(found), "dialogs": found, "elapsed_ms": 0}

    deadline = start + max(0.05, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.04, min(poll_ms, 1000) / 1000.0)
    while True:
        found = list_child_dialogs(
            hwnd=hwnd, pid=pid, title_contains=title_contains, class_name=class_name
        )
        if found:
            return {"found": True, "dialogs": found, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        if time.perf_counter() >= deadline:
            return {"found": False, "dialogs": [], "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        interruptible_sleep(poll_s)


_FILENAME_IDS = {"1148", "1001", "1152"}  # open, save, folder picker
_FILENAME_LABELS = ("имя файла", "имя папки", "папка:", "file name", "filename", "folder name", "folder:")


def _find_filename_field(dialog_hwnd: int) -> dict[str, Any] | None:
    edits = find_ui_elements(hwnd=dialog_hwnd, control_type="EditControl", max_depth=6, max_results=20)
    by_id = next((e for e in edits if str(e.get("automation_id")) in _FILENAME_IDS), None)
    if by_id is not None:
        return by_id
    return next(
        (e for e in edits if any(k in (e.get("name") or "").lower() for k in _FILENAME_LABELS)), None
    )


def handle_file_dialog(
    path: str,
    hwnd: int | None = None,
    submit: bool = True,
    timeout_ms: int = 4000,
) -> dict[str, Any]:
    """Fill a native Windows #32770 Open/Save file dialog's filename box and optionally confirm it.

    Only dialogs belonging to `hwnd` are considered, and only ones that have a file-name
    field, so a confirmation box can never receive the path and Enter.
    """
    from pathlib import Path
    from .input_ctrl import mouse_click, press_hotkey, type_text

    if not path.strip():
        raise ValueError("path must not be empty")
    target_path = str(Path(path).expanduser())

    deadline = time.perf_counter() + max(0.1, min(timeout_ms, 20000) / 1000.0)
    dlg_hwnd: int | None = None
    field: dict[str, Any] | None = None
    while True:
        check_abort()
        if hwnd is not None and get_window_class(hwnd) == "#32770":
            candidates = [int(hwnd)]
        else:
            found = wait_dialog(hwnd=hwnd, class_name="#32770", timeout_ms=0)
            candidates = [int(d["hwnd"]) for d in found["dialogs"]]
        for candidate in candidates:
            field = _find_filename_field(candidate)
            if field is not None and "center" in field:
                dlg_hwnd = candidate
                break
        if dlg_hwnd is not None or time.perf_counter() >= deadline:
            break
        interruptible_sleep(0.06)

    if dlg_hwnd is None or field is None:
        raise LookupError(
            "No Open/Save file dialog with a file-name field was found"
            + (f" for hwnd={hwnd}" if hwnd is not None else "")
        )

    check_window_allowed(dlg_hwnd)
    ensure_focus(dlg_hwnd)
    center = field["center"]
    check_point_allowed(center["x"], center["y"])
    mouse_click(x=center["x"], y=center["y"], button="left", clicks=1)
    press_hotkey(["ctrl", "a"])
    type_text(target_path, press_enter=submit, paste=True)

    return {
        "handled": True,
        "dialog_hwnd": dlg_hwnd,
        "path": target_path,
        "submitted": submit,
        "method": "type_paste",
    }
