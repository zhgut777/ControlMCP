"""Audit logging and environment/runtime guardrails.

Environment variables define the floor: the agent may tighten the policy at runtime,
but can never switch off something the user enabled in `mcp_config.json`.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import time
from typing import Any

logger = logging.getLogger("desktop_mcp")

_DEFAULT_LOG_PATH = Path.home() / ".desktop_mcp" / "server.log"
_ACTIVE_LOG_PATH: Path | None = None
_CHAT_HWND_CACHE: tuple[Any, int | None, float] | None = None  # (finder_fn, hwnd, cached_at)
_CHAT_CACHE_TTL_S = 4.0

_SAFETY_STATE: dict[str, Any] = {
    "protect_chat": False,
    "protected_hwnds": set(),
    "protected_regions": [],  # list of (left, top, right, bottom)
    "confirm_dangerous": False,
}

# Left/right variants collapse to the generic virtual key before comparison.
_VK_CANON = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12, 0x5C: 0x5B}
DANGEROUS_HOTKEYS: tuple[frozenset[int], ...] = (
    frozenset({0x12, 0x73}),  # Alt+F4
    frozenset({0x11, 0x12, 0x2E}),  # Ctrl+Alt+Delete
    frozenset({0x10, 0x2E}),  # Shift+Delete
    frozenset({0x5B, 0x4C}),  # Win+L
)


def get_log_file_path() -> Path | None:
    """Resolve the active server log path (defaults to ~/.desktop_mcp/server.log unless disabled)."""
    env_val = os.environ.get("DESKTOP_MCP_LOG_FILE")
    if env_val is not None:
        cleaned = env_val.strip()
        if cleaned.lower() in {"", "0", "none", "off", "false"}:
            return None
        return Path(cleaned).expanduser()
    return _DEFAULT_LOG_PATH


def configure_logging() -> None:
    """Route all server logs strictly to stderr and a rotating file log to protect stdio JSON-RPC."""
    global _ACTIVE_LOG_PATH
    if logger.handlers:
        return
    level_name = os.environ.get("DESKTOP_MCP_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(fmt)
    logger.addHandler(stderr_handler)

    log_path = get_log_file_path()
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(fmt)
            logger.addHandler(file_handler)
            _ACTIVE_LOG_PATH = log_path
        except OSError:
            _ACTIVE_LOG_PATH = None

    logger.propagate = False


def read_recent_logs(lines: int = 80, level: str | None = None) -> dict[str, Any]:
    """Read the last `lines` entries from the active ControlMCP server log file."""
    path = _ACTIVE_LOG_PATH or get_log_file_path()
    n = max(1, min(int(lines), 500))
    if path is None or not path.exists():
        return {"log_file": str(path) if path else None, "exists": False, "line_count": 0, "lines": []}
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if level:
        needle = f"[{level.strip().upper()}]"
        raw_lines = [ln for ln in raw_lines if needle in ln]
    tail = raw_lines[-n:]
    return {
        "log_file": str(path),
        "exists": True,
        "total_lines": len(raw_lines),
        "line_count": len(tail),
        "lines": tail,
    }


def log_tool_error(tool_name: str, exc: BaseException, details: dict[str, Any] | None = None) -> None:
    """Record structured tool failures to stderr and the rotating server log."""
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": tool_name,
        "error_type": type(exc).__name__,
        "error": str(exc),
        **(details or {}),
    }
    logger.error("ERROR %s", json.dumps(payload, ensure_ascii=False, default=str))


def audit_action(tool_name: str, details: dict[str, Any]) -> None:
    """Log executed desktop actions cleanly to stderr / log file."""
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": tool_name,
        "dry_run": is_dry_run(),
        **details,
    }
    logger.info("ACTION %s", json.dumps(payload, ensure_ascii=False, default=str))


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def is_dry_run() -> bool:
    """Return True if DESKTOP_MCP_DRY_RUN=1/true/yes."""
    return _env_flag("DESKTOP_MCP_DRY_RUN")


# --- process allow / block lists ---------------------------------------------------------


def _normalize_process(name: str) -> str:
    base = str(name).strip().strip('"').replace("/", "\\").rsplit("\\", 1)[-1].lower()
    if base and not base.endswith(".exe"):
        base += ".exe"
    return base


def _process_set(env_name: str) -> set[str]:
    raw = os.environ.get(env_name, "")
    return {_normalize_process(p) for p in raw.split(",") if p.strip()}


def process_rules_active() -> bool:
    return bool(_process_set("DESKTOP_MCP_BLOCKED_PROCESSES") or _process_set("DESKTOP_MCP_ALLOWED_PROCESSES"))


def is_process_allowed(process_name: str) -> bool:
    proc = _normalize_process(process_name)
    if proc and proc in _process_set("DESKTOP_MCP_BLOCKED_PROCESSES"):
        return False
    allowed = _process_set("DESKTOP_MCP_ALLOWED_PROCESSES")
    return not allowed or proc in allowed


def check_process_allowed(process_name: str) -> None:
    """Enforce DESKTOP_MCP_BLOCKED_PROCESSES / DESKTOP_MCP_ALLOWED_PROCESSES.

    With an allow list configured an unknown (empty) process name is rejected.
    """
    proc = _normalize_process(process_name)
    if proc and proc in _process_set("DESKTOP_MCP_BLOCKED_PROCESSES"):
        raise PermissionError(f"Process '{process_name}' is blocked by DESKTOP_MCP_BLOCKED_PROCESSES")
    allowed = _process_set("DESKTOP_MCP_ALLOWED_PROCESSES")
    if allowed and proc not in allowed:
        raise PermissionError(
            f"Process '{process_name or '<unknown>'}' is not in DESKTOP_MCP_ALLOWED_PROCESSES"
        )


def check_window_process(hwnd: int | None) -> None:
    """Apply process rules to a window (defaults to the foreground window)."""
    if not process_rules_active():
        return
    from .winapi import get_process_name, get_window_pid, user32

    target = hwnd if hwnd is not None else int(user32.GetForegroundWindow() or 0)
    if target:
        check_process_allowed(get_process_name(get_window_pid(target)))


# --- protected regions / windows ---------------------------------------------------------


def _parse_env_regions() -> list[tuple[int, int, int, int]]:
    raw = os.environ.get("DESKTOP_MCP_PROTECTED_REGION", "").strip()
    if not raw:
        return []
    regions: list[tuple[int, int, int, int]] = []
    for chunk in raw.split(";"):
        parts = [p.strip() for p in chunk.split(",") if p.strip()]
        if len(parts) == 4:
            left, top, right, bottom = (int(p) for p in parts)
            regions.append((left, top, right, bottom))
    return regions


def configure_safety_policy(
    protect_chat: bool | None = None,
    protected_hwnds: list[int] | None = None,
    protected_regions: list[dict[str, int]] | None = None,
    confirm_dangerous: bool | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Update the runtime part of the policy. Settings from the environment cannot be weakened."""
    for value, env_name in (
        (protect_chat, "DESKTOP_MCP_PROTECT_CHAT"),
        (confirm_dangerous, "DESKTOP_MCP_CONFIRM_DANGEROUS"),
    ):
        if value is False and _env_flag(env_name):
            raise PermissionError(f"{env_name} is set by the user and cannot be disabled at runtime")

    if clear:
        _SAFETY_STATE["protect_chat"] = False
        _SAFETY_STATE["protected_hwnds"] = set()
        _SAFETY_STATE["protected_regions"] = []
        _SAFETY_STATE["confirm_dangerous"] = False

    if protect_chat is not None:
        _SAFETY_STATE["protect_chat"] = bool(protect_chat)
    if protected_hwnds is not None:
        _SAFETY_STATE["protected_hwnds"] = {int(h) for h in protected_hwnds}
    if protected_regions is not None:
        parsed: list[tuple[int, int, int, int]] = []
        for reg in protected_regions:
            left = int(reg["left"])
            top = int(reg["top"])
            right = int(reg["right"]) if "right" in reg else left + int(reg["width"])
            bottom = int(reg["bottom"]) if "bottom" in reg else top + int(reg["height"])
            parsed.append((left, top, right, bottom))
        _SAFETY_STATE["protected_regions"] = parsed
    if confirm_dangerous is not None:
        _SAFETY_STATE["confirm_dangerous"] = bool(confirm_dangerous)

    return get_safety_policy()


