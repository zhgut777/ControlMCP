"""Reading the screen: OCR, template search, monitors."""

from __future__ import annotations

from typing import Any

from .. import ocr, screen
from ..safety import check_window_process
from . import action


def _check(hwnd: int | None) -> None:
    if hwnd is not None:
        check_window_process(hwnd)


@action("monitors")
def monitors() -> list[dict[str, Any]]:
    return screen.get_monitors()


@action("ocr")
def ocr_action(
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = True,
    capture_occluded: bool = False,
    diff_from_previous: bool = False,
) -> dict[str, Any]:
    _check(hwnd)
    return ocr.ocr_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        language=language,
        include_words=include_words,
        compact=compact,
        capture_occluded=capture_occluded,
        diff_from_previous=diff_from_previous,
    )


@action("ocr_near")
def ocr_near(
    anchor_text: str | None = None,
    x: int | None = None,
    y: int | None = None,
    radius_x: int = 350,
    radius_y: int = 200,
    hwnd: int | None = None,
    monitor_id: int = 1,
    language: str | None = None,
    compact: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    _check(hwnd)
    return ocr.ocr_near(
        anchor_text=anchor_text,
        x=x,
        y=y,
        radius_x=radius_x,
        radius_y=radius_y,
        hwnd=hwnd,
        monitor_id=monitor_id,
        language=language,
        compact=compact,
        capture_occluded=capture_occluded,
    )


@action("find_image")
def find_image(
    template_path: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    threshold: float = 0.88,
    max_results: int = 5,
    grayscale: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    _check(hwnd)
    return screen.find_image(
        template_path=template_path,
        hwnd=hwnd,
        monitor_id=monitor_id,
        region=region,
        threshold=threshold,
        max_results=max_results,
        grayscale=grayscale,
        capture_occluded=capture_occluded,
    )
