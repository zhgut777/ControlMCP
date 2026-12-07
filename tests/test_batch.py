"""Tests for desktop-mcp."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image as PILImage
import pytest

from desktop_mcp import input_ctrl, safety, screen, server, uia, winapi
from desktop_mcp.actions import run
from fakes import FakeMSS as _FakeMSS


def _json(content: list) -> Any:
    return json.loads(content[0].text)


def test_desktop_batch_dry_run_with_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1920, 1080))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (200, 300))

    async def _run() -> None:
        result = await server.mcp.call_tool(
            "desktop_batch",
            {
                "actions": [
                    {"action": "click", "x": 100, "y": 200},
                    {"action": "type", "text": "Alex", "press_enter": False},
                    {"action": "hotkey", "keys": ["ctrl", "a"]},
                    {"action": "wait", "ms": 100},
                ],
                "capture_after": True,
                "monitor_id": 1,
                "grid": True,
                "max_width": 800,
            },
        )
        blocks = getattr(result, "content", result)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        assert len(blocks) == 2
        payload = json.loads(blocks[0].text)
        assert payload["steps_executed"] == 4
        assert payload["capture"]["output_width"] == 800
        assert blocks[1].type == "image"
        assert blocks[1].mime_type == "image/jpeg"

    asyncio.run(_run())


def test_batch_new_actions_and_paste_typing(monkeypatch: pytest.MonkeyPatch) -> None:

    pasted: list[str] = []
    hotkeys: list[list[str]] = []
    restored: list[dict] = []
    monkeypatch.setattr(input_ctrl, "set_clipboard_text", lambda text: pasted.append(text))
    monkeypatch.setattr(input_ctrl, "snapshot_clipboard", lambda: {13: b"old"})
    monkeypatch.setattr(input_ctrl, "restore_clipboard", restored.append)
    monkeypatch.setattr(input_ctrl, "press_hotkey", lambda keys: hotkeys.append(keys) or keys)

    res_paste = input_ctrl.type_text("_PLINE 0,0,0", press_enter=True, paste=True)
    assert res_paste["pasted"] is True
    assert pasted == ["_PLINE 0,0,0"]
    assert hotkeys == [["ctrl", "v"], ["enter"]]
    assert restored == [{13: b"old"}]

    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")

    async def _run() -> None:
        result = await server.mcp.call_tool(
            "desktop_batch",
            {
                "actions": [
                    {"action": "launch_app", "app": "AutoCAD"},
                    {"action": "window_state", "hwnd": 100},
                    {"action": "wait_text", "text": "Model", "hwnd": 100},
                    {"action": "click_text", "text": "Create", "hwnd": 100},
                    {"action": "uia_set_by_index", "hwnd": 100, "element_index": 0, "value": "abc"},
                    {"action": "type", "text": "hello", "paste": True},
                ]
            },
        )
        blocks = getattr(result, "content", result)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        payload = json.loads(blocks[0].text)
        assert payload["steps_executed"] == 6
        assert [r["action"] for r in payload["results"]] == [
            "launch_app",
            "window_state",
            "wait_text",
            "click_text",
            "uia_set_by_index",
            "type",
        ]
        assert all("elapsed_ms" in r for r in payload["results"])

    asyncio.run(_run())


def test_batch_vars_offsets_wait_content_scroll_dialog_and_macros(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from PIL import ImageDraw
    from desktop_mcp import ocr

    # 1. Batch step variables ($last_x + N, save_as, $last_hwnd) & offset_x/y
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "0")
    monkeypatch.setattr(uia, "focus_window", lambda hwnd, restore_if_minimized=True: {"hwnd": hwnd, "focused": True})
    monkeypatch.setattr(
        uia,
        "list_windows",
        lambda only_visible=True, title_contains=None, **_kw: (
            [{"hwnd": 777, "title": "TargetApp", "process": "app.exe", "width": 800, "height": 600}]
            if title_contains == "TargetApp"
            else []
        ),
    )
    monkeypatch.setattr(
        ocr,
        "find_text_center",
        lambda text, **_kw: {"text": text, "x": 500, "y": 300, "elapsed_ms": 5.0},
    )
    clicks: list[tuple[int | None, int | None]] = []
    monkeypatch.setattr(
        input_ctrl,
        "mouse_click",
        lambda x=None, y=None, button="left", clicks_cnt=1, **_kw: clicks.append((x, y))
        or {"x": x, "y": y, "button": button},
    )

    async def _run_vars() -> None:
        result = await server.mcp.call_tool(
            "desktop_batch",
            {
                "actions": [
                    {"action": "wait_window", "title_contains": "TargetApp", "save_as": "win"},
                    {"action": "click_text", "hwnd": "$win.windows[0].hwnd", "text": "Amount", "offset_x": 150, "offset_y": 10},
                    {"action": "click", "hwnd": "$last_hwnd", "x": "$last_x + 40", "y": "$last_y - 5"},
                ]
            },
        )
        blocks = getattr(result, "content", result)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        payload = json.loads(blocks[0].text)
        assert payload["steps_executed"] == 3
        assert clicks == [(650, 310), (690, 305)]

    asyncio.run(_run_vars())

    # 2. wait_content_ready skips blank frame until real content appears
    blank = PILImage.new("RGB", (200, 120), (255, 255, 255))
    chart = PILImage.new("RGB", (200, 120), (255, 255, 255))
    cd = ImageDraw.Draw(chart)
    cd.rectangle((20, 20, 180, 100), fill=(10, 100, 200))
    frames = [blank, chart, chart, chart]
    monkeypatch.setattr(
        screen,
        "grab_window_or_screen",
        lambda **_kw: (frames.pop(0) if len(frames) > 1 else frames[0], 0, 0, "mss"),
    )
    ready = screen.wait_content_ready(timeout_ms=1500, stable_ms=80, poll_ms=30, min_std=8.0)
    assert ready["ready"] is True and ready["std_dev"] >= 8.0

    # 3. scroll_until_text scrolls cleanly until found & clicks with offset
    scroll_calls = {"n": 0}
    monkeypatch.setattr(input_ctrl, "mouse_scroll", lambda **_kw: scroll_calls.__setitem__("n", scroll_calls["n"] + 1) or {})

    def _find_after_two(text: str, **_kw):
        if scroll_calls["n"] < 2:
            raise LookupError("not visible yet")
        return {"text": text, "x": 400, "y": 500, "elapsed_ms": 4.0}

    monkeypatch.setattr(ocr, "find_text_center", _find_after_two)
    sres = run("scroll_until_text", text="Target", max_scrolls=4, settle_ms=50, click=True, offset_x=25)
    assert sres["found"] is True and sres["scrolls_done"] == 2
    assert clicks[-1] == (425, 500)

    # 4. Dual-monitor arrange_workspace
    moved: list[tuple[int, int, int, int, int]] = []
    monkeypatch.setattr(
        uia,
        "get_monitor_work_area",
        lambda monitor_id=None, hwnd=None: (0, 0, 1920, 1040) if monitor_id == 1 else (1920, 0, 3840, 1040),
    )
    monkeypatch.setattr(uia, "find_antigravity_window", lambda: {"hwnd": 111, "process": "Antigravity.exe"})
    monkeypatch.setattr(uia.user32, "IsWindow", lambda _h: 1)
    monkeypatch.setattr(uia, "_save_window_state", lambda _h: None)
    monkeypatch.setattr(uia, "get_window_title", lambda _h: "TargetApp")
    monkeypatch.setattr(
        uia,
        "move_resize_window",
        lambda hwnd, x, y, w, h, topmost=None, activate=False: moved.append((hwnd, x, y, w, h)),
    )
    arr = uia.arrange_workspace(target_hwnd=222, chat_monitor_id=1, target_monitor_id=2)
    assert arr["chat_window"]["rect"] == {"left": 0, "top": 0, "width": 1920, "height": 1040}
    assert arr["target_window"]["rect"] == {"left": 1920, "top": 0, "width": 1920, "height": 1040}
    assert moved == [(111, 0, 0, 1920, 1040), (222, 1920, 0, 1920, 1040)]

    # 5. Macro save / list / run (dry-run) / delete
    macro_file = tmp_path / "macros.json"
    monkeypatch.setenv("DESKTOP_MCP_MACROS_FILE", str(macro_file))
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    saved = _json(server.desktop_macro(
        action="save",
        name="open_doc",
        actions=[{"action": "wait", "ms": "${delay}"}],
        description="Wait macro",
    ))
    assert saved["saved"] is True
    assert any(m["name"] == "open_doc" for m in _json(server.desktop_macro(action="list"))["macros"])
    run_blocks = server.desktop_macro(action="run", name="open_doc", params={"delay": 120})
    run_payload = json.loads(run_blocks[0].text)
    assert run_payload["results"][0]["result"]["waited_ms"] == 120
    assert _json(server.desktop_macro(action="delete", name="open_doc"))["deleted"] is True


def test_log_audit_fixes_dialogs_batch_aliases_regions_errors_and_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time
    from desktop_mcp import ocr

    # 1. Key normalization ('page_up', 'arrow_down', 'caps_lock') & clicks up to 50
    assert input_ctrl.resolve_vk("page_up") == 0x21
    assert input_ctrl.resolve_vk("page-down") == 0x22
    assert input_ctrl.resolve_vk("arrow_up") == 0x26
    assert input_ctrl.resolve_vk("caps_lock") == 0x14
    sent: list[int] = []
    monkeypatch.setattr(input_ctrl, "_send_inputs", lambda items: sent.append(len(items)))
    monkeypatch.setattr(input_ctrl, "mouse_move", lambda x, y: (x, y))
    monkeypatch.setattr(input_ctrl, "get_cursor_pos", lambda: (500, 500))
    multi = input_ctrl.mouse_click(x=500, y=500, clicks=10, interval_ms=0)
    assert multi["clicks"] == 10 and len(sent) == 10

    # 2. Unscoped list_child_dialogs / wait_dialog ignores owned background widgets and finds #32770 immediately
    monkeypatch.setattr(
        uia,
        "list_windows",
        lambda **_kw: [
            {"hwnd": 100, "pid": 1, "title": "Main", "process": "app.exe", "class_name": "MainCls"},
            {"hwnd": 200, "pid": 2, "title": "IP-виджет", "process": "IP-widget.exe", "class_name": "IPWidget2PlateWindow"},
            {"hwnd": 300, "pid": 1, "title": "Open File", "process": "app.exe", "class_name": "#32770"},
        ],
    )
    monkeypatch.setattr(uia.user32, "GetWindow", lambda h, _c: 100 if getattr(h, "value", h) in (200, 300) else 0)
    t0 = time.perf_counter()
    dlg = uia.wait_dialog(hwnd=None, timeout_ms=5000, poll_ms=50)
    assert (time.perf_counter() - t0) < 0.5
    assert dlg["found"] is True
    assert [d["hwnd"] for d in dlg["dialogs"]] == [300]

    # 3. desktop_batch flat region for OCR, drag/scroll aliases, 30s wait, and structured error JSON
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "0")
    captured_ocr_regions: list[dict[str, int] | None] = []
    monkeypatch.setattr(
        ocr,
        "ocr_screen",
        lambda **kw: captured_ocr_regions.append(kw.get("region"))
        or {"cache_key": 0, "line_count": 1, "lines_compact": ["[0] OK @ 2150,1150"], "elapsed_ms": 5.0},
    )
    drag_calls: list[tuple[int, int, int, int]] = []
    monkeypatch.setattr(
        input_ctrl,
        "mouse_drag",
        lambda x1, y1, x2, y2, **_kw: drag_calls.append((x1, y1, x2, y2)) or {"from": [x1, y1], "to": [x2, y2]},
    )
    scroll_calls: list[tuple[int, bool]] = []
    monkeypatch.setattr("desktop_mcp.actions.input_actions.get_cursor_pos", lambda: (500, 500))
    monkeypatch.setattr(
        input_ctrl,
        "mouse_scroll",
        lambda clicks, x=None, y=None, horizontal=False: scroll_calls.append((clicks, horizontal))
        or {"clicks": clicks, "horizontal": horizontal},
    )

    async def _run_batch_fixes() -> None:
        res = await server.mcp.call_tool(
            "desktop_batch",
            {
                "actions": [
                    {"action": "drag", "start_x": 100, "start_y": 200, "end_x": 300, "end_y": 400},
                    {"action": "scroll", "amount": 5, "direction": "down", "x": 500, "y": 500},
                    {"action": "scroll", "delta": 3, "direction": "left"},
                    {"action": "ocr", "left": 2100, "top": 1100, "width": 500, "height": 400, "compact": True},
                    {"action": "window_state", "hwnd": "$last_dialog"},  # Missing var -> structured error
                ]
            },
        )
        blocks = getattr(res, "content", res)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        payload = json.loads(blocks[0].text)
        assert payload["ok"] is False
        assert payload["aborted"] is False
        assert payload["failed_step"] == 4
        assert payload["failed_action"] == "window_state"
        assert payload["error_type"] == "KeyError"
        assert "$last_dialog" in payload["error"]
        assert payload["steps_executed"] == 4
        assert drag_calls == [(100, 200, 300, 400)]
        assert scroll_calls == [(-5, False), (-3, True)]
        assert captured_ocr_regions == [{"left": 2100, "top": 1100, "width": 500, "height": 400}]

    asyncio.run(_run_batch_fixes())

    # 4. protect_chat TTL cache avoids repeated EnumWindows calls per click
    find_calls = {"n": 0}

    def _fake_find_chat() -> dict[str, Any]:
        find_calls["n"] += 1
        return {"hwnd": 9999}

    monkeypatch.setattr(uia, "find_antigravity_window", _fake_find_chat)
    monkeypatch.setattr(winapi.user32, "IsWindow", lambda _h: 1)
    monkeypatch.setattr(winapi.user32, "IsWindowVisible", lambda _h: 1)
    monkeypatch.setattr(winapi.user32, "WindowFromPoint", lambda _pt: 1234)
    monkeypatch.setattr(winapi.user32, "GetAncestor", lambda _h, _f: 1234)
    monkeypatch.setattr(winapi, "get_window_rect", lambda _h: (0, 0, 400, 400))
    safety.clear_chat_hwnd_cache()
    try:
        safety.configure_safety_policy(protect_chat=True)
        for _ in range(5):
            safety.check_point_allowed(1000, 1000)
        assert find_calls["n"] == 1
    finally:
        safety.configure_safety_policy(clear=True)
        safety.clear_chat_hwnd_cache()

    # 5. capture_occluded=True + region crops occluded capture
    full_img = PILImage.new("RGB", (400, 300), (10, 20, 30))
    monkeypatch.setattr(screen, "_grab_window_wgc", lambda _h: (full_img, 100, 50))
    cropped_img, ox, oy, method = screen.grab_window_or_screen(
        hwnd=555,
        capture_occluded=True,
        region={"left": 150, "top": 80, "width": 100, "height": 60},
    )
    assert method == "wgc"
    assert (ox, oy) == (150, 80)
    assert cropped_img.size == (100, 60)

    # 6. desktop_get_logs reads filtered tail of log file
    log_path = tmp_path / "server.log"
    log_path.write_text(
        "2026-12-07 10:00:00 [INFO] ACTION ok\n"
        "2026-12-07 10:00:01 [ERROR] ERROR boom\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DESKTOP_MCP_LOG_FILE", str(log_path))
    monkeypatch.setattr(safety, "_ACTIVE_LOG_PATH", log_path)
    errs_only = _json(server.desktop_control(action="logs", lines=10, level="ERROR"))
    assert errs_only["exists"] is True
    assert errs_only["line_count"] == 1
    assert "boom" in errs_only["lines"][0]

    # 7. UIA BFS skips transient failing child nodes without crashing find_ui_elements
    class _BrokenChild:
        @property
        def ControlTypeName(self):
            raise OSError("COMError transient control gone")

    class _GoodChild:
        ControlTypeName = "ButtonControl"
        Name = "Save"
        AutomationId = "btnSave"
        ClassName = "Button"
        IsEnabled = True
        BoundingRectangle = SimpleNamespace(left=10, top=10, right=80, bottom=40)

        def GetChildren(self):
            return []

        def GetTogglePattern(self):
            return None

    class _Root:
        ControlTypeName = "WindowControl"
        Name = "Win"
        AutomationId = ""
        ClassName = "WinCls"
        IsEnabled = True
        BoundingRectangle = SimpleNamespace(left=0, top=0, right=500, bottom=500)

        def GetChildren(self):
            return [_BrokenChild(), _GoodChild()]

    class _FakeInit:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(uia.auto, "UIAutomationInitializerInThread", _FakeInit)
    monkeypatch.setattr(uia.auto, "SetGlobalSearchTimeout", lambda _t: None)
    monkeypatch.setattr(uia, "_get_root_control", lambda _h: _Root())
    found_elems = uia.find_ui_elements(hwnd=1, control_type="Button", name="Save")
    assert len(found_elems) == 1 and found_elems[0]["name"] == "Save"

    # 8. content_only & exclude_top_px trim browser chrome (DPI-scaled) and custom top offsets
    monkeypatch.setattr(
        screen,
        "get_window_capture_region",
        lambda _h: {"left": 936, "top": 0, "width": 2184, "height": 1996},
    )
    monkeypatch.setattr(screen, "_get_monitor_dpi_scale", lambda _x, _y: 2.0)
    monkeypatch.setattr(screen, "get_window_pid", lambda _h: 42)
    monkeypatch.setattr(screen, "get_process_name", lambda _pid: "chrome.exe")
    chrome_body = screen.resolve_content_region(hwnd=777, content_only=True)
    assert chrome_body == {"left": 936, "top": 210, "width": 2184, "height": 1786}

    monkeypatch.setattr(screen, "get_process_name", lambda _pid: "notepad.exe")
    app_body = screen.resolve_content_region(hwnd=777, content_only=True)
    assert app_body == {"left": 936, "top": 88, "width": 2184, "height": 1908}

    custom_trim = screen.resolve_content_region(hwnd=777, exclude_top_px=150)
    assert custom_trim == {"left": 936, "top": 150, "width": 2184, "height": 1846}

    captured_ocr_regions.clear()

    async def _run_content_only() -> None:
        res = await server.mcp.call_tool(
            "desktop_batch",
            {
                "actions": [
                    {"action": "ocr", "hwnd": 777, "content_only": True},
                    {"action": "ocr", "hwnd": 777, "exclude_top_px": 150},
                ]
            },
        )
        blocks = getattr(res, "content", res)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        payload = json.loads(blocks[0].text)
        assert payload["ok"] is True
        assert captured_ocr_regions == [app_body, custom_trim]

    asyncio.run(_run_content_only())

    # 9. OCR contrast/upscale fallback recovers faint text on colored highlight while preserving screen coords
    from PIL import ImageDraw, ImageFont

    # Blank uniform image must NOT trigger enhanced fallback
    blank = PILImage.new("RGB", (300, 80), (240, 240, 240))
    assert ocr._prepare_enhanced_ocr_image(blank) is None

    # Low-contrast text on Google-Drive-style blue highlight row
    faint = PILImage.new("RGB", (520, 70), (194, 231, 255))
    fd = ImageDraw.Draw(faint)
    try:
        ffont = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 14)
    except OSError:
        ffont = ImageFont.load_default(size=14)
    fd.text((40, 22), "GeodesicCalc 2026", fill=(135, 165, 185), font=ffont)

    res_enh = ocr.ocr_image(faint, origin_x=1000, origin_y=580, compact=True, cache_key=990)
    assert res_enh["line_count"] >= 1
    assert any("Geodesic" in ln or "2026" in ln for ln in res_enh["lines_compact"])
    # Verify mapped coordinates stay within original crop bounds (1000..1520, 580..650), not 2x shifted!
    pt_x, pt_y = ocr.get_cached_ocr_point(990, 0)
    assert 1000 <= pt_x <= 1520 and 580 <= pt_y <= 650
