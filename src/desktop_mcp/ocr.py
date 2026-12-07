"""Fast in-process Windows Media OCR returning compact indexed or full screen-coordinate boxes.

By default two recognizers run side by side (the profile language and English/Russian),
because the Russian engine alone misreads many English interface words and vice versa.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from difflib import SequenceMatcher
import hashlib
import itertools
import re
import threading
import time
from typing import Any

from PIL import Image, ImageOps, ImageStat
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

from .overlay import check_abort, interruptible_sleep
from .screen import grab_window_or_screen

_SNAPSHOTS: OrderedDict[int, dict[str, Any]] = OrderedDict()  # id -> {"key", "lines"}
_LATEST: dict[int, int] = {}  # cache_key (hwnd or 0) -> snapshot id
_PREV_TEXTS: dict[tuple[Any, ...], list[str]] = {}
_SNAPSHOT_IDS = itertools.count(1)
_MAX_SNAPSHOTS = 32

_ENGINE_CACHE: dict[str | None, OcrEngine] = {}
_AUTO_TAGS: list[str] | None = None
_LOOP_LOCK = threading.Lock()
_OCR_LOOP: asyncio.AbstractEventLoop | None = None
_OCR_THREAD: threading.Thread | None = None

# Cyrillic letters that look like Latin ones, folded to Latin for matching only.
_HOMOGLYPHS = str.maketrans("аеёкмнорстухвАВЕЁКМНОРСТУХ", "aeekmhopctyxbABEEKMHOPCTYX")
# Letters the Russian engine never produces when it misreads Latin text.
_CERTAINLY_CYRILLIC = set("бджзийлцчшщъыьэюя")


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


def _available_tags() -> list[str]:
    return [str(a.language_tag) for a in (getattr(OcrEngine, "available_recognizer_languages", []) or [])]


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
                raise ValueError(
                    f"OCR language '{key}' is not installed in Windows (available: {_available_tags()})"
                )
            lang = matched_lang
        engine = OcrEngine.try_create_from_language(lang)
        if engine is None:
            raise RuntimeError(f"Failed to initialize Windows OCR for '{key}'")
    else:
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("No Windows OCR language pack available for user profile")
    _ENGINE_CACHE[key] = engine
    return engine


def _languages_for(language: str | None) -> list[str | None]:
    """`None`/'auto' → the profile recognizer plus an English or Russian companion."""
    global _AUTO_TAGS
    if language and language.strip().lower() != "auto":
        return [language]
    if _AUTO_TAGS is None:
        primary = str(_create_ocr_engine(None).recognizer_language.language_tag)
        companion_prefix = "ru" if primary.lower().startswith("en") else "en"
        companion = next(
            (t for t in _available_tags() if t.lower().split("-")[0] == companion_prefix), None
        )
        _AUTO_TAGS = [primary] + ([companion] if companion and companion != primary else [])
    return list(_AUTO_TAGS)


async def _recognize_pil(img: Image.Image, language: str | None) -> list[list[dict[str, Any]]]:
    """Return lines of words with boxes in the pixel space of `img`."""
    engine = _create_ocr_engine(language)
    max_dim = int(getattr(OcrEngine, "max_image_dimension", 10000))
    orig_w, orig_h = img.size
    sx = sy = 1.0

    work_img = img
    if max(orig_w, orig_h) > max_dim:
        ratio = max_dim / max(orig_w, orig_h)
        new_w = max(1, round(orig_w * ratio))
        new_h = max(1, round(orig_h * ratio))
        work_img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        sx = orig_w / new_w
        sy = orig_h / new_h

    if work_img.mode != "RGBA":
        work_img = work_img.convert("RGBA")

    sb = SoftwareBitmap(BitmapPixelFormat.BGRA8, work_img.width, work_img.height)
    dw = DataWriter()
    dw.write_bytes(work_img.tobytes("raw", "BGRA"))
    sb.copy_from_buffer(dw.detach_buffer())

    res = await engine.recognize_async(sb)
    lines: list[list[dict[str, Any]]] = []
    for line in res.lines:
        words = []
        for word in line.words:
            rect = word.bounding_rect
            words.append(
                {
                    "text": word.text,
                    "box": (
                        rect.x * sx,
                        rect.y * sy,
                        (rect.x + rect.width) * sx,
                        (rect.y + rect.height) * sy,
                    ),
                }
            )
        if words:
            lines.append(words)
    return lines


async def _recognize_all(img: Image.Image, languages: list[str | None]) -> list[list[list[dict[str, Any]]]]:
    return list(await asyncio.gather(*(_recognize_pil(img, tag) for tag in languages)))


def _run_coro(coro: Any) -> Any:
    return asyncio.run_coroutine_threadsafe(coro, _get_ocr_loop()).result()


# --- merging two recognizers -------------------------------------------------------------


def _union(boxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Intersection area as a fraction of the smaller box."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return width * height / max(smaller, 1.0)


def _looks_like_english(word: str) -> bool:
    letters = word.strip(".,:;!?()[]\"'…&-—")
    if not letters or not letters.isascii() or not letters.isalpha():
        return False
    return letters.islower() or letters.isupper() or letters.istitle()


def _prefer_cyrillic(cyr: str, latin: str) -> bool:
    letters = [c for c in cyr.lower() if c.isalpha()]
    if not letters or any(c.isascii() for c in letters):
        return False
    if any(c in _CERTAINLY_CYRILLIC for c in letters):
        return True
    return not _looks_like_english(latin)


def _merge_lines(
    cyr_lines: list[list[dict[str, Any]]], latin_lines: list[list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Combine both readings. Each line keeps the rejected reading as `alt` for text search."""
    merged: list[dict[str, Any]] = []
    used: set[int] = set()
    latin_boxes = [_union([w["box"] for w in line]) for line in latin_lines]
    for cyr in cyr_lines:
        box = _union([w["box"] for w in cyr])
        partners = [i for i, other in enumerate(latin_boxes) if i not in used and _overlap(box, other) > 0.5]
        used.update(partners)
        latin_words = [w for i in partners for w in latin_lines[i]]
        words: list[dict[str, Any]] = []
        for word in cyr:
            match = max(latin_words, key=lambda w: _overlap(w["box"], word["box"]), default=None)
            if match is None or _overlap(match["box"], word["box"]) < 0.5:
                words.append(word)
            else:
                words.append(word if _prefer_cyrillic(word["text"], match["text"]) else match)
        deduped = [w for i, w in enumerate(words) if i == 0 or w is not words[i - 1]]
        merged.append({"words": deduped, "alt": [v for v in (cyr, latin_words) if v]})
    merged.extend({"words": line, "alt": []} for i, line in enumerate(latin_lines) if i not in used)
    merged.sort(key=lambda ln: (round(_union([w["box"] for w in ln["words"]])[1] / 8), ln["words"][0]["box"][0]))
    return merged


