"""Shared test doubles."""

from __future__ import annotations

from types import SimpleNamespace


class FakeMSS:
    """Deterministic mss.MSS mock producing a solid RGBX/BGRX frame."""

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self.width = width
        self.height = height
        self.monitors = [
            {"left": 0, "top": 0, "width": width, "height": height},
            {"left": 0, "top": 0, "width": width, "height": height},
        ]

    def __enter__(self) -> FakeMSS:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def grab(self, box: dict[str, int]) -> SimpleNamespace:
        w = int(box["width"])
        h = int(box["height"])
        # BGRX 4 bytes per pixel
        bgra = bytes([40, 120, 200, 255]) * (w * h)
        return SimpleNamespace(size=(w, h), bgra=bgra)