def get_safety_policy() -> dict[str, Any]:
    """Return the effective policy: environment settings plus runtime additions."""
    regions = _parse_env_regions() + list(_SAFETY_STATE["protected_regions"])
    return {
        "dry_run": is_dry_run(),
        "protect_chat": _env_flag("DESKTOP_MCP_PROTECT_CHAT") or _SAFETY_STATE["protect_chat"],
        "protected_hwnds": sorted(_SAFETY_STATE["protected_hwnds"]),
        "protected_regions": [
            {"left": a, "top": b, "right": c, "bottom": d} for a, b, c, d in regions
        ],
        "confirm_dangerous": _env_flag("DESKTOP_MCP_CONFIRM_DANGEROUS")
        or _SAFETY_STATE["confirm_dangerous"],
    }


def clear_chat_hwnd_cache() -> None:
    """Invalidate the cached Antigravity window handle used by protect_chat."""
    global _CHAT_HWND_CACHE
    _CHAT_HWND_CACHE = None


def _get_cached_chat_hwnd() -> int | None:
    """Return Antigravity window HWND using a short TTL cache to avoid EnumWindows on every click."""
    global _CHAT_HWND_CACHE
    from .uia import find_antigravity_window
    from .winapi import user32

    now = time.monotonic()
    if _CHAT_HWND_CACHE is not None:
        cached_fn, cached_hwnd, cached_at = _CHAT_HWND_CACHE
        if cached_fn is find_antigravity_window and (now - cached_at) < _CHAT_CACHE_TTL_S:
            if cached_hwnd is None:
                return None
            if user32.IsWindow(wintypes.HWND(cached_hwnd)) and user32.IsWindowVisible(wintypes.HWND(cached_hwnd)):
                return cached_hwnd

    chat = find_antigravity_window()
    hwnd = int(chat["hwnd"]) if chat else None
    _CHAT_HWND_CACHE = (find_antigravity_window, hwnd, now)
    return hwnd