def _recognize(img: Image.Image, languages: list[str | None]) -> list[dict[str, Any]]:
    results = _run_coro(_recognize_all(img, languages))
    if len(results) == 1:
        return [{"words": line, "alt": []} for line in results[0]]
    is_cyr = [str(tag or "").lower().startswith("ru") for tag in languages]
    cyr_index = is_cyr.index(True) if any(is_cyr) else 0
    return _merge_lines(results[cyr_index], results[1 - cyr_index])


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


def _read_lines(
    img: Image.Image, language: str | None, enhance_fallback: bool = True, force_enhance: bool = False
) -> tuple[list[dict[str, Any]], bool]:
    """OCR with the contrast-enhanced (and inverted) fallback. Boxes are in `img` pixels."""
    languages = _languages_for(language)
    if not force_enhance:
        lines = _recognize(img, languages)
        if lines or not enhance_fallback:
            return lines, False
    prep = _prepare_enhanced_ocr_image(img)
    if prep is None:
        return (_recognize(img, languages), False) if force_enhance else ([], False)
    enhanced, sx, sy = prep
    lines = _recognize(enhanced, languages) or _recognize(ImageOps.invert(enhanced), languages)
    for line in lines:
        seen: set[int] = set()
        for words in (line["words"], *line["alt"]):
            for word in words:
                if id(word) not in seen:
                    seen.add(id(word))
                    x0, y0, x1, y1 = word["box"]
                    word["box"] = (x0 * sx, y0 * sy, x1 * sx, y1 * sy)
    return lines, True


