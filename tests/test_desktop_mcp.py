"""Unit and stdio protocol tests for desktop-mcp."""

from __future__ import annotations

import asyncio
import ctypes
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image as PILImage
import pytest

from desktop_mcp import input_ctrl, safety, screen, server, uia, winapi


class _FakeMSS:
    """Deterministic mss.MSS mock producing a solid RGBX/BGRX frame."""

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self.width = width
        self.height = height
        self.monitors = [
            {"left": 0, "top": 0, "width": width, "height": height},
            {"left": 0, "top": 0, "width": width, "height": height},
        ]

    def __enter__(self) -> _FakeMSS:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def grab(self, box: dict[str, int]) -> SimpleNamespace:
        w = int(box["width"])
        h = int(box["height"])
        # BGRX 4 bytes per pixel
        bgra = bytes([40, 120, 200, 255]) * (w * h)
        return SimpleNamespace(size=(w, h), bgra=bgra)


def test_sendinput_struct_size_on_windows() -> None:
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(winapi.INPUT) == expected


def test_get_monitors_and_virtual_bounds() -> None:
    monitors = screen.get_monitors()
    assert len(monitors) >= 2
    assert monitors[0]["is_virtual_desktop"] is True
    assert monitors[0]["width"] > 0
    assert monitors[0]["height"] > 0

    vx, vy, vw, vh = winapi.get_virtual_screen_bounds()
    assert (vx, vy, vw, vh) == (
        monitors[0]["left"],
        monitors[0]["top"],
        monitors[0]["width"],
        monitors[0]["height"],
    )


def test_capture_screen_resize_and_save(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1920, 1080))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (100, 100))

    out_file = tmp_path / "shot.png"
    res = screen.capture_screen(
        monitor_id=1,
        max_width=640,
        image_format="png",
        show_cursor=True,
        grid=True,
        grid_step=200,
        save_path=str(out_file),
    )
    assert res.mime_type == "image/png"
    assert res.captured_width == 1920
    assert res.captured_height == 1080
    assert res.output_width == 640
    assert res.output_height == 360
    assert res.scale_x == pytest.approx(3.0)
    assert res.scale_y == pytest.approx(3.0)
    assert out_file.exists()

    with PILImage.open(io.BytesIO(res.image_bytes)) as img:
        assert img.size == (640, 360)


def test_capture_screen_invalid_region_raises() -> None:
    with pytest.raises(ValueError, match="positive"):
        screen.capture_screen(region={"left": 0, "top": 0, "width": 0, "height": 100})


def test_ui_tree_serialization_and_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRect:
        def __init__(self, l: int, t: int, r: int, b: int) -> None:
            self.left, self.top, self.right, self.bottom = l, t, r, b

    class _FakeControl:
        def __init__(self, name: str, ctype: str, children: list[_FakeControl] | None = None) -> None:
            self.Name = name
            self.ControlTypeName = ctype
            self.AutomationId = name.lower().replace(" ", "_")
            self.ClassName = "FakeClass"
            self.IsEnabled = True
            self.BoundingRectangle = _FakeRect(10, 20, 110, 60)
            self._children = children or []

        def GetChildren(self) -> list[_FakeControl]:
            return self._children

        def GetValuePattern(self) -> None:
            return None

    fake_root = _FakeControl(
        "MainWindow",
        "WindowControl",
        [
            _FakeControl("StaticLabel", "TextControl"),
            _FakeControl("Save", "ButtonControl"),
            _FakeControl("InputBox", "EditControl"),
        ],
    )
    monkeypatch.setattr(uia, "_get_root_control", lambda _hwnd: fake_root)

    tree_filtered = uia.get_ui_tree(hwnd=12345, max_depth=3, max_nodes=50, interactive_only=True)
    child_names = [c["name"] for c in tree_filtered["tree"]["children"]]
    assert child_names == ["Save", "InputBox"]
    assert tree_filtered["tree"]["children"][0]["center"] == {"x": 60, "y": 40}

    found = uia.find_ui_elements(hwnd=12345, name="sav", control_type="ButtonControl")
    assert len(found) == 1
    assert found[0]["name"] == "Save"


