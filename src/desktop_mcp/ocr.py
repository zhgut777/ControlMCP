"""Fast in-process Windows Media OCR returning compact indexed or full screen-coordinate boxes."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from PIL import Image, ImageOps, ImageStat
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

from .overlay import interruptible_sleep
from .screen import get_window_capture_region, grab_window_or_screen

# Cache latest OCR line centers, engine instances, and persistent asyncio loop
_OCR_CACHE: dict[int, list[dict[str, Any]]] = {}
_PREV_COMPACT_TEXTS: dict[int, list[str]] = {}
_ENGINE_CACHE: dict[str | None, OcrEngine] = {}
_LOOP_LOCK = threading.Lock()
_OCR_LOOP: asyncio.AbstractEventLoop | None = None
_OCR_THREAD: threading.Thread | None = None


def _get_ocr_loop() -> asyncio.AbstractEventLoop:
    """Keep a single warm background event loop thread to avoid recreating WinRT/asyncio loops per OCR call."""
    global _OCR_LOOP, _OCR_THREAD
    if _OCR_LOOP is not None and _OCR_THREAD is not None and _OCR_THREAD.is_alive():
        return _OCR_LOOP
    with _LOOP_LOCK:
        if _OCR_LOOP is not None and _OCR_THREAD is not None and _OCR_THREAD.is_alive():
            return _OCR_LOOP
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        t = threading.Thread(target=_runner, name="ControlMCPOCR", daemon=True)
        t.start()
        ready.wait(timeout=1.0)
        _OCR_LOOP = loop
        _OCR_THREAD = t
        return loop


def _create_ocr_engine(language: str | None) -> OcrEngine:
    key = language.strip() if language else None
    cached = _ENGINE_CACHE.get(key)
    if cached is not None:
        return cached

    if key:
        lang = Language(key)
        if not OcrEngine.is_language_supported(lang):
            # Resolve short/variant tags (e.g. 'en' -> 'en-US', 'ru-RU' -> 'ru') against installed packs
            key_l = key.lower()
            prefix = key_l.split("-")[0]
            matched_lang = None
            for avail in getattr(OcrEngine, "available_recognizer_languages", []) or []:
                tag_l = str(avail.language_tag).lower()
                if tag_l == key_l or tag_l.split("-")[0] == prefix:
                    matched_lang = avail
                    break
            if matched_lang is None:
                avail_tags = [str(a.language_tag) for a in (getattr(OcrEngine, "available_recognizer_languages", []) or [])]
                raise ValueError(
                    f"OCR language '{key}' is not installed in Windows (available: {avail_tags})"
                )
            lang = matched_lang
        engine = OcrEngine.try_create_from_language(lang)
        if engine is None:
            raise RuntimeError(f"Failed to initialize Windows OCR for '{key}'")
        _ENGINE_CACHE[key] = engine
        return engine

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("No Windows OCR language pack available for user profile")
    _ENGINE_CACHE[None] = engine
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
    fut = asyncio.run_coroutine_threadsafe(coro, _get_ocr_loop())
    return fut.result()


def _diff_compact_lines(prev_texts: list[str], curr_lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute added/removed OCR lines relative to previous snapshot for the same cache_key."""
    prev_set = set(prev_texts)
    curr_texts = [item["text"] for item in curr_lines]
    curr_set = set(curr_texts)
    added = [
        f"[{item['index']}] {item['text']} @ {item['center']['x']},{item['center']['y']}"
        for item in curr_lines
        if item["text"] not in prev_set
    ]
    removed = [txt for txt in prev_texts if txt not in curr_set]
    return {"added_lines": added, "removed_lines": removed, "changed": bool(added or removed)}


def _prepare_enhanced_ocr_image(img: Image.Image) -> tuple[Image.Image, float, float] | None:
    """Enhance low-contrast/colored-highlight crops via grayscale autocontrast + optional 2x upscale."""
    gray = img.convert("L")
    std_dev = float(ImageStat.Stat(gray).stddev[0])
    if std_dev < 3.5:
        return None
    enhanced = ImageOps.autocontrast(gray, cutoff=1)
    if max(img.width, img.height) <= 1800 and min(img.width, img.height) <= 450:
        new_w = max(1, img.width * 2)
        new_h = max(1, img.height * 2)
        enhanced = enhanced.resize((new_w, new_h), Image.Resampling.BICUBIC)
        return enhanced, img.width / new_w, img.height / new_h
    return enhanced, 1.0, 1.0