# --- public OCR --------------------------------------------------------------------------


def _screen_rect(words: list[dict[str, Any]], origin_x: int, origin_y: int) -> dict[str, int]:
    x0, y0, x1, y1 = _union([w["box"] for w in words])
    return {
        "left": origin_x + round(x0),
        "top": origin_y + round(y0),
        "right": origin_x + round(x1),
        "bottom": origin_y + round(y1),
    }


def _center(rect: dict[str, int]) -> dict[str, int]:
    return {"x": (rect["left"] + rect["right"]) // 2, "y": (rect["top"] + rect["bottom"]) // 2}


def _store_snapshot(cache_key: int, lines: list[dict[str, Any]]) -> int:
    snapshot_id = next(_SNAPSHOT_IDS)
    _SNAPSHOTS[snapshot_id] = {"key": cache_key, "lines": lines}
    _LATEST[cache_key] = snapshot_id
    while len(_SNAPSHOTS) > _MAX_SNAPSHOTS:
        _SNAPSHOTS.popitem(last=False)
    return snapshot_id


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
    raw_lines, used_enhanced = _read_lines(img, language, enhance_fallback, force_enhance)

    lines_out: list[dict[str, Any]] = []
    compact_lines: list[str] = []
    for idx, line in enumerate(raw_lines):
        words = line["words"]
        rect = _screen_rect(words, origin_x, origin_y)
        center = _center(rect)
        entry: dict[str, Any] = {
            "index": idx,
            "text": " ".join(w["text"] for w in words),
            "center": center,
            "rect": rect,
        }
        if include_words:
            entry["words"] = [
                {"text": w["text"], **_center(_screen_rect([w], origin_x, origin_y))} for w in words
            ]
        lines_out.append(entry)
        compact_lines.append(f"[{idx}] {entry['text']} @ {center['x']},{center['y']}")

    snapshot_id = _store_snapshot(cache_key, lines_out)
    diff_key = (cache_key, origin_x, origin_y, img.size)
    out: dict[str, Any] = {"cache_key": cache_key, "snapshot_id": snapshot_id, "line_count": len(lines_out)}
    if diff_from_previous:
        previous = _PREV_TEXTS.get(diff_key, [])
        current = {item["text"] for item in lines_out}
        out["added_lines"] = [
            compact_lines[i] for i, item in enumerate(lines_out) if item["text"] not in set(previous)
        ]
        out["removed_lines"] = [text for text in previous if text not in current]
        out["changed"] = bool(out["added_lines"] or out["removed_lines"])
    elif compact and not include_words:
        out["lines_compact"] = compact_lines
    else:
        out["text"] = "\n".join(item["text"] for item in lines_out)
        out["lines"] = lines_out
    _PREV_TEXTS[diff_key] = [item["text"] for item in lines_out]
    out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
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
            monitor_id=monitor_id, region=direct_reg, hwnd=hwnd, capture_occluded=False
        )
        region_out = {**direct_reg, "left": reg_ox, "top": reg_oy}
    else:
        img, origin_x, origin_y, _ = grab_window_or_screen(
            monitor_id=monitor_id, hwnd=hwnd, capture_occluded=capture_occluded
        )
        crop_l = max(0, cx - rx - origin_x)
        crop_t = max(0, cy - ry - origin_y)
        crop_r = min(img.width, cx + rx - origin_x)
        crop_b = min(img.height, cy + ry - origin_y)
        if crop_r <= crop_l or crop_b <= crop_t:
            raise ValueError("Computed ocr_near region falls outside captured bounds")
        cropped = img.crop((crop_l, crop_t, crop_r, crop_b))
        reg_ox, reg_oy = origin_x + crop_l, origin_y + crop_t
        region_out = {"left": reg_ox, "top": reg_oy, "width": crop_r - crop_l, "height": crop_b - crop_t}

    res = ocr_image(
        img=cropped,
        origin_x=reg_ox,
        origin_y=reg_oy,
        language=language,
        compact=compact,
        cache_key=int(hwnd) if hwnd is not None else 0,
    )
    res["anchor"] = {"x": cx, "y": cy}
    res["region"] = region_out
    return res


