"""Windows, applications, processes, file dialogs and scroll-until helpers."""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any

from .. import apps, input_ctrl, ocr, overlay, screen, uia
from ..safety import (
    check_point_allowed,
    check_process_allowed,
    check_window_allowed,
    check_window_process,
    get_safety_policy,
    process_rules_active,
)
from ..winapi import (
    get_process_name,
    is_window_hung,
    list_processes,
    terminate_process,
)
from . import action


def _guard_window(p: dict[str, Any]) -> None:
    check_window_allowed(p.get("hwnd"))


@action("list_windows")
def list_windows(
    only_visible: bool = True, title_contains: str | None = None, include_untitled: bool = False
) -> list[dict[str, Any]]:
    return uia.list_windows(
        only_visible=only_visible, title_contains=title_contains, include_untitled=include_untitled
    )


@action("focus_window", mutates=True, guard=lambda p: check_window_process(p.get("hwnd")))
def focus_window(hwnd: int, restore_if_minimized: bool = True) -> dict[str, Any]:
    result = uia.focus_window(hwnd=hwnd, restore_if_minimized=restore_if_minimized)
    if not result.get("focused"):
        raise RuntimeError(f"Could not bring window hwnd={hwnd} to the foreground")
    return result


@action("window_action", mutates=True, guard=_guard_window)
def window_action(hwnd: int, operation: str) -> dict[str, Any]:
    """`operation`: minimize, maximize, restore or close (`action` names the batch step itself)."""
    return uia.window_action(hwnd=hwnd, action=operation)


def _guard_arrange(p: dict[str, Any]) -> None:
    if p.get("target_hwnd") is not None:
        check_window_process(p["target_hwnd"])


@action("arrange_workspace", mutates=True, guard=_guard_arrange)
def arrange_workspace(
    target_hwnd: int | None = None,
    chat_side: str = "left",
    chat_ratio: float = 0.30,
    keep_chat_topmost: bool = False,
    chat_monitor_id: int | None = None,
    target_monitor_id: int | None = None,
) -> dict[str, Any]:
    return uia.arrange_workspace(
        target_hwnd=target_hwnd,
        chat_side=chat_side,
        chat_ratio=chat_ratio,
        keep_chat_topmost=keep_chat_topmost,
        chat_monitor_id=chat_monitor_id,
        target_monitor_id=target_monitor_id,
    )


@action("set_topmost", mutates=True, guard=lambda p: check_window_process(p.get("hwnd")))
def set_topmost(hwnd: int | None = None, enabled: bool = True) -> dict[str, Any]:
    return uia.set_topmost(hwnd=hwnd, enabled=enabled)


@action("restore_layout", mutates=True)
def restore_layout() -> dict[str, Any]:
    return uia.restore_layout()


@action("list_apps")
def list_apps(query: str | None = None, running_only: bool = True, limit: int = 30) -> dict[str, Any]:
    found = apps.list_apps(query=query, running_only=running_only)
    shown: list[dict[str, Any]] = []
    for app in found[: max(1, min(limit, 200))]:
        item: dict[str, Any] = {"id": app["id"], "name": app["name"]}
        if app["windows"]:
            item["windows"] = [{"hwnd": w["hwnd"], "title": w["title"]} for w in app["windows"][:5]]
        elif app.get("path"):
            item["path"] = app["path"]
        shown.append(item)
    return {"total": len(found), "shown": len(shown), "apps": shown}


@action("launch_app", mutates=True, guard=lambda p: apps.check_launch_allowed(p["app"]))
def launch_app(app: str, args: str | None = None) -> dict[str, Any]:
    return apps.launch_app(app=app, args=args)


@action("open_url", mutates=True, guard=lambda p: apps.validate_url(p["url"]))
def open_url(url: str, app: str = "chrome") -> dict[str, Any]:
    return apps.open_url(url=url, app=app)


# --- ensure_window -----------------------------------------------------------------------


def _windows_of_app(app: str) -> list[dict[str, Any]]:
    stem = Path(app.strip().strip('"')).stem.lower()
    windows = uia.list_windows(only_visible=True)
    own = [w for w in windows if Path(w.get("process") or "").stem.lower() == stem]
    if own:
        return own
    for item in apps.list_apps(query=app, running_only=True):
        if item.get("windows"):
            hwnd = item["windows"][0]["hwnd"]
            return [w for w in windows if w["hwnd"] == hwnd]
    return []


def _browser_windows() -> list[dict[str, Any]]:
    return [
        w
        for w in uia.list_windows(only_visible=True)
        if (w.get("process") or "").lower() in screen.BROWSER_PROCESSES
    ]


