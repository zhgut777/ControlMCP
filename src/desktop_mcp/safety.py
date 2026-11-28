"""Audit logging and optional environment-configured guardrails."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

logger = logging.getLogger("desktop_mcp")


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