def _protected_windows(policy: dict[str, Any]) -> set[int]:
    hwnds = set(policy["protected_hwnds"])
    if policy["protect_chat"]:
        chat_hwnd = _get_cached_chat_hwnd()
        if chat_hwnd is not None:
            hwnds.add(chat_hwnd)
    return hwnds


def check_point_allowed(x: int | None, y: int | None) -> None:
    """Reject pointer input aimed at protected regions, protected windows or disallowed processes."""
    if x is None or y is None:
        return
    policy = get_safety_policy()
    for reg in policy["protected_regions"]:
        if reg["left"] <= x < reg["right"] and reg["top"] <= y < reg["bottom"]:
            raise PermissionError(f"Point ({x}, {y}) falls inside protected region {reg}")

    protected = _protected_windows(policy)
    rules = process_rules_active()
    if not protected and not rules:
        return

    from . import winapi

    root = winapi.root_window_from_point(x, y)
    if root in protected:
        raise PermissionError(f"Point ({x}, {y}) hits protected window hwnd={root}")
    if root == 0:
        for hwnd in protected:
            try:
                left, top, right, bottom = winapi.get_window_rect(hwnd)
            except OSError:
                continue
            if left <= x < right and top <= y < bottom:
                raise PermissionError(f"Point ({x}, {y}) overlaps protected window hwnd={hwnd}")
    elif rules:
        check_window_process(root)


def check_window_allowed(hwnd: int | None) -> None:
    """Reject actions on a protected or disallowed window (defaults to the foreground window)."""
    from .winapi import user32

    target = hwnd if hwnd is not None else int(user32.GetForegroundWindow() or 0)
    if not target:
        return
    if target in _protected_windows(get_safety_policy()):
        raise PermissionError(
            f"Window hwnd={target} is protected (chat or protected_hwnds); focus the target window first"
        )
    check_window_process(target)


# --- dangerous hotkeys -------------------------------------------------------------------


def is_dangerous_hotkey(keys: list[str]) -> bool:
    from .input_ctrl import resolve_vk

    pressed: set[int] = set()
    for key in keys:
        if not str(key).strip():
            continue
        try:
            vk = resolve_vk(str(key))
        except ValueError:
            continue
        pressed.add(_VK_CANON.get(vk, vk))
    return any(combo <= pressed for combo in DANGEROUS_HOTKEYS)


def ask_user_confirmation(message: str, timeout_ms: int = 30000) -> bool:
    """Show a system-modal Yes/No box. No answer within the timeout counts as No."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    flags = 0x4 | 0x30 | 0x100 | 0x1000 | 0x10000 | 0x40000  # YESNO, WARNING, default No, modal, topmost
    box = user32.MessageBoxTimeoutW
    box.argtypes = (
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.UINT,
        wintypes.WORD,
        wintypes.DWORD,
    )
    return box(None, message, "ControlMCP: подтверждение", flags, 0, timeout_ms) == 6  # IDYES


def check_hotkey_allowed(keys: list[str], confirm_dangerous: bool = False) -> None:
    """Gate dangerous shortcuts.

    A runtime policy is satisfied by `confirm_dangerous=True`. When the user enabled the
    policy through DESKTOP_MCP_CONFIRM_DANGEROUS, the user also has to click "Yes".
    """
    if not get_safety_policy()["confirm_dangerous"] or not is_dangerous_hotkey(keys):
        return
    if not confirm_dangerous:
        raise PermissionError(
            f"Hotkey {keys!r} requires confirm_dangerous=True while confirm_dangerous policy is active"
        )
    if _env_flag("DESKTOP_MCP_CONFIRM_DANGEROUS") and not is_dry_run():
        if not ask_user_confirmation(f"Агент хочет нажать {' + '.join(keys)}. Разрешить?"):
            raise PermissionError(f"The user declined hotkey {keys!r}")
