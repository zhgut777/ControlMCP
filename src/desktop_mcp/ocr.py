"""Fast in-process Windows Media OCR returning compact indexed or full screen-coordinate boxes."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any

from PIL import Image
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

from .screen import _grab_pil_image, _grab_window_printwindow, get_window_capture_region

# Cache latest OCR line centers per target key (hwnd or 0 for full monitor)
_OCR_CACHE: dict[int, list[dict[str, Any]]] = {}


def _create_ocr_engine(language: str | None) -> OcrEngine:
    if language:
        lang = Language(language)
        if not OcrEngine.is_language_supported(lang):
            raise ValueError(f"OCR language '{language}' is not installed in Windows")
        engine = OcrEngine.try_create_from_language(lang)
        if engine is None:
            raise RuntimeError(f"Failed to initialize Windows OCR for '{language}'")
        return engine

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("No Windows OCR language pack available for user profile")
    return engine


async def _recognize_pil(img: Image.Image, language: str | None) -> tuple[str, list[Any], tuple[float, float]]:
    engine = _create_ocr_engine(language)
    max_dim = int(getattr(OcrEngine, "max_image_dimension", 10000))
    orig_w, orig_h = img.size
    scale_x = 1.0
    scale_y = 1.0

    work_img = img
    if max(orig_w, orig_h) > max_dim:
        ratio = max_dim / max(orig_w, orig_h)
        new_w = max(1, round(orig_w * ratio))
        new_h = max(1, round(orig_h * ratio))
        work_img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        scale_x = orig_w / new_w
        scale_y = orig_h / new_h

    if work_img.mode != "RGBA":
        work_img = work_img.convert("RGBA")

    raw = work_img.tobytes("raw", "BGRA")
    sb = SoftwareBitmap(BitmapPixelFormat.BGRA8, work_img.width, work_img.height)
    dw = DataWriter()
    dw.write_bytes(raw)
    sb.copy_from_buffer(dw.detach_buffer())

    res = await engine.recognize_async(sb)
    return res.text, res.lines, (scale_x, scale_y)


def _run_coro(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def ocr_image(
    img: Image.Image,
    origin_x: int = 0,
    origin_y: int = 0,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = False,
    cache_key: int = 0,
) -> dict[str, Any]:
    """Run Windows OCR on a PIL image and map bounding boxes to virtual-screen coordinates."""
    t0 = time.perf_counter()
    full_text, raw_lines, (sx, sy) = _run_coro(_recognize_pil(img, language))

    lines_out: list[dict[str, Any]] = []
    compact_lines: list[str] = []

    for line in raw_lines:
        words_raw = list(line.words)
        if not words_raw:
            continue
        min_x = min(w.bounding_rect.x for w in words_raw) * sx
        min_y = min(w.bounding_rect.y for w in words_raw) * sy
        max_x = max(w.bounding_rect.x + w.bounding_rect.width for w in words_raw) * sx
        max_y = max(w.bounding_rect.y + w.bounding_rect.height for w in words_raw) * sy

        left = origin_x + round(min_x)
        top = origin_y + round(min_y)
        right = origin_x + round(max_x)
        bottom = origin_y + round(max_y)
        cx, cy = (left + right) // 2, (top + bottom) // 2
        idx = len(lines_out)

        entry: dict[str, Any] = {
            "index": idx,
            "text": line.text,
            "center": {"x": cx, "y": cy},
            "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
        }
        if include_words:
            entry["words"] = [
                {
                    "text": w.text,
                    "x": origin_x + round((w.bounding_rect.x + w.bounding_rect.width / 2.0) * sx),
                    "y": origin_y + round((w.bounding_rect.y + w.bounding_rect.height / 2.0) * sy),
                }
                for w in words_raw
            ]
        lines_out.append(entry)
        compact_lines.append(f"[{idx}] {line.text} @ {cx},{cy}")

    _OCR_CACHE[cache_key] = lines_out
    elapsed = round((time.perf_counter() - t0) * 1000, 1)

    if compact and not include_words:
        return {
            "cache_key": cache_key,
            "line_count": len(lines_out),
            "lines_compact": compact_lines,
            "elapsed_ms": elapsed,
        }

    return {
        "cache_key": cache_key,
        "text": full_text,
        "line_count": len(lines_out),
        "lines": lines_out,
        "elapsed_ms": elapsed,
    }


def ocr_screen(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = True,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Capture screen/window/region in memory and run fast Windows OCR."""
    if hwnd is not None and capture_occluded:
        grabbed = _grab_window_printwindow(hwnd)
        if grabbed is not None:
            img, origin_x, origin_y = grabbed
            return ocr_image(
                img=img,
                origin_x=origin_x,
                origin_y=origin_y,
                language=language,
                include_words=include_words,
                compact=compact,
                cache_key=int(hwnd),
            )

    if hwnd is not None and region is None:
        region = get_window_capture_region(hwnd)
    img, origin_x, origin_y = _grab_pil_image(monitor_id=monitor_id, region=region)
    return ocr_image(
        img=img,
        origin_x=origin_x,
        origin_y=origin_y,
        language=language,
        include_words=include_words,
        compact=compact,
        cache_key=int(hwnd) if hwnd is not None else 0,
    )