def get_cached_ocr_point(cache_key: int, ocr_index: int, snapshot_id: int | None = None) -> tuple[int, int]:
    """Resolve an `[idx]` line of an OCR result into screen (x, y).

    Without `snapshot_id` the latest explicit OCR of that window is used. Text searches and
    waits never replace it.
    """
    wanted = snapshot_id if snapshot_id is not None else _LATEST.get(cache_key)
    snapshot = _SNAPSHOTS.get(wanted) if wanted is not None else None
    if not snapshot or not snapshot["lines"]:
        raise LookupError(
            f"No cached OCR snapshot (cache_key={cache_key}, snapshot_id={snapshot_id}); call desktop_ocr first"
        )
    lines = snapshot["lines"]
    if ocr_index < 0 or ocr_index >= len(lines):
        raise IndexError(f"ocr_index={ocr_index} out of range 0..{len(lines) - 1}")
    center = lines[ocr_index]["center"]
    return int(center["x"]), int(center["y"])


# --- text search -------------------------------------------------------------------------


def _fold(text: str, match_case: bool) -> str:
    folded = text.translate(_HOMOGLYPHS)
    return folded if match_case else folded.lower()


def _matches_in_words(words: list[dict[str, Any]], needle: str, match_case: bool, fuzzy: bool) -> list[list[dict[str, Any]]]:
    """Runs of consecutive words that contain `needle` (already folded, single spaces)."""
    folded = [_fold(w["text"], match_case) for w in words]
    joined = " ".join(folded)
    spans: list[tuple[int, int]] = []
    start = 0
    for part in folded:
        spans.append((start, start + len(part)))
        start += len(part) + 1

    found: list[list[dict[str, Any]]] = []
    for match in re.finditer(re.escape(needle), joined):
        run = [w for w, (a, b) in zip(words, spans, strict=True) if a < match.end() and b > match.start()]
        if run:
            found.append(run)
    if found or not fuzzy or len(needle) < 6:
        return found

    size = needle.count(" ") + 1
    for i in range(len(words) - size + 1):
        candidate = " ".join(folded[i : i + size])
        if abs(len(candidate) - len(needle)) <= 2 and SequenceMatcher(None, needle, candidate).ratio() >= 0.84:
            found.append(words[i : i + size])
    return found


def _find_in_lines(
    lines: list[dict[str, Any]], text: str, origin_x: int, origin_y: int, match_case: bool, fuzzy: bool
) -> list[dict[str, Any]]:
    needle = " ".join(_fold(text, match_case).split())
    results: list[dict[str, Any]] = []
    # Exact hits first across every reading; fuzzy only when nothing matched exactly.
    for use_fuzzy in (False, True) if fuzzy else (False,):
        for line in lines:
            for words in (line["words"], *line["alt"]):
                for run in _matches_in_words(words, needle, match_case, use_fuzzy):
                    center = _center(_screen_rect(run, origin_x, origin_y))
                    if any(abs(center["x"] - r["x"]) < 12 and abs(center["y"] - r["y"]) < 12 for r in results):
                        continue
                    results.append({"text": " ".join(w["text"] for w in run), **center})
        if results:
            break
    return results