def ocr_image(
    img: Image.Image,
    origin_x: int = 0,
    origin_y: int = 0,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = False,
    cache_key: int = 0,
    diff_from_previous: bool = False,
    enhance_fallback: bool = True,
    force_enhance: bool = False,
) -> dict[str, Any]:
    """Run Windows OCR on a PIL image and map bounding boxes to virtual-screen coordinates."""
    t0 = time.perf_counter()
    used_enhanced = False
    if force_enhance:
        prep = _prepare_enhanced_ocr_image(img)
        if prep is not None:
            enh_img, esx, esy = prep
            full_text, raw_lines, (sx, sy) = _run_coro(_recognize_pil(enh_img, language))
            sx *= esx
            sy *= esy
            used_enhanced = True
            if not raw_lines:
                inv_text, inv_lines, (isx, isy) = _run_coro(_recognize_pil(ImageOps.invert(enh_img), language))
                if inv_lines:
                    full_text, raw_lines, sx, sy = inv_text, inv_lines, isx * esx, isy * esy
        else:
            full_text, raw_lines, (sx, sy) = _run_coro(_recognize_pil(img, language))
    else:
        full_text, raw_lines, (sx, sy) = _run_coro(_recognize_pil(img, language))
        if not raw_lines and enhance_fallback:
            prep = _prepare_enhanced_ocr_image(img)
            if prep is not None:
                enh_img, esx, esy = prep
                enh_text, enh_lines, (nsx, nsy) = _run_coro(_recognize_pil(enh_img, language))
                if enh_lines:
                    full_text, raw_lines, sx, sy = enh_text, enh_lines, nsx * esx, nsy * esy
                    used_enhanced = True
                else:
                    inv_text, inv_lines, (isx, isy) = _run_coro(
                        _recognize_pil(ImageOps.invert(enh_img), language)
                    )
                    if inv_lines:
                        full_text, raw_lines, sx, sy = inv_text, inv_lines, isx * esx, isy * esy
                        used_enhanced = True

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

    prev_texts = _PREV_COMPACT_TEXTS.get(cache_key, [])
    diff_info = _diff_compact_lines(prev_texts, lines_out) if diff_from_previous else None
    _PREV_COMPACT_TEXTS[cache_key] = [item["text"] for item in lines_out]
    _OCR_CACHE[cache_key] = lines_out
    elapsed = round((time.perf_counter() - t0) * 1000, 1)

    if diff_info is not None:
        out: dict[str, Any] = {
            "cache_key": cache_key,
            "line_count": len(lines_out),
            **diff_info,
            "elapsed_ms": elapsed,
        }
        if used_enhanced:
            out["enhanced"] = True
        return out

    if compact and not include_words:
        out = {
            "cache_key": cache_key,
            "line_count": len(lines_out),
            "lines_compact": compact_lines,
            "elapsed_ms": elapsed,
        }
        if used_enhanced:
            out["enhanced"] = True
        return out

    out = {
        "cache_key": cache_key,
        "text": full_text,
        "line_count": len(lines_out),
        "lines": lines_out,
        "elapsed_ms": elapsed,
    }
    if used_enhanced:
        out["enhanced"] = True
    return out


def ocr_screen(
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    hwnd: int | None = None,
    language: str | None = None,
    include_words: bool = False,
    compact: bool = True,
    capture_occluded: bool = False,
    diff_from_previous: bool = False,
) -> dict[str, Any]:
    """Capture screen/window/region in memory (WGC/PrintWindow/mss) and run fast Windows OCR."""
    img, origin_x, origin_y, _method = grab_window_or_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        capture_occluded=capture_occluded,
    )
    return ocr_image(
        img=img,
        origin_x=origin_x,
        origin_y=origin_y,
        language=language,
        include_words=include_words,
        compact=compact,
        cache_key=int(hwnd) if hwnd is not None else 0,
        diff_from_previous=diff_from_previous,
    )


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
    """Run tight OCR only within `radius_x` x `radius_y` around an anchor text or `(x, y)` coordinate."""
    if anchor_text:
        hit = find_text_center(
            text=anchor_text,
            hwnd=hwnd,
            monitor_id=monitor_id,
            language=language,
            capture_occluded=capture_occluded,
        )
        cx, cy = int(hit["x"]), int(hit["y"])
    elif x is not None and y is not None:
        cx, cy = int(x), int(y)
    else:
        raise ValueError("Provide either anchor_text or both x and y for ocr_near")

    rx = max(20, min(int(radius_x), 2000))
    ry = max(20, min(int(radius_y), 2000))
    if not anchor_text and not capture_occluded:
        # Grab only the tight region around (cx, cy) instead of capturing & cropping full screen
        direct_reg = {"left": cx - rx, "top": cy - ry, "width": rx * 2, "height": ry * 2}
        cropped, reg_ox, reg_oy, _ = grab_window_or_screen(
            monitor_id=monitor_id,
            region=direct_reg,
            hwnd=hwnd,
            capture_occluded=False,
        )
        res = ocr_image(
            img=cropped,
            origin_x=reg_ox,
            origin_y=reg_oy,
            language=language,
            compact=compact,
            cache_key=int(hwnd) if hwnd is not None else 0,
        )
        res["anchor"] = {"x": cx, "y": cy}
        res["region"] = {**direct_reg, "left": reg_ox, "top": reg_oy}
        return res

    img, origin_x, origin_y, _ = grab_window_or_screen(
        monitor_id=monitor_id,
        hwnd=hwnd,
        capture_occluded=capture_occluded,
    )
    crop_l = max(0, cx - rx - origin_x)
    crop_t = max(0, cy - ry - origin_y)
    crop_r = min(img.width, cx + rx - origin_x)
    crop_b = min(img.height, cy + ry - origin_y)
    if crop_r <= crop_l or crop_b <= crop_t:
        raise ValueError("Computed ocr_near region falls outside captured bounds")

    cropped = img.crop((crop_l, crop_t, crop_r, crop_b))
    res = ocr_image(
        img=cropped,
        origin_x=origin_x + crop_l,
        origin_y=origin_y + crop_t,
        language=language,
        compact=compact,
        cache_key=int(hwnd) if hwnd is not None else 0,
    )
    res["anchor"] = {"x": cx, "y": cy}
    res["region"] = {
        "left": origin_x + crop_l,
        "top": origin_y + crop_t,
        "width": crop_r - crop_l,
        "height": crop_b - crop_t,
    }
    return res


