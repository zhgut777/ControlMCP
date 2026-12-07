"""Tests for desktop-mcp."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from PIL import Image as PILImage
import pytest

from desktop_mcp import input_ctrl, safety, server, uia, winapi
from desktop_mcp.actions import run


def test_dry_run_and_process_guardrails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    res = run("click", x=100, y=200, button="left", clicks=1)
    assert res["dry_run"] is True

    res_type = run("type", text="Привет", press_enter=True)
    assert res_type["dry_run"] is True
    assert res_type["text_len"] == 6
    assert "text" not in res_type

    monkeypatch.setenv("DESKTOP_MCP_BLOCKED_PROCESSES", "keepass.exe")
    with pytest.raises(PermissionError):
        safety.check_process_allowed("KeePass.exe")
    safety.check_process_allowed("notepad.exe")


def test_safety_zone_hotkey_guardrails_and_conditional_batch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:

    try:
        safety.configure_safety_policy(
            protected_regions=[{"left": 0, "top": 0, "right": 500, "bottom": 500}],
            confirm_dangerous=True,
        )
        with pytest.raises(PermissionError, match="protected region"):
            run("click", x=100, y=100)

        with pytest.raises(PermissionError, match="confirm_dangerous"):
            run("hotkey", keys=["alt", "f4"])

        monkeypatch.setattr(input_ctrl, "press_hotkey", lambda keys: list(keys))
        ok_hot = run("hotkey", keys=["alt", "f4"], confirm_dangerous=True)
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
        from desktop_mcp import ocr

        def _no_text(**_kw):
            raise LookupError("not on screen")

        monkeypatch.setattr(ocr, "find_text_center", _no_text)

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
    from desktop_mcp import overlay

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
        st = ctrl.start(message="Тест", auto_show=True)
        assert st["session_active"] is True and st["aborted"] is False

        # Verify interruptible_sleep wakes up immediately when trigger_abort() fires
        t0 = time.perf_counter()
        threading.Timer(0.05, lambda: ctrl.trigger_abort("ESC")).start()
        with pytest.raises(overlay.AutomationAbortedError):
            overlay.interruptible_sleep(5.0)
        assert (time.perf_counter() - t0) < 1.0

        # Latched abort must block subsequent automation calls even in dry-run or optional batch steps
        with pytest.raises(overlay.AutomationAbortedError):
            run("click", x=600, y=600)

        # Release verification for mouse_drag if aborted mid-drag
        sent_events: list[int] = []
        monkeypatch.setattr(input_ctrl, "_send_inputs", lambda items: sent_events.append(len(items)))
        monkeypatch.setattr(input_ctrl, "mouse_move", lambda x, y: (x, y))
        monkeypatch.setattr(input_ctrl, "get_cursor_pos", lambda: (100, 100))
        with pytest.raises(overlay.AutomationAbortedError):
            input_ctrl.mouse_drag(10, 10, 200, 200, steps=4, duration_ms=10)
        # Button down (1) before step loop + button up (1) in finally
        assert len(sent_events) == 2

        with pytest.raises(PermissionError, match="Ctrl\\+Alt\\+R"):
            ctrl.reset()
        with pytest.raises(PermissionError):
            ctrl.start()
        ctrl.release_by_user()
        assert ctrl.status()["aborted"] is False
        ok_click = run("click", x=600, y=600)
        assert ok_click["dry_run"] is True
    finally:
        ctrl.release_by_user()
        ctrl.stop()