def test_coordinate_normalization_and_key_resolution() -> None:
    vx, vy, vw, vh = winapi.get_virtual_screen_bounds()
    nx0, ny0 = input_ctrl.to_absolute_virtual_coords(vx, vy)
    assert (nx0, ny0) == (0, 0)

    nx1, ny1 = input_ctrl.to_absolute_virtual_coords(vx + vw - 1, vy + vh - 1)
    assert nx1 == 65535 and ny1 == 65535

    assert input_ctrl.resolve_vk("ctrl") == 0x11
    assert input_ctrl.resolve_vk("enter") == 0x0D
    assert input_ctrl.resolve_vk("f5") == 0x74
    assert input_ctrl.resolve_vk("A") == ord("A")

    with pytest.raises(ValueError):
        input_ctrl.resolve_vk("definitely_not_a_key")


def test_dry_run_and_process_guardrails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    res = server.desktop_mouse_click(x=100, y=200, button="left", clicks=1)
    assert res["dry_run"] is True

    res_type = server.desktop_type_text("Привет", press_enter=True)
    assert res_type["dry_run"] is True
    assert res_type["typed_chars"] == 6

    monkeypatch.setenv("DESKTOP_MCP_BLOCKED_PROCESSES", "keepass.exe")
    with pytest.raises(PermissionError):
        safety.check_process_allowed("KeePass.exe")
    safety.check_process_allowed("notepad.exe")


def test_mcp_server_capture_tool_serialization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1600, 900))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (50, 50))

    async def _run() -> None:
        result = await server.mcp.call_tool(
            "desktop_capture_screen",
            {"monitor_id": 1, "max_width": 400, "image_format": "jpeg"},
        )
        blocks = getattr(result, "content", result)
        if isinstance(blocks, tuple):
            blocks = blocks[0]
        assert len(blocks) == 2
        assert blocks[0].type == "text"
        meta = json.loads(blocks[0].text)
        assert meta["output_width"] == 400
        assert meta["output_height"] == 225
        assert blocks[1].type == "image"
        assert blocks[1].mime_type == "image/jpeg"

    asyncio.run(_run())


def test_stdio_end_to_end_handshake_and_tools() -> None:
    async def _run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-u", "-m", "desktop_mcp"],
            env={"PYTHONIOENCODING": "utf-8", "DESKTOP_MCP_DRY_RUN": "1"},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                names = {t.name for t in tools_resp.tools}
                assert {
                    "desktop_get_monitors",
                    "desktop_capture_screen",
                    "desktop_capture_window",
                    "desktop_list_windows",
                    "desktop_focus_window",
                    "desktop_window_action",
                    "desktop_get_ui_tree",
                    "desktop_find_elements",
                    "desktop_uia_invoke",
                    "desktop_uia_set_value",
                    "desktop_get_cursor_pos",
                    "desktop_mouse_move",
                    "desktop_mouse_click",
                    "desktop_mouse_drag",
                    "desktop_mouse_scroll",
                    "desktop_type_text",
                    "desktop_press_hotkey",
                    "desktop_clipboard_get",
                    "desktop_clipboard_set",
                    "desktop_wait",
                    "desktop_wait_stable",
                    "desktop_open_url",
                    "desktop_ocr",
                    "desktop_ocr_near",
                    "desktop_find_image",
                    "desktop_get_pixel",
                    "desktop_wait_cursor_idle",
                    "desktop_list_apps",
                    "desktop_launch_app",
                    "desktop_window_state",
                    "desktop_uia_read",
                    "desktop_uia_scroll",
                    "desktop_wait_dialog",
                    "desktop_keyboard_layout",
                    "desktop_clipboard_extra",
                    "desktop_process_control",
                    "desktop_safety_policy",
                    "desktop_overlay",
                    "desktop_ensure_window",
                    "desktop_scroll_until",
                    "desktop_handle_file_dialog",
                    "desktop_macro",
                    "desktop_get_logs",
                    "desktop_arrange_workspace",
                    "desktop_set_topmost",
                    "desktop_restore_layout",
                    "desktop_batch",
                }.issubset(names)

                mon_res = await session.call_tool("desktop_get_monitors", {})
                assert not mon_res.is_error
                monitors = json.loads(mon_res.content[0].text)
                assert len(monitors) >= 2

                click_res = await session.call_tool(
                    "desktop_mouse_click", {"x": 120, "y": 240, "button": "left"}
                )
                assert not click_res.is_error
                assert json.loads(click_res.content[0].text)["dry_run"] is True

    asyncio.run(_run())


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


