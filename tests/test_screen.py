"""Tests for desktop-mcp."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image as PILImage
import pytest

from desktop_mcp import screen, server, winapi
from fakes import FakeMSS as _FakeMSS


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


def test_capture_webp_grayscale_and_return_image_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(screen.mss, "MSS", lambda: _FakeMSS(1200, 800))
    monkeypatch.setattr(screen, "get_cursor_pos", lambda: (100, 100))

    shot_path = tmp_path / "fast.webp"
    blocks = server.desktop_screenshot(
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