def find_text_center(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    language: str | None = None,
    match_case: bool = False,
    index: int = 0,
    capture_occluded: bool = False,
    fuzzy: bool = True,
    enhance: bool = True,
    frame: tuple[Image.Image, int, int] | None = None,
) -> dict[str, Any]:
    """Find the screen center of the matched words (with a contrast-enhanced retry)."""
    if not text.strip():
        raise ValueError("text must not be empty")
    t0 = time.perf_counter()
    if frame is None:
        img, origin_x, origin_y, _ = grab_window_or_screen(
            monitor_id=monitor_id, region=region, hwnd=hwnd, capture_occluded=capture_occluded
        )
    else:
        img, origin_x, origin_y = frame

    lines, enhanced = _read_lines(img, language, enhance_fallback=enhance)
    matches = _find_in_lines(lines, text, origin_x, origin_y, match_case, fuzzy)
    if enhance and not enhanced and not 0 <= index < len(matches):
        retry_lines, _ = _read_lines(img, language, force_enhance=True)
        retry = _find_in_lines(retry_lines, text, origin_x, origin_y, match_case, fuzzy)
        if len(retry) > len(matches):
            matches = retry

    if not 0 <= index < len(matches):
        raise LookupError(f"Text {text!r} (index={index}) not found via OCR (matches={len(matches)})")
    return {**matches[index], "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}


def first_visible_text(
    texts: list[str],
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    capture_occluded: bool = False,
) -> str | None:
    """Return the first of `texts` that is on screen, reading the screen once."""
    img, origin_x, origin_y, _ = grab_window_or_screen(
        monitor_id=monitor_id, region=region, hwnd=hwnd, capture_occluded=capture_occluded
    )
    lines, _ = _read_lines(img, None)
    return next((t for t in texts if _find_in_lines(lines, t, origin_x, origin_y, False, True)), None)


def _grab_with_digest(**grab: Any) -> tuple[tuple[Image.Image, int, int], bytes]:
    img, origin_x, origin_y, _ = grab_window_or_screen(**grab)
    return (img, origin_x, origin_y), hashlib.blake2b(img.tobytes(), digest_size=16).digest()


def wait_for_text(
    text: str,
    hwnd: int | None = None,
    monitor_id: int = 1,
    region: dict[str, int] | None = None,
    timeout_ms: int = 8000,
    poll_ms: int = 250,
    match_case: bool = False,
    capture_occluded: bool = False,
    language: str | None = None,
) -> dict[str, Any]:
    """Poll until text appears. OCR runs only when the picture changed.

    A new frame gets the quick pass; once it has settled (or time is up) it also gets the
    enhanced pass, once.
    """
    start = time.perf_counter()
    deadline = start + max(0.1, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.08, min(poll_ms, 2000) / 1000.0)
    last_digest: bytes | None = None
    enhanced_done = False
    while True:
        check_abort()
        frame, digest = _grab_with_digest(
            monitor_id=monitor_id, region=region, hwnd=hwnd, capture_occluded=capture_occluded
        )
        expired = time.perf_counter() >= deadline
        changed = digest != last_digest
        if changed:
            enhanced_done = False
        if changed or not enhanced_done:
            enhance = not changed or expired
            try:
                hit = find_text_center(
                    text=text, match_case=match_case, language=language, enhance=enhance, frame=frame
                )
                return {
                    "found": True,
                    "text": hit["text"],
                    "x": hit["x"],
                    "y": hit["y"],
                    "elapsed_ms": round((time.perf_counter() - start) * 1000),
                }
            except LookupError:
                enhanced_done = enhance
        last_digest = digest
        if expired:
            return {"found": False, "text": text, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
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
    language: str | None = None,
) -> dict[str, Any]:
    """Poll until text disappears (exact matching only, so look-alikes do not keep it "visible")."""
    start = time.perf_counter()
    deadline = start + max(0.1, min(timeout_ms, 20000) / 1000.0)
    poll_s = max(0.08, min(poll_ms, 2000) / 1000.0)
    last_digest: bytes | None = None
    while True:
        check_abort()
        frame, digest = _grab_with_digest(
            monitor_id=monitor_id, region=region, hwnd=hwnd, capture_occluded=capture_occluded
        )
        if digest != last_digest:
            try:
                find_text_center(text=text, match_case=match_case, language=language, fuzzy=False, frame=frame)
            except LookupError:
                return {"gone": True, "text": text, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
            last_digest = digest
        if time.perf_counter() >= deadline:
            return {"gone": False, "text": text, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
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