def get_cached_ocr_point(cache_key: int, ocr_index: int) -> tuple[int, int]:
    """Resolve a previously returned `[idx]` OCR line into physical screen (x, y) coordinates."""
    lines = _OCR_CACHE.get(cache_key)
    if not lines:
        raise LookupError(f"No cached OCR snapshot for cache_key={cache_key}; call desktop_ocr first")
    if ocr_index < 0 or ocr_index >= len(lines):
        raise IndexError(f"ocr_index={ocr_index} out of range 0..{len(lines) - 1}")
    c = lines[ocr_index]["center"]
    return int(c["x"]), int(c["y"])


def _extract_text_matches(res: dict[str, Any], needle: str, match_case: bool) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for line in res["lines"]:
        line_txt = line["text"] if match_case else line["text"].lower()
        if needle in line_txt:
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
    return matches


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
    """Find the screen center (x, y) of visible text using fast Windows OCR (with contrast-enhanced retry)."""
    needle = text if match_case else text.lower()
    if not needle.strip():
        raise ValueError("text must not be empty")

    img, origin_x, origin_y, _ = grab_window_or_screen(
        monitor_id=monitor_id,
        region=region,
        hwnd=hwnd,
        capture_occluded=capture_occluded,
    )
    ckey = int(hwnd) if hwnd is not None else 0
    res = ocr_image(
        img=img,
        origin_x=origin_x,
        origin_y=origin_y,
        language=language,
        include_words=True,
        compact=False,
        cache_key=ckey,
    )
    matches = _extract_text_matches(res, needle, match_case)
    if (index < 0 or index >= len(matches)) and not res.get("enhanced"):
        enh_res = ocr_image(
            img=img,
            origin_x=origin_x,
            origin_y=origin_y,
            language=language,
            include_words=True,
            compact=False,
            cache_key=ckey,
            force_enhance=True,
        )
        enh_matches = _extract_text_matches(enh_res, needle, match_case)
        if len(enh_matches) > len(matches):
            res = enh_res
            matches = enh_matches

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
        interruptible_sleep(poll_s)


def wait_for_text_gone(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    timeout_ms: int = 8000,
    poll_ms: int = 250,
    match_case: bool = False,
    capture_occluded: bool = False,
) -> dict[str, Any]:
    """Poll OCR until target text disappears from a window or screen region."""
    deadline = time.perf_counter() + max(0.1, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.08, min(poll_ms, 2000) / 1000.0)
    start = time.perf_counter()
    while True:
        try:
            find_text_center(
                text=text,
                hwnd=hwnd,
                monitor_id=monitor_id,
                region=region,
                match_case=match_case,
                index=0,
                capture_occluded=capture_occluded,
            )
        except LookupError:
            return {
                "gone": True,
                "text": text,
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
            }
        if time.perf_counter() >= deadline:
            return {
                "gone": False,
                "text": text,
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
            }
        interruptible_sleep(poll_s)


def scroll_until_text(
    text: str,
    x: int | None = None,
    y: int | None = None,
    clicks_per_step: int = -5,
    max_scrolls: int = 10,
    settle_ms: int = 180,
    horizontal: bool = False,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    match_case: bool = False,
    capture_occluded: bool = False,
    click: bool = False,
    offset_x: int = 0,
    offset_y: int = 0,
) -> dict[str, Any]:
    """Scroll repeatedly until `text` becomes visible via OCR, optionally clicking it with optional offset."""
    from .input_ctrl import mouse_click, mouse_scroll
    from .overlay import check_abort

    steps = max(1, min(int(max_scrolls), 30))
    settle_s = max(0.05, min(int(settle_ms), 2000) / 1000.0)
    for i in range(steps + 1):
        check_abort()
        try:
            hit = find_text_center(
                text=text,
                hwnd=hwnd,
                monitor_id=monitor_id,
                region=region,
                language=language,
                match_case=match_case,
                index=0,
                capture_occluded=capture_occluded,
            )
            tx, ty = int(hit["x"]) + int(offset_x), int(hit["y"]) + int(offset_y)
            out: dict[str, Any] = {"found": True, "scrolls_done": i, **hit, "x": tx, "y": ty}
            if click:
                out.update(mouse_click(x=tx, y=ty))
            return out
        except LookupError:
            pass
        if i < steps:
            mouse_scroll(clicks=clicks_per_step, x=x, y=y, horizontal=horizontal)
            interruptible_sleep(settle_s)
    return {"found": False, "text": text, "scrolls_done": steps}
