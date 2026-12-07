"""Tests for desktop-mcp."""

from __future__ import annotations

import asyncio
import ctypes
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from desktop_mcp import input_ctrl, screen, server, winapi
from desktop_mcp.actions import run
from fakes import FakeMSS as _FakeMSS


def test_sendinput_struct_size_on_windows() -> None:
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(winapi.INPUT) == expected


def test_mcp_server_capture_tool_serialization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1600, 900))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (50, 50))

    async def _run() -> None:
        result = await server.mcp.call_tool(
            "desktop_screenshot",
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
            env={"PYTHONIOENCODING": "utf-8", "DESKTOP_MCP_DRY_RUN": "1", "DESKTOP_MCP_LOG_FILE": "off"},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                names = {t.name for t in tools_resp.tools}
                assert names == {
                    "desktop_screenshot", "desktop_ocr", "desktop_find_image", "desktop_ui",
                    "desktop_ui_action", "desktop_mouse", "desktop_keyboard", "desktop_clipboard",
                    "desktop_window", "desktop_app", "desktop_wait", "desktop_scroll_until",
                    "desktop_file_dialog", "desktop_process", "desktop_batch", "desktop_macro",
                    "desktop_control",
                }
                assert all(t.annotations is not None for t in tools_resp.tools)

                mon_res = await session.call_tool("desktop_control", {"action": "monitors"})
                assert not mon_res.is_error
                monitors = json.loads(mon_res.content[0].text)
                assert len(monitors) >= 2

                click_res = await session.call_tool(
                    "desktop_mouse", {"x": 120, "y": 240, "button": "left"}
                )
                assert not click_res.is_error
                assert json.loads(click_res.content[0].text)["dry_run"] is True

    asyncio.run(_run())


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


def test_open_url_rejects_non_http() -> None:
    with pytest.raises(ValueError, match="http"):
        run("open_url", url="file:///C:/Windows/win.ini")