def test_wait_until_stable_detects_change_and_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        SimpleNamespace(size=(160, 90), bgra=bytes([0, 0, 0, 255]) * (160 * 90)),
        SimpleNamespace(size=(160, 90), bgra=bytes([50, 50, 50, 255]) * (160 * 90)),
        SimpleNamespace(size=(160, 90), bgra=bytes([50, 50, 50, 255]) * (160 * 90)),
        SimpleNamespace(size=(160, 90), bgra=bytes([50, 50, 50, 255]) * (160 * 90)),
    ]
    idx = {"i": 0}

    class _SeqMSS(_FakeMSS):
        def grab(self, box: dict[str, int]) -> SimpleNamespace:
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

    monkeypatch.setattr(screen.mss, "MSS", lambda: _SeqMSS(160, 90))
    res = screen.wait_until_stable(
        monitor_id=1, timeout_ms=2000, stable_ms=100, poll_ms=40, require_change=True
    )
    assert res["changed"] is True
    assert res["stable"] is True


def test_wait_until_stable_ignores_subthreshold_noise_and_supports_hwnd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _frame_with_noise(bg: int, noisy_pixels: int) -> SimpleNamespace:
        buf = bytearray([bg, bg, bg, 255] * (160 * 90))
        for i in range(noisy_pixels):
            buf[i * 4 : i * 4 + 3] = bytes([255, 255, 255])
        return SimpleNamespace(size=(160, 90), bgra=bytes(buf))

    # Frame 0 -> Frame 1: huge change; Frame 2..4: tiny 3-pixel clock/caret noise (< 0.4% of 14400 = 57px)
    frames = [
        _frame_with_noise(0, 0),
        _frame_with_noise(80, 0),
        _frame_with_noise(80, 3),
        _frame_with_noise(80, 1),
        _frame_with_noise(80, 4),
    ]
    idx = {"i": 0}
    seen_boxes: list[dict[str, int]] = []

    class _NoisySeqMSS(_FakeMSS):
        def grab(self, box: dict[str, int]) -> SimpleNamespace:
            seen_boxes.append(dict(box))
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

    monkeypatch.setattr(screen.mss, "MSS", lambda: _NoisySeqMSS(160, 90))
    monkeypatch.setattr(
        screen,
        "get_window_capture_region",
        lambda hwnd: {"left": 100, "top": 200, "width": 800, "height": 600},
    )
    res = screen.wait_until_stable(
        hwnd=999,
        timeout_ms=1500,
        stable_ms=100,
        poll_ms=40,
        require_change=True,
        noise_threshold=0.004,
    )
    assert res["changed"] is True
    assert res["stable"] is True
    assert all(b == {"left": 100, "top": 200, "width": 800, "height": 600} for b in seen_boxes)


def test_open_url_rejects_non_http() -> None:
    with pytest.raises(ValueError, match="http"):
        server.desktop_open_url("file:///C:/Windows/win.ini")


def test_windows_ocr_extracts_text_and_screen_coords() -> None:
    from PIL import ImageDraw, ImageFont
    from desktop_mcp import ocr

    img = PILImage.new("RGBA", (500, 140), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 36)
    except OSError:
        font = ImageFont.load_default(size=36)
    draw.text((30, 40), "Submit 2026", fill=(0, 0, 0, 255), font=font)

    res = ocr.ocr_image(img, origin_x=1000, origin_y=500, include_words=True)
    assert res["line_count"] >= 1
    assert "Submit" in res["text"]
    assert "2026" in res["text"]
    first = res["lines"][0]
    assert first["center"]["x"] > 1000
    assert first["center"]["y"] > 500
    assert "words" in first and len(first["words"]) >= 1


def test_capture_webp_grayscale_and_return_image_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1200, 800))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (100, 100))

    shot_path = tmp_path / "fast.webp"
    blocks = server.desktop_capture_screen(
        monitor_id=1,
        max_width=600,
        image_format="webp",
        grayscale=True,
        save_path=str(shot_path),
        return_image=False,
    )
    assert len(blocks) == 1
    meta = json.loads(blocks[0].text)
    assert meta["output_width"] == 600
    assert Path(meta["saved_path"]).exists()


