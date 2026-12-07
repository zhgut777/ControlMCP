"""Tests for desktop-mcp."""

from __future__ import annotations


from PIL import Image as PILImage
import pytest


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

    ocr._PREV_TEXTS.clear()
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