def get_cached_ocr_point(cache_key: int, ocr_index: int) -> tuple[int, int]:
    """Resolve a previously returned `[idx]` OCR line into physical screen (x, y) coordinates."""
    lines = _OCR_CACHE.get(cache_key)
    if not lines:
        raise LookupError(f"No cached OCR snapshot for cache_key={cache_key}; call desktop_ocr first")
    if ocr_index < 0 or ocr_index >= len(lines):
        raise IndexError(f"ocr_index={ocr_index} out of range 0..{len(lines) - 1}")
    c = lines[ocr_index]["center"]
    return int(c["x"]), int(c["y"])


def find_text_center(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    match_case: bool = False,
    index: int = 0,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Find the screen center (x, y) of visible text using fast Windows OCR (checks word-level too)."""
    needle = text if match_case else text.lower()
    if not needle.strip():
        raise ValueError("text must not be empty")

    res = ocr_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        language=language,
        include_words=True,
        compact=False,
        capture_occluded=capture_occluded,
    )
    matches: list[dict[str, Any]] = []
    for line in res["lines"]:
        line_txt = line["text"] if match_case else line["text"].lower()
        if needle in line_txt:
            # Prefer tight word match if a single word matches the query
            word_match = None
            if " " not in needle.strip():
                for w in line.get("words", []):
                    w_txt = w["text"] if match_case else w["text"].lower()
                    if needle in w_txt:
                        word_match = {"text": w["text"], "x": w["x"], "y": w["y"]}
                        break
            if word_match is not None:
                matches.append(word_match)
            else:
                matches.append(
                    {"text": line["text"], "x": line["center"]["x"], "y": line["center"]["y"]}
                )

    if index < 0 or index >= len(matches):
        raise LookupError(f"Text {text!r} (index={index}) not found via OCR (matches={len(matches)})")
    chosen = matches[index]
    chosen["elapsed_ms"] = res["elapsed_ms"]
    return chosen


def wait_for_text(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    timeout_ms: int = 8000,
    poll_ms: int = 250,
    match_case: bool = False,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Poll OCR until target text appears in a window or screen region."""
    deadline = time.perf_counter() + max(0.1, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.08, min(poll_ms, 2000) / 1000.0)
    start = time.perf_counter()
    while True:
        try:
            hit = find_text_center(
                text=text,
                hwnd=hwnd,
                monitor_id=monitor_id,
                region=region,
                match_case=match_case,
                index=0,
                capture_occluded=capture_occluded,
            )
            return {
                "found": True,
                "text": hit["text"],
                "x": hit["x"],
                "y": hit["y"],
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
            }
        except LookupError:
            pass
        if time.perf_counter() >= deadline:
            return {
                "found": False,
                "text": text,
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
            }
        time.sleep(poll_s)
