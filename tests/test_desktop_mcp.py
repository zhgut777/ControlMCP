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
                    "desktop_list_apps",
                    "desktop_launch_app",
                    "desktop_window_state",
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

    monkeypatch.setattr(ocr, "get_window_capture_region", lambda _hwnd: {"left": 200, "top": 300, "width": 500, "height": 140})
    monkeypatch.setattr(ocr, "_grab_pil_image", lambda **_kw: (img.copy(), 200, 300))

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

    asyncio.run(_run())
