"""Tests for desktop-mcp."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from desktop_mcp import uia
from desktop_mcp.actions import input_actions
from desktop_mcp.actions import run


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

    by_idx = run("click", hwnd=888, element_index=0)
    assert by_idx["element_index"] == 0
    assert clicked_pts[-1] == (1150, 620)

    monkeypatch.setattr(input_actions, "get_window_rect", lambda _h: (900, 100, 1500, 800))
    run("click", hwnd=888, x=50, y=25, relative=True)
    assert clicked_pts[-1] == (950, 125)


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
    monkeypatch.setattr(uia, "_snapshot_element", lambda _h, _idx: {"control_type": "ListControl", "name": "Items"})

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