@action("ensure_window", mutates=True)
def ensure_window(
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
) -> dict[str, Any]:
    """Find or open a window. A window matching `title_contains` is reused, nothing is opened."""
    if not any([app, url, title_contains]):
        raise ValueError("Provide at least one of app, url, or title_contains")

    found: list[dict[str, Any]] = []
    if title_contains:
        found = uia.list_windows(only_visible=True, title_contains=title_contains)
    elif app and not url:
        found = _windows_of_app(app)

    launched = False
    unconfirmed = False
    launch_info: dict[str, Any] | None = None
    if not found:
        titles_before: dict[int, str] = {}
        if url:
            titles_before = {w["hwnd"]: w["title"] for w in _browser_windows()}
            launch_info = apps.open_url(url=url, app=app or "chrome")
            launched = True
        elif app:
            launch_info = apps.launch_app(app=app, args=args)
            launched = True

        deadline = time.perf_counter() + max(0.2, min(timeout_ms, 20000) / 1000.0)
        while time.perf_counter() < deadline:
            overlay.check_abort()
            if title_contains:
                found = uia.list_windows(only_visible=True, title_contains=title_contains)
            elif url:  # a new browser window, or one whose title changed (new tab)
                found = [w for w in _browser_windows() if titles_before.get(w["hwnd"]) != w["title"]]
            elif app:
                found = _windows_of_app(app)
            if found:
                break
            overlay.interruptible_sleep(0.1)

        if not found and url:
            browsers = _browser_windows()
            found = sorted(browsers, key=lambda w: not w.get("is_foreground"))
            unconfirmed = bool(found)

    if not found:
        raise LookupError(f"Window not found after ensure_window (app={app!r}, title={title_contains!r})")

    target_hwnd = int(found[0]["hwnd"])
    check_window_process(target_hwnd)
    res: dict[str, Any] = {
        "hwnd": target_hwnd,
        "title": found[0].get("title", ""),
        "process": found[0].get("process", ""),
        "launched": launched,
    }
    if unconfirmed:
        res["page_loaded_unconfirmed"] = True
    if launch_info:
        res["launch_info"] = launch_info

    if arrange:
        res["arrange"] = uia.arrange_workspace(
            target_hwnd=target_hwnd,
            chat_side=chat_side,
            chat_ratio=chat_ratio,
            chat_monitor_id=chat_monitor_id,
            target_monitor_id=target_monitor_id,
        )
    else:
        res["focus"] = uia.focus_window(target_hwnd)

    if include_state:
        res["state"] = uia.get_window_state(hwnd=target_hwnd, include_tree=True, include_ocr=False)
    return res


# --- file dialog and scroll-until --------------------------------------------------------


@action("handle_file_dialog", mutates=True)
def handle_file_dialog(
    path: str, hwnd: int | None = None, submit: bool = True, timeout_ms: int = 4000
) -> dict[str, Any]:
    return uia.handle_file_dialog(path=path, hwnd=hwnd, submit=submit, timeout_ms=timeout_ms)


def _click_found(result: dict[str, Any], click: bool) -> dict[str, Any]:
    if click and result.get("found"):
        check_point_allowed(result["x"], result["y"])
        result.update(input_ctrl.mouse_click(x=result["x"], y=result["y"]))
    return result


@action("scroll_until_text", mutates=True)
def scroll_until_text(
    text: str,
    x: int | None = None,
    y: int | None = None,
    clicks_per_step: int = -5,
    max_scrolls: int = 10,
    settle_ms: int = 180,
    horizontal: bool = False,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    match_case: bool = False,
    capture_occluded: bool = False,
    click: bool = False,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    check_window_allowed(hwnd) if hwnd is not None else check_window_process(None)
    check_point_allowed(x, y)
    result = ocr.scroll_until_text(
        text=text,
        x=x,
        y=y,
        clicks_per_step=clicks_per_step,
        max_scrolls=max_scrolls,
        settle_ms=settle_ms,
        horizontal=horizontal,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        language=language,
        match_case=match_case,
        capture_occluded=capture_occluded,
        click=False,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    return _click_found(result, click)


@action("scroll_until_image", mutates=True)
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
    check_window_allowed(hwnd) if hwnd is not None else check_window_process(None)
    check_point_allowed(x, y)
    result = screen.scroll_until_image(
        template_path=template_path,
        x=x,
        y=y,
        clicks_per_step=clicks_per_step,
        max_scrolls=max_scrolls,
        settle_ms=settle_ms,
        horizontal=horizontal,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        threshold=threshold,
        grayscale=grayscale,
        capture_occluded=capture_occluded,
        click=False,
        offset_x=offset_x,
        offset_y=offset_y,
    )
    return _click_found(result, click)


# --- processes ---------------------------------------------------------------------------


@action("process_list")
def process_list(name: str | None = None, limit: int = 40) -> dict[str, Any]:
    procs = list_processes(name_contains=name)
    shown = [{"pid": p["pid"], "name": p["name"]} for p in procs[: max(1, min(limit, 500))]]
    return {"count": len(procs), "processes": shown}


@action("process_is_hung")
def process_is_hung(hwnd: int) -> dict[str, Any]:
    check_window_process(hwnd)
    return {"hwnd": hwnd, "is_hung": is_window_hung(hwnd)}


def _guard_kill(p: dict[str, Any]) -> None:
    pid, name = p.get("pid"), p.get("name")
    if pid is None and not name:
        raise ValueError("Provide either pid or name to terminate a process")
    target = get_process_name(int(pid)) if pid is not None else str(name)
    if process_rules_active():
        check_process_allowed(target)
    if get_safety_policy()["protect_chat"]:
        chat = uia.find_antigravity_window()
        chat_pid = chat.get("pid") if chat else None
        if target.lower().startswith("antigravity") or (pid is not None and int(pid) == chat_pid):
            raise PermissionError("The chat application is protected and cannot be terminated")


@action("process_kill", mutates=True, guard=_guard_kill)
def process_kill(pid: int | None = None, name: str | None = None) -> dict[str, Any]:
    return terminate_process(pid=pid, name=name)