def test_arrange_workspace_calculations_with_mocks(monkeypatch: pytest.MonkeyPatch) -> None:
    moved: list[tuple[int, int, int, int, int, bool | None]] = []

    monkeypatch.setattr(uia, "get_work_area", lambda: (0, 0, 3000, 2000))
    monkeypatch.setattr(
        uia,
        "list_windows",
        lambda **_kw: [
            {
                "hwnd": 111,
                "title": "Antigravity",
                "process": "Antigravity.exe",
                "class_name": "Chrome_WidgetWin_1",
                "width": 1200,
                "height": 900,
                "is_minimized": False,
            },
            {
                "hwnd": 222,
                "title": "Google Chrome",
                "process": "chrome.exe",
                "class_name": "Chrome_WidgetWin_1",
                "width": 1800,
                "height": 1200,
                "is_minimized": False,
            },
        ],
    )
    monkeypatch.setattr(uia.user32, "IsWindow", lambda _h: 1)
    monkeypatch.setattr(uia, "get_window_rect", lambda _h: (0, 0, 3000, 2000))
    monkeypatch.setattr(uia, "is_window_maximized", lambda _h: True)
    monkeypatch.setattr(uia, "get_window_title", lambda h: "Antigravity" if h == 111 else "Google Chrome")
    monkeypatch.setattr(
        uia,
        "move_resize_window",
        lambda hwnd, x, y, w, h, topmost=None, activate=False: moved.append((hwnd, x, y, w, h, topmost)),
    )

    uia._SAVED_LAYOUT.clear()
    res = uia.arrange_workspace(chat_side="left", chat_ratio=0.30, keep_chat_topmost=True)
    assert res["chat_window"]["rect"] == {"left": 0, "top": 0, "width": 900, "height": 2000}
    assert res["target_window"]["rect"] == {"left": 900, "top": 0, "width": 2100, "height": 2000}
    assert moved[0] == (111, 0, 0, 900, 2000, True)
    assert moved[1] == (222, 900, 0, 2100, 2000, False)
    uia._SAVED_LAYOUT.clear()


