"""Audit logging and optional environment-configured guardrails."""

from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

logger = logging.getLogger("desktop_mcp")

_SAFETY_STATE: dict[str, Any] = {
    "protect_chat": None,  # None => read DESKTOP_MCP_PROTECT_CHAT env
    "protected_hwnds": set(),
    "protected_regions": [],  # list of (left, top, right, bottom)
    "confirm_dangerous": None,  # None => read DESKTOP_MCP_CONFIRM_DANGEROUS env
}

DANGEROUS_HOTKEYS: set[frozenset[str]] = {
    frozenset({"alt", "f4"}),
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "alt", "del"}),
    frozenset({"shift", "delete"}),
    frozenset({"shift", "del"}),
    frozenset({"win", "l"}),
    frozenset({"lwin", "l"}),
}


def configure_logging() -> None:
    """Route all server logs strictly to stderr (and optional log file) to protect stdio JSON-RPC."""
    if logger.handlers:
        return
    level_name = os.environ.get("DESKTOP_MCP_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(fmt)
    logger.addHandler(stderr_handler)

    log_file = os.environ.get("DESKTOP_MCP_LOG_FILE", "").strip()
    if log_file:
        path = Path(log_file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setFormatter(fmt)
        logger.addHandler(file_handler)

    logger.propagate = False


def is_dry_run() -> bool:
    """Return True if DESKTOP_MCP_DRY_RUN=1/true/yes."""
    return os.environ.get("DESKTOP_MCP_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}


def check_process_allowed(process_name: str) -> None:
    """Enforce optional DESKTOP_MCP_BLOCKED_PROCESSES / DESKTOP_MCP_ALLOWED_PROCESSES if configured."""
    proc = process_name.lower().strip()
    blocked_raw = os.environ.get("DESKTOP_MCP_BLOCKED_PROCESSES", "").strip()
    if blocked_raw and proc:
        blocked = {p.strip().lower() for p in blocked_raw.split(",") if p.strip()}
        if proc in blocked:
            raise PermissionError(f"Process '{process_name}' is blocked by DESKTOP_MCP_BLOCKED_PROCESSES")

    allowed_raw = os.environ.get("DESKTOP_MCP_ALLOWED_PROCESSES", "").strip()
    if allowed_raw and proc:
        allowed = {p.strip().lower() for p in allowed_raw.split(",") if p.strip()}
        if proc not in allowed:
            raise PermissionError(f"Process '{process_name}' is not in DESKTOP_MCP_ALLOWED_PROCESSES")


def audit_action(tool_name: str, details: dict[str, Any]) -> None:
    """Log executed desktop actions cleanly to stderr / log file."""
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": tool_name,
        "dry_run": is_dry_run(),
        **details,
    }
    logger.info("ACTION %s", json.dumps(payload, ensure_ascii=False))


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _parse_env_regions() -> list[tuple[int, int, int, int]]:
    raw = os.environ.get("DESKTOP_MCP_PROTECTED_REGION", "").strip()
    if not raw:
        return []
    regions: list[tuple[int, int, int, int]] = []
    for chunk in raw.split(";"):
        parts = [p.strip() for p in chunk.split(",") if p.strip()]
        if len(parts) == 4:
            l, t, r, b = (int(p) for p in parts)
            regions.append((l, t, r, b))
    return regions


def configure_safety_policy(
    protect_chat: bool | None = None,
    protected_hwnds: list[int] | None = None,
    protected_regions: list[dict[str, int]] | None = None,
    confirm_dangerous: bool | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Configure runtime protected windows/regions and dangerous hotkey guardrails."""
    if clear:
        _SAFETY_STATE["protect_chat"] = None
        _SAFETY_STATE["protected_hwnds"] = set()
        _SAFETY_STATE["protected_regions"] = []
        _SAFETY_STATE["confirm_dangerous"] = None

    if protect_chat is not None:
        _SAFETY_STATE["protect_chat"] = bool(protect_chat)
    if protected_hwnds is not None:
        _SAFETY_STATE["protected_hwnds"] = {int(h) for h in protected_hwnds}
    if protected_regions is not None:
        parsed: list[tuple[int, int, int, int]] = []
        for reg in protected_regions:
            l = int(reg["left"])
            t = int(reg["top"])
            r = int(reg["right"]) if "right" in reg else l + int(reg["width"])
            b = int(reg["bottom"]) if "bottom" in reg else t + int(reg["height"])
            parsed.append((l, t, r, b))
        _SAFETY_STATE["protected_regions"] = parsed
    if confirm_dangerous is not None:
        _SAFETY_STATE["confirm_dangerous"] = bool(confirm_dangerous)

    return get_safety_policy()


def get_safety_policy() -> dict[str, Any]:
    """Return current active safety policy (merging runtime config and environment)."""
    pc = _SAFETY_STATE["protect_chat"]
    cd = _SAFETY_STATE["confirm_dangerous"]
    regions = list(_SAFETY_STATE["protected_regions"]) or _parse_env_regions()
    return {
        "dry_run": is_dry_run(),
        "protect_chat": _env_flag("DESKTOP_MCP_PROTECT_CHAT") if pc is None else pc,
        "protected_hwnds": sorted(_SAFETY_STATE["protected_hwnds"]),
        "protected_regions": [
            {"left": l, "top": t, "right": r, "bottom": b} for l, t, r, b in regions
        ],
        "confirm_dangerous": _env_flag("DESKTOP_MCP_CONFIRM_DANGEROUS") if cd is None else cd,
    }


def check_point_allowed(x: int | None, y: int | None) -> None:
    """Reject mouse clicks/drags targeting protected screen regions or protected chat windows."""
    if x is None or y is None:
        return
    policy = get_safety_policy()
    for reg in policy["protected_regions"]:
        if reg["left"] <= x < reg["right"] and reg["top"] <= y < reg["bottom"]:
            raise PermissionError(
                f"Point ({x}, {y}) falls inside protected region {reg}"
            )

    protected_hwnds = set(policy["protected_hwnds"])
    if policy["protect_chat"]:
        from .uia import find_antigravity_window

        chat = find_antigravity_window()
        if chat:
            protected_hwnds.add(int(chat["hwnd"]))

    if protected_hwnds:
        from .winapi import GA_ROOT, POINT, get_window_rect, user32

        root = int(user32.GetAncestor(user32.WindowFromPoint(POINT(int(x), int(y))), GA_ROOT) or 0)
        if root in protected_hwnds:
            raise PermissionError(f"Point ({x}, {y}) hits protected window hwnd={root}")
        for hwnd in protected_hwnds:
            try:
                l, t, r, b = get_window_rect(hwnd)
            except OSError:
                continue
            if l <= x < r and t <= y < b and root == 0:
                raise PermissionError(f"Point ({x}, {y}) overlaps protected window hwnd={hwnd}")


def check_hotkey_allowed(keys: list[str], confirm_dangerous: bool = False) -> None:
    """Block dangerous shortcuts (Alt+F4, Shift+Delete, Win+L) when confirm_dangerous policy is on."""
    policy = get_safety_policy()
    if not policy["confirm_dangerous"] or confirm_dangerous:
        return
    norm = frozenset(k.lower().strip() for k in keys if str(k).strip())
    if norm in DANGEROUS_HOTKEYS:
        raise PermissionError(
            f"Hotkey {keys!r} requires confirm_dangerous=True while confirm_dangerous policy is active"
        )
