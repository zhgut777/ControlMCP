"""Regression tests for the problems listed in AUDIT.md."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import time
import tracemalloc

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from desktop_mcp import apps, input_ctrl, macros, ocr, overlay, safety, screen, uia, winapi
from desktop_mcp.actions import run
from desktop_mcp.actions.batch import resolve_vars, run_batch
from fakes import FakeMSS as _FakeMSS


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", size)


def _text_image(lines: list[str], size: int = 24, width: int = 1200) -> Image.Image:
    img = Image.new("RGB", (width, len(lines) * size * 2 + 30), "white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((20, 15 + i * size * 2), line, fill="black", font=_font(size))
    return img


def test_open_url_never_goes_through_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(apps, "_iter_app_paths", lambda: {"chrome.exe": {"path": r"C:\Chrome\chrome.exe"}})
    monkeypatch.setattr(apps.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    url = "https://example.com/?a=1&ver&b=%USERNAME%|calc"
    run("open_url", url=url)
    assert calls == [([r"C:\Chrome\chrome.exe", url], {"shell": False})]
    with pytest.raises(ValueError):
        run("open_url", url="https://example.com/ & calc")


def _current_desktop_name() -> str:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    buf = ctypes.create_unicode_buffer(256)
    length = ctypes.c_uint()
    if hdesk and user32.GetUserObjectInformationW(hdesk, 2, buf, 512, ctypes.byref(length)):
        return buf.value
    return ""


def test_real_window_capture_by_every_method() -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"no desktop: {exc}")
    try:
        root.title("ControlMCP capture test")
        root.geometry("420x260+60+60")
        root.configure(bg="#2060c0")
        tkinter.Label(root, text="capture me", font=("Segoe UI", 28)).pack(pady=40)
        for _ in range(10):
            root.update()
            time.sleep(0.03)
        hwnd = int(root.wm_frame(), 16)
        desktop_name = _current_desktop_name()
        for grab in (screen._grab_window_printwindow, screen._grab_window_wgc):
            for _ in range(3):
                result = grab(hwnd)
                if result is None and grab is screen._grab_window_wgc and desktop_name != "Default":
                    pytest.skip(f"WGC unavailable on isolated desktop {desktop_name!r}")
                assert result is not None, grab.__name__
                assert result[0].width >= 400 and result[0].height >= 200
    finally:
        root.destroy()


def test_capture_falls_back_when_a_method_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_hwnd: int):
        raise ctypes.ArgumentError("int too long to convert")

    monkeypatch.setattr(screen, "_grab_window_wgc", _boom)
    monkeypatch.setattr(screen, "_grab_window_printwindow", _boom)
    monkeypatch.setattr(screen, "get_window_capture_region", lambda _h: {"left": 0, "top": 0, "width": 8, "height": 8})
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(100, 100))
    assert screen.grab_window_or_screen(hwnd=1, capture_occluded=True)[3] == "mss"


@pytest.mark.parametrize(
    ("name", "kwargs"),
    [
        ("launch_app", {"app": "notepad"}),
        ("window_action", {"hwnd": 1, "operation": "close"}),
        ("process_kill", {"name": "notepad.exe"}),
        ("uia_set_value", {"value": "x", "name": "y"}),
        ("clipboard_set", {"text": "x"}),
        ("move", {"x": 1, "y": 1}),
        ("open_url", {"url": "https://example.com"}),
    ],
)
def test_user_esc_blocks_every_action(monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict) -> None:
    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    overlay.get_overlay_controller().trigger_abort("ESC")
    with pytest.raises(overlay.AutomationAbortedError):
        run(name, **kwargs)


def test_only_a_physical_hotkey_releases_the_latch() -> None:
    release = overlay.should_release_from_hook_event
    assert release(0x52, 0, winapi.WM_SYSKEYDOWN, True, True)
    assert not release(0x52, winapi.LLKHF_INJECTED, winapi.WM_SYSKEYDOWN, True, True)
    assert not release(0x52, 0, winapi.WM_KEYDOWN, False, True)
    controller = overlay.get_overlay_controller()
    controller.trigger_abort(by_user=False)  # the agent's own abort may be reset by the agent
    assert controller.reset()["aborted"] is False


def test_esc_stays_armed_between_calls() -> None:
    controller = overlay.get_overlay_controller()
    with controller.operation("x"):
        pass
    assert controller.is_esc_armed()


def test_environment_policy_cannot_be_weakened(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DESKTOP_MCP_CONFIRM_DANGEROUS", "1")
    monkeypatch.setenv("DESKTOP_MCP_PROTECT_CHAT", "1")
    for kwargs in ({"confirm_dangerous": False}, {"protect_chat": False}):
        with pytest.raises(PermissionError):
            safety.configure_safety_policy(**kwargs)
    assert safety.configure_safety_policy(clear=True)["confirm_dangerous"] is True
    for keys in (["menu", "f4"], ["lalt", "F4"], ["rshift", "del"], ["meta", "l"], ["ctrl", "shift", "delete"]):
        with pytest.raises(PermissionError):
            safety.check_hotkey_allowed(keys)
    safety.check_hotkey_allowed(["ctrl", "s"])

    answers = iter([False, True])
    monkeypatch.setattr(safety, "ask_user_confirmation", lambda _msg: next(answers))
    with pytest.raises(PermissionError, match="declined"):
        safety.check_hotkey_allowed(["alt", "f4"], confirm_dangerous=True)
    safety.check_hotkey_allowed(["alt", "f4"], confirm_dangerous=True)


def test_process_block_list_has_no_side_doors(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp.actions import window_actions

    monkeypatch.setenv("DESKTOP_MCP_DRY_RUN", "1")
    monkeypatch.setenv("DESKTOP_MCP_BLOCKED_PROCESSES", "keepass")
    monkeypatch.setattr(window_actions, "get_process_name", lambda _pid: "KeePass.exe")
    for kwargs in ({"name": "keepass"}, {"name": "KeePass.exe"}, {"pid": 4242}):
        with pytest.raises(PermissionError):
            run("process_kill", **kwargs)
    with pytest.raises(PermissionError):
        run("launch_app", app="keepass.exe")
    monkeypatch.setenv("DESKTOP_MCP_ALLOWED_PROCESSES", "notepad.exe")
    with pytest.raises(PermissionError):
        safety.check_process_allowed("")  # unknown process under an allow list


def test_blocked_windows_are_masked_in_captures(monkeypatch: pytest.MonkeyPatch) -> None:
    def _win(hwnd: int, process: str, rect: tuple[int, int, int, int]) -> dict:
        keys = ("left", "top", "right", "bottom")
        return {"hwnd": hwnd, "process": process, "class_name": "X", "is_minimized": False,
                "rect": dict(zip(keys, rect, strict=True))}

    monkeypatch.setenv("DESKTOP_MCP_BLOCKED_PROCESSES", "secret.exe")
    # top-most first: an allowed window covers the left half of the blocked one
    monkeypatch.setattr(uia, "list_windows", lambda **_kw: [_win(1, "ok.exe", (0, 0, 50, 100)), _win(2, "secret.exe", (0, 0, 100, 100))])
    monkeypatch.setattr(winapi, "is_window_cloaked", lambda _h: False)
    monkeypatch.setattr(winapi, "is_window_click_through", lambda _h: False)
    img = Image.new("RGB", (100, 100), "white")
    screen._mask_disallowed_windows(img, 0, 0)
    assert img.getpixel((25, 50)) == (255, 255, 255)
    assert img.getpixel((75, 50)) == (0, 0, 0)


def test_file_dialog_ignores_boxes_without_a_filename_field(monkeypatch: pytest.MonkeyPatch) -> None:
    typed: list[str] = []
    monkeypatch.setattr(uia, "wait_dialog", lambda **_kw: {"found": True, "dialogs": [{"hwnd": 5}]})
    monkeypatch.setattr(uia, "find_ui_elements", lambda **_kw: [{"name": "Delete permanently?", "automation_id": "7"}])
    monkeypatch.setattr(input_ctrl, "type_text", lambda text, **_kw: typed.append(text))
    with pytest.raises(LookupError, match="file-name field"):
        uia.handle_file_dialog(path=r"C:\x.txt", timeout_ms=150)
    assert typed == []


def test_input_is_not_sent_when_focus_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    clicks: list[tuple] = []
    monkeypatch.setattr(uia, "focus_window", lambda hwnd, restore_if_minimized=True: {"focused": False})
    monkeypatch.setattr(input_ctrl, "mouse_click", lambda **kw: clicks.append(kw))
    with pytest.raises(RuntimeError, match="no input was sent"):
        run("click", hwnd=123, x=10, y=10)
    assert clicks == []


def test_cached_element_follows_a_moved_window(monkeypatch: pytest.MonkeyPatch) -> None:
    uia._ELEMENT_CACHE[77] = [{"name": "Run", "center": {"x": 110, "y": 120}}]
    uia._ELEMENT_WINDOW_RECT[77] = (100, 100, 500, 400)
    monkeypatch.setattr(uia, "get_window_rect", lambda _h: (300, 150, 700, 450))
    assert uia.get_cached_element(77, 0)["center"] == {"x": 310, "y": 170}


def test_multi_word_click_targets_the_phrase() -> None:
    line = "Home Insert Layout Review View Help Save As"
    img = _text_image([line], size=28, width=1400)
    draw = ImageDraw.Draw(img)
    expected = 20 + (draw.textlength(line[:-7], font=_font(28)) + draw.textlength(line, font=_font(28))) / 2
    assert abs(ocr.find_text_center("Save As", frame=(img, 0, 0))["x"] - expected) < 15


def test_default_ocr_reads_russian_and_english() -> None:
    if len(ocr._languages_for(None)) < 2:
        pytest.skip("needs both Russian and English OCR packs")
    words = ["Open", "Copy", "Home", "Insert", "Options", "Help", "Сохранить", "Отмена", "Открыть", "Настройки"]
    img = _text_image(words)
    for word in words:
        ocr.find_text_center(word, frame=(img, 0, 0), fuzzy=False)


def test_ocr_index_survives_searches_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _text_image(["Alpha", "Bravo"])
    shown = ocr.ocr_image(first, compact=True, cache_key=0)
    point = ocr.get_cached_ocr_point(0, 1)
    monkeypatch.setattr(ocr, "grab_window_or_screen", lambda **_kw: (_text_image(["Charlie"]), 0, 0, "mss"))
    ocr.find_text_center("Charlie")
    assert ocr.wait_for_text("Charlie", timeout_ms=200)["found"]
    assert ocr.get_cached_ocr_point(0, 1) == point
    assert ocr.get_cached_ocr_point(0, 1, snapshot_id=shown["snapshot_id"]) == point


def test_wait_for_text_does_not_reread_an_unchanged_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    img = _text_image(["Loading"])
    monkeypatch.setattr(ocr, "grab_window_or_screen", lambda **_kw: (img, 0, 0, "mss"))
    searches: list[bool] = []

    def _miss(**kw):
        searches.append(kw["enhance"])
        raise LookupError

    monkeypatch.setattr(ocr, "find_text_center", _miss)
    assert ocr.wait_for_text("Done", timeout_ms=900, poll_ms=80)["found"] is False
    assert searches == [False, True]


def test_batch_stops_when_a_wait_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    typed: list[str] = []
    monkeypatch.setattr(uia, "list_windows", lambda **_kw: [])
    monkeypatch.setattr(input_ctrl, "type_text", lambda text, **_kw: typed.append(text) or {})
    steps = [{"action": "wait_window", "title_contains": "nope", "timeout_ms": 150}, {"action": "type", "text": "rm"}]
    payload = run_batch(steps)
    assert payload["ok"] is False and payload["failed_step"] == 0 and typed == []
    steps[0]["optional"] = True
    assert run_batch(steps)["ok"] is True and typed == ["rm"]


def test_window_action_works_as_a_batch_step(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[tuple[int, str]] = []
    monkeypatch.setattr(uia, "window_action", lambda hwnd, action: done.append((hwnd, action)) or {})
    assert run_batch([{"action": "window_action", "hwnd": 5, "operation": "minimize"}])["ok"]
    assert done == [(5, "minimize")]


def test_literal_dollar_text_is_not_a_variable() -> None:
    declared = {"last_x", "win"}
    assert resolve_vars("$HOME", {}, declared) == "$HOME"
    assert resolve_vars("$$last_x", {"last_x": 1}, declared) == "$last_x"
    assert resolve_vars("$last_x + 2", {"last_x": 1}, declared) == 3
    with pytest.raises(KeyError):
        resolve_vars("$win.hwnd", {}, declared)


def test_damaged_macro_file_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    path = tmp_path / "macros.json"
    path.write_text('{"important": {},,}', encoding="utf-8")
    monkeypatch.setenv("DESKTOP_MCP_MACROS_FILE", str(path))
    with pytest.raises(RuntimeError, match="damaged"):
        macros.save_macro("new", [{"action": "wait"}])
    assert "important" in path.read_text(encoding="utf-8")
    assert list(tmp_path.glob("macros.json.corrupt-*.bak"))


def test_macro_parameter_escape(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DESKTOP_MCP_MACROS_FILE", str(tmp_path / "m.json"))
    macros.save_macro("m", [{"action": "type", "text": "$${HOME}/${name}"}])
    assert macros.render_macro_actions("m", {"name": "a"})[0]["text"] == "${HOME}/a"


def test_hotkey_adds_the_modifiers_a_character_needs() -> None:
    assert 0x10 in input_ctrl.resolve_key("?")[1]
    assert input_ctrl.resolve_key("a") == (ord("A"), [])


def test_find_image_memory_stays_proportional_to_the_screen() -> None:
    rng = np.random.default_rng(1)
    hay = Image.fromarray(rng.integers(0, 255, (1080, 1920), dtype=np.uint8))
    tpl = hay.crop((700, 300, 748, 348))
    tracemalloc.start()
    found = screen.find_image_in_pil(hay, tpl)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert (found["best"]["x"], found["best"]["y"]) == (724, 324)
    assert peak < 300e6


def test_find_image_flat_template_and_two_copies() -> None:
    hay = Image.new("RGB", (300, 200), "white")
    draw = ImageDraw.Draw(hay)
    draw.rectangle((40, 40, 59, 59), fill=(200, 0, 0))
    draw.rectangle((200, 120, 219, 139), fill=(200, 0, 0))
    found = screen.find_image_in_pil(hay, Image.new("RGB", (20, 20), (200, 0, 0)), grayscale=False)
    assert sorted((m["x"], m["y"]) for m in found["matches"]) == [(50, 50), (210, 130)]


def test_list_responses_are_small(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp import server

    for content in (server.desktop_app(action="list"), server.desktop_process()):
        text = content[0].text
        assert len(text) < 8000 and "\n" not in text
        json.loads(text)


def test_click_rejects_protected_hwnd_before_focus(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    focus_calls: list[int] = []
    monkeypatch.setattr(uia, "ensure_focus", lambda hwnd, **_kw: focus_calls.append(hwnd))
    safety.configure_safety_policy(protected_hwnds=[123])

    tpl = tmp_path / "tpl.png"
    Image.new("RGB", (10, 10), (1, 2, 3)).save(tpl)

    with pytest.raises(PermissionError, match="protected"):
        run("click", hwnd=123, x=1000, y=1000)
    with pytest.raises(PermissionError, match="protected"):
        run("click_text", hwnd=123, text="Submit")
    with pytest.raises(PermissionError, match="protected"):
        run("click_image", hwnd=123, template_path=str(tpl))
    assert focus_calls == []


def test_wait_for_image_skips_unchanged_frames(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tpl = tmp_path / "tpl.png"
    Image.new("RGB", (20, 20), (10, 20, 30)).save(tpl)

    blank = Image.new("RGB", (60, 40), (255, 255, 255))
    target = Image.new("RGB", (60, 40), (255, 255, 255))
    target.paste(Image.new("RGB", (20, 20), (10, 20, 30)), (15, 10))
    frames = [blank, blank, blank, target]
    idx = {"i": 0}

    def _grab(**_kw):
        i = min(idx["i"], len(frames) - 1)
        idx["i"] += 1
        return frames[i], 0, 0, "mss"

    searches = {"n": 0}
    orig_find = screen.find_image_in_pil

    def _counting_find(**kw):
        searches["n"] += 1
        return orig_find(**kw)

    monkeypatch.setattr(screen, "grab_window_or_screen", _grab)
    monkeypatch.setattr(screen, "find_image_in_pil", _counting_find)
    res = screen.wait_for_image(str(tpl), timeout_ms=2000, poll_ms=50, threshold=0.9)
    assert res["found"] is True
    assert searches["n"] == 2  # once for blank, skipped 2 duplicates, once for target


def test_wait_until_stable_supports_longer_streaming_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    from desktop_mcp import server

    assert "capture_after=true" in server.INSTRUCTIONS
    assert "stable_ms=2500..4000" in server.INSTRUCTIONS

    # Verify wait_until_stable no longer prematurely caps stable_ms at 5000ms (now up to 15000ms).
    tick = {"t": 0.0}
    monkeypatch.setattr(screen.time, "perf_counter", lambda: tick["t"])

    def _advance(seconds: float) -> None:
        tick["t"] += seconds

    monkeypatch.setattr(screen, "interruptible_sleep", _advance)
    blank = Image.new("RGB", (320, 180), (0, 0, 0))
    changed = Image.new("RGB", (320, 180), (50, 50, 50))
    frames = [blank, changed]
    idx = {"i": 0}

    def _grab(**_kw):
        i = min(idx["i"], len(frames) - 1)
        idx["i"] += 1
        return frames[i], 0, 0

    monkeypatch.setattr(screen, "_grab_pil_image", _grab)
    res = screen.wait_until_stable(timeout_ms=20000, stable_ms=6000, poll_ms=500, require_change=True)
    assert res["stable"] is True
    assert res["elapsed_ms"] >= 6000