def test_apps_list_and_launch_with_mocks(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp import apps

    monkeypatch.setattr(
        apps,
        "list_windows",
        lambda **_kw: [
            {
                "hwnd": 555,
                "title": "AutoCAD 2025",
                "process": "acad.exe",
                "is_minimized": False,
                "is_foreground": True,
            }
        ],
    )
    monkeypatch.setattr(
        apps,
        "_iter_app_paths",
        lambda: {
            "acad.exe": {
                "id": "acad.exe",
                "name": "acad",
                "path": r"C:\Program Files\Autodesk\AutoCAD 2025\acad.exe",
                "source": "app_paths",
            }
        },
    )
    monkeypatch.setattr(
        apps,
        "_iter_start_menu_shortcuts",
        lambda: [
            {"id": "AutoCAD 2025", "name": "AutoCAD 2025", "path": r"C:\ProgramData\AutoCAD.lnk", "source": "start_menu"}
        ],
    )

    listed = apps.list_apps(query="autocad")
    assert len(listed) >= 1
    assert any(item["is_running"] is True and item["windows"][0]["hwnd"] == 555 for item in listed)

    launched: list[tuple[Any, dict[str, Any]]] = []
    monkeypatch.setattr(apps.subprocess, "Popen", lambda cmd, **kw: launched.append((cmd, kw)) or SimpleNamespace(pid=4242))
    res = apps.launch_app("acad.exe", args="/nologo")
    assert res["launched"] is True
    assert res["pid"] == 4242
    assert launched[0][0] == [r"C:\Program Files\Autodesk\AutoCAD 2025\acad.exe", "/nologo"]

    with pytest.raises(FileNotFoundError):
        apps.launch_app("definitely_missing_app_xyz")


def test_compact_ocr_cache_find_and_wait_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import ImageDraw, ImageFont
    from desktop_mcp import ocr

    img = PILImage.new("RGBA", (500, 140), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 36)
    except OSError:
        font = ImageFont.load_default(size=36)
    draw.text((30, 40), "Create New", fill=(0, 0, 0, 255), font=font)

    compact_res = ocr.ocr_image(img, origin_x=200, origin_y=300, compact=True, cache_key=777)
    assert "lines_compact" in compact_res
    assert "lines" not in compact_res
    assert compact_res["line_count"] >= 1
    assert "[0] " in compact_res["lines_compact"][0]

    px, py = ocr.get_cached_ocr_point(777, 0)
    assert px > 200 and py > 300

    monkeypatch.setattr(ocr, "grab_window_or_screen", lambda **_kw: (img.copy(), 200, 300, "mss"))

    found = ocr.find_text_center("New", hwnd=777)
    assert found["text"].lower() == "new"
    assert found["x"] > 200 and found["y"] > 300

    waited = ocr.wait_for_text("Create", hwnd=777, timeout_ms=500, poll_ms=50)
    assert waited["found"] is True


def test_window_state_click_by_index_and_relative_click(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp import input_ctrl

    class _FakeCtrl:
        def __init__(self, ctype: str, name: str, rect: tuple[int, int, int, int], aid: str = "", children=None):
            self.ControlTypeName = ctype
            self.Name = name
            self.AutomationId = aid
            self.ClassName = "FakeCls"
            self.IsEnabled = True
            self.BoundingRectangle = SimpleNamespace(
                left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]
            )
            self._children = children or []

        def GetChildren(self):
            return self._children

        def GetValuePattern(self):
            return None

    btn = _FakeCtrl("ButtonControl", "Run", (1100, 600, 1200, 640), aid="btnRun")
    edit = _FakeCtrl("EditControl", "Command", (950, 700, 1400, 730), aid="cmdEdit")
    root = _FakeCtrl("WindowControl", "FakeApp", (900, 100, 1500, 800), children=[btn, edit])

    class _FakeInit:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(uia.user32, "IsWindow", lambda _h: 1)
    monkeypatch.setattr(uia, "get_window_rect", lambda _h: (900, 100, 1500, 800))
    monkeypatch.setattr(uia, "get_window_title", lambda _h: "FakeApp")
    monkeypatch.setattr(uia, "get_window_pid", lambda _h: 1234)
    monkeypatch.setattr(uia, "get_process_name", lambda _p: "fakeapp.exe")
    monkeypatch.setattr(uia.auto, "UIAutomationInitializerInThread", _FakeInit)
    monkeypatch.setattr(uia.auto, "SetGlobalSearchTimeout", lambda _t: None)
    monkeypatch.setattr(uia.auto, "GetFocusedControl", lambda: edit)
    monkeypatch.setattr(uia, "_get_root_control", lambda _h: root)

    state = uia.get_window_state(hwnd=888, include_tree=True, include_ocr=False)
    assert "EditControl 'Command'" in state["focused_element"]
    assert state["element_count"] == 2
    assert state["elements_compact"][0].startswith("[0] ButtonControl 'Run'")

    clicked_pts: list[tuple[int | None, int | None]] = []
    monkeypatch.setattr(uia, "focus_window", lambda hwnd, restore_if_minimized=True: {"hwnd": hwnd, "focused": True})
    monkeypatch.setattr(
        input_ctrl,
        "mouse_click",
        lambda x=None, y=None, button="left", clicks=1, interval_ms=50: clicked_pts.append((x, y))
        or {"x": x, "y": y, "button": button, "clicks": clicks},
    )

    by_idx = server.desktop_mouse_click(hwnd=888, element_index=0)
    assert by_idx["element_index"] == 0
    assert clicked_pts[-1] == (1150, 620)

    monkeypatch.setattr(server, "get_window_rect", lambda _h: (900, 100, 1500, 800))
    server.desktop_mouse_click(hwnd=888, x=50, y=25, relative=True)
    assert clicked_pts[-1] == (950, 125)


def test_batch_new_actions_and_paste_typing(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp import input_ctrl

    pasted: list[str] = []
    hotkeys: list[list[str]] = []
    monkeypatch.setattr(input_ctrl, "set_clipboard_text", lambda text: pasted.append(text))
    monkeypatch.setattr(input_ctrl, "press_hotkey", lambda keys: hotkeys.append(keys) or keys)

    res_paste = input_ctrl.type_text("_PLINE 0,0,0", press_enter=True, paste=True)
    assert res_paste["pasted"] is True
    assert pasted == ["_PLINE 0,0,0"]
    assert hotkeys == [["ctrl", "v"], ["enter"]]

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


def test_find_image_pixel_and_cursor_idle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from PIL import ImageDraw

    hay = PILImage.new("RGB", (400, 300), (240, 240, 240))
    draw = ImageDraw.Draw(hay)
    draw.rectangle((180, 120, 220, 160), fill=(30, 90, 210))
    draw.ellipse((188, 128, 212, 152), fill=(255, 220, 0))

    tpl = hay.crop((180, 120, 220, 160))
    tpl_path = tmp_path / "icon.png"
    tpl.save(tpl_path)

    monkeypatch.setattr(screen, "grab_window_or_screen", lambda **_kw: (hay, 1000, 500, "mss"))
    found = screen.find_image(str(tpl_path), threshold=0.90)
    assert found["found"] is True
    assert abs(found["best"]["x"] - 1200) <= 1
    assert abs(found["best"]["y"] - 640) <= 1
    assert found["best"]["score"] >= 0.95

    monkeypatch.setattr(
        screen,
        "_grab_pil_image",
        lambda **_kw: (PILImage.new("RGB", (1, 1), (12, 34, 56)), 10, 20),
    )
    px = screen.get_pixel_color(10, 20)
    assert px == {"x": 10, "y": 20, "r": 12, "g": 34, "b": 56, "hex": "#0C2238"}

    states = [{"is_busy": True, "x": 1, "y": 1}, {"is_busy": False, "x": 1, "y": 1}, {"is_busy": False, "x": 1, "y": 1}]
    monkeypatch.setattr(screen, "get_cursor_status", lambda: states.pop(0) if len(states) > 1 else states[0])
    idle = screen.wait_cursor_idle(timeout_ms=1000, stable_ms=60, poll_ms=30)
    assert idle["idle"] is True


def test_ocr_diff_ocr_near_and_wait_text_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import ImageDraw, ImageFont
    from desktop_mcp import ocr

    def _make_img(text1: str, text2: str = "") -> PILImage.Image:
        img = PILImage.new("RGBA", (700, 260), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 40)
        except OSError:
            font = ImageFont.load_default(size=40)
        draw.text((40, 30), text1, fill=(0, 0, 0, 255), font=font)
        if text2:
            draw.text((40, 140), text2, fill=(0, 0, 0, 255), font=font)
        return img

    img1 = _make_img("Submit 2026", "Loading 100")
    img2 = _make_img("Submit 2026", "Create New 2027")

    ocr._PREV_COMPACT_TEXTS.pop(901, None)
    ocr.ocr_image(img1, origin_x=0, origin_y=0, compact=True, cache_key=901)
    diff = ocr.ocr_image(img2, origin_x=0, origin_y=0, compact=True, cache_key=901, diff_from_previous=True)
    assert diff["changed"] is True
    assert any("Create" in line for line in diff["added_lines"])
    assert any("Loading" in line for line in diff["removed_lines"])

    monkeypatch.setattr(ocr, "grab_window_or_screen", lambda **_kw: (img2, 100, 200, "mss"))
    near = ocr.ocr_near(anchor_text="Create", radius_x=320, radius_y=85)
    assert near["line_count"] >= 1
    assert any("Create" in line for line in near["lines_compact"])

    gone = ocr.wait_for_text_gone("Loading", timeout_ms=400, poll_ms=80)
    assert gone["gone"] is True


def test_uia_invoke_read_scroll_and_dialogs(monkeypatch: pytest.MonkeyPatch) -> None:
    invoked: list[str] = []
    scrolled: list[tuple[Any, Any]] = []

    class _FakePat:
        def Invoke(self):
            invoked.append("ok")

    class _FakeScrollPat:
        HorizontalScrollPercent = 0.0
        VerticalScrollPercent = 50.0

        def Scroll(self, h_amt, v_amt):
            scrolled.append((h_amt, v_amt))

    class _FakeChild:
        def __init__(self, ctype: str, name: str):
            self.ControlTypeName = ctype
            self.Name = name
            self.AutomationId = ""
            self.ClassName = "Item"
            self.IsEnabled = True
            self.BoundingRectangle = SimpleNamespace(left=10, top=10, right=60, bottom=30)

        def GetChildren(self):
            return []

    class _FakeBox:
        ControlTypeName = "ListControl"
        Name = "Items"
        AutomationId = "lstItems"
        ClassName = "ListBox"
        IsEnabled = True
        BoundingRectangle = SimpleNamespace(left=100, top=100, right=400, bottom=300)

        def GetChildren(self):
            return [_FakeChild("ListItemControl", "Row1"), _FakeChild("ListItemControl", "Row2")]

        def GetValuePattern(self):
            return None

        def GetInvokePattern(self):
            return _FakePat()

        def GetGridPattern(self):
            return SimpleNamespace(RowCount=2, ColumnCount=1)

        def GetScrollPattern(self):
            return _FakeScrollPat()

    class _FakeInit:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(uia.auto, "UIAutomationInitializerInThread", _FakeInit)
    monkeypatch.setattr(uia.auto, "SetGlobalSearchTimeout", lambda _t: None)
    monkeypatch.setattr(uia, "_find_live_control_for_cached", lambda _h, _info: _FakeBox())
    monkeypatch.setattr(uia, "get_cached_element", lambda _h, _idx: {"control_type": "ListControl", "name": "Items"})

    inv = uia.uia_invoke(hwnd=500, element_index=0)
    assert inv["invoked_via"] == "InvokePattern"
    assert invoked == ["ok"]

    info = uia.uia_read_control(hwnd=500, element_index=0)
    assert info["grid"] == {"rows": 2, "columns": 1}
    assert any("Row1" in c for c in info["children_summary"])

    scr = uia.uia_scroll_control(hwnd=500, element_index=0, direction="down", count=2)
    assert scr["scrolled"] is True and len(scrolled) == 2

    monkeypatch.setattr(
        uia,
        "list_windows",
        lambda **_kw: [
            {"hwnd": 10, "pid": 77, "title": "Main", "class_name": "MainCls"},
            {"hwnd": 11, "pid": 77, "title": "Save As", "class_name": "#32770"},
        ],
    )
    monkeypatch.setattr(uia.user32, "GetWindow", lambda h, _c: 10 if getattr(h, "value", h) == 11 else 0)
    dlg = uia.wait_dialog(hwnd=10, pid=77, timeout_ms=0)
    assert dlg["found"] is True and dlg["dialogs"][0]["hwnd"] == 11


def test_safety_zone_hotkey_guardrails_and_conditional_batch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from desktop_mcp import input_ctrl

    try:
        safety.configure_safety_policy(
            protected_regions=[{"left": 0, "top": 0, "right": 500, "bottom": 500}],
            confirm_dangerous=True,
        )
        with pytest.raises(PermissionError, match="protected region"):
            server.desktop_mouse_click(x=100, y=100)

        with pytest.raises(PermissionError, match="confirm_dangerous"):
            server.desktop_press_hotkey(["alt", "f4"])

        monkeypatch.setattr(input_ctrl, "press_hotkey", lambda keys: list(keys))
        ok_hot = server.desktop_press_hotkey(["alt", "f4"], confirm_dangerous=True)
        assert ok_hot["keys"] == ["alt", "f4"]

        # Test clipboard image conversion + modifiers
        dib_bufs: list[bytes] = []
        sent_inputs_count: list[int] = []
        monkeypatch.setattr(input_ctrl, "set_clipboard_dib", lambda b: dib_bufs.append(b))
        monkeypatch.setattr(input_ctrl, "_send_inputs", lambda items: sent_inputs_count.append(len(items)))
        monkeypatch.setattr(input_ctrl, "mouse_move", lambda x, y: (x, y))
        monkeypatch.setattr(input_ctrl, "get_cursor_pos", lambda: (700, 700))

        img_file = tmp_path / "clip.png"
        PILImage.new("RGB", (8, 8), (10, 20, 30)).save(img_file)
        clip_res = input_ctrl.clipboard_set_image(str(img_file))
        assert clip_res["width"] == 8 and len(dib_bufs) == 1

        mod_click = input_ctrl.mouse_click(x=700, y=700, modifiers=["ctrl"])
        assert mod_click["modifiers"] == ["ctrl"]

        # Conditional + optional + retry inside desktop_batch
        monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "0")
        monkeypatch.setattr(uia, "list_windows", lambda **_kw: [])
        attempts = {"n": 0}

        def _flaky_focus(hwnd: int, restore_if_minimized: bool = True) -> dict[str, Any]:
            attempts["n"] += 1
            if attempts["n"] < 2:
                raise RuntimeError("transient")
            return {"hwnd": hwnd, "focused": True}

        monkeypatch.setattr(uia, "focus_window", _flaky_focus)
        monkeypatch.setattr(server, "_check_hwnd_process", lambda _h: None)

        async def _run_cond() -> None:
            result = await server.mcp.call_tool(
                "desktop_batch",
                {
                    "actions": [
                        {"action": "wait", "ms": 5, "if_window_exists": "NonExistentWindow"},
                        {"action": "focus_window", "hwnd": 123, "retries": 1, "retry_delay_ms": 50},
                        {"action": "click_text", "text": "Missing", "optional": True},
                    ]
                },
            )
            blocks = getattr(result, "content", result)
            if isinstance(blocks, tuple):
                blocks = blocks[0]
            payload = json.loads(blocks[0].text)
            assert payload["results"][0]["result"]["skipped"] is True
            assert payload["results"][1]["result"]["focused"] is True
            assert payload["results"][2]["result"]["skipped"] is True
            assert "elapsed_ms" in payload["results"][1]

        asyncio.run(_run_cond())
    finally:
        safety.configure_safety_policy(clear=True)


def test_overlay_hook_filter_bitmap_and_esc_abort_latch(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time
    from desktop_mcp import input_ctrl, overlay

    assert overlay.should_abort_from_hook_event(winapi.VK_ESCAPE, 0, winapi.WM_KEYDOWN) is True
    assert overlay.should_abort_from_hook_event(winapi.VK_ESCAPE, 0, winapi.WM_SYSKEYDOWN) is True
    assert overlay.should_abort_from_hook_event(winapi.VK_ESCAPE, winapi.LLKHF_INJECTED, winapi.WM_KEYDOWN) is False
    assert (
        overlay.should_abort_from_hook_event(winapi.VK_ESCAPE, winapi.LLKHF_LOWER_IL_INJECTED, winapi.WM_KEYDOWN)
        is False
    )
    assert overlay.should_abort_from_hook_event(winapi.VK_ESCAPE, 0, 0x0101) is False  # WM_KEYUP
    assert overlay.should_abort_from_hook_event(0x41, 0, winapi.WM_KEYDOWN) is False

    bgra_active = overlay.render_overlay_premultiplied_bgra(800, 500, "Шаг 2/5: click_text", aborted=False)
    bgra_abort = overlay.render_overlay_premultiplied_bgra(800, 500, "ПРЕРВАНО ПО ESC", aborted=True)
    assert len(bgra_active) == 800 * 500 * 4
    assert len(bgra_abort) == 800 * 500 * 4
    # Center interior pixel must stay fully transparent (alpha == 0)
    mid_offset = (250 * 800 + 400) * 4
    assert bgra_active[mid_offset + 3] == 0
    # Top-left border pixel must be opaque/visible
    assert bgra_active[3] > 200 and bgra_abort[3] > 200

    ctrl = overlay.get_overlay_controller()
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    try:
        st = server.desktop_overlay(action="start", message="Тест", auto_show=True)
        assert st["session_active"] is True and st["aborted"] is False

        # Verify interruptible_sleep wakes up immediately when trigger_abort() fires
        t0 = time.perf_counter()
        threading.Timer(0.05, lambda: ctrl.trigger_abort("ESC")).start()
        with pytest.raises(overlay.AutomationAbortedError):
            overlay.interruptible_sleep(5.0)
        assert (time.perf_counter() - t0) < 1.0

        # Latched abort must block subsequent automation calls even in dry-run or optional batch steps
        with pytest.raises(overlay.AutomationAbortedError):
            server.desktop_mouse_click(x=600, y=600)

        # Release verification for mouse_drag if aborted mid-drag
        sent_events: list[int] = []
        monkeypatch.setattr(input_ctrl, "_send_inputs", lambda items: sent_events.append(len(items)))
        monkeypatch.setattr(input_ctrl, "mouse_move", lambda x, y: (x, y))
        monkeypatch.setattr(input_ctrl, "get_cursor_pos", lambda: (100, 100))
        with pytest.raises(overlay.AutomationAbortedError):
            input_ctrl.mouse_drag(10, 10, 200, 200, steps=4, duration_ms=10)
        # Button down (1) before step loop + button up (1) in finally
        assert len(sent_events) == 2

        reset_st = server.desktop_overlay(action="reset")
        assert reset_st["aborted"] is False
        ok_click = server.desktop_mouse_click(x=600, y=600)
        assert ok_click["dry_run"] is True
    finally:
        ctrl.reset()
        ctrl.stop()


def test_batch_vars_offsets_wait_content_scroll_dialog_and_macros(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from PIL import ImageDraw
    from desktop_mcp import input_ctrl, macros, ocr

    # 1. Batch step variables ($last_x + N, save_as, $last_hwnd) & offset_x/y
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "0")
    monkeypatch.setattr(server, "_check_hwnd_process", lambda _h: None)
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
    sres = server.desktop_scroll_until(text="Target", max_scrolls=4, settle_ms=50, click=True, offset_x=25)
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
    saved = server.desktop_macro(
        action="save",
        name="open_doc",
        actions=[{"action": "wait", "ms": "${delay}"}],
        description="Wait macro",
    )
    assert saved["saved"] is True
    assert any(m["name"] == "open_doc" for m in server.desktop_macro(action="list")["macros"])
    run_blocks = server.desktop_macro(action="run", name="open_doc", params={"delay": 120})
    run_payload = json.loads(run_blocks[0].text)
    assert run_payload["results"][0]["result"]["waited_ms"] == 120
    assert server.desktop_macro(action="delete", name="open_doc")["deleted"] is True


def test_log_audit_fixes_dialogs_batch_aliases_regions_errors_and_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time
    from desktop_mcp import input_ctrl, ocr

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
    monkeypatch.setattr(server, "_check_hwnd_process", lambda _h: None)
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
    errs_only = server.desktop_get_logs(lines=10, level="ERROR")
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
