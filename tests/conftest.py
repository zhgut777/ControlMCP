"""Keep tests away from the user's real log and policy, and reset global state."""

from __future__ import annotations

import pytest

from desktop_mcp import overlay, safety

_ENV = (
    "DESKTOP_MCP_DRY_RUN",
    "DESKTOP_MCP_PROTECT_CHAT",
    "DESKTOP_MCP_PROTECTED_REGION",
    "DESKTOP_MCP_CONFIRM_DANGEROUS",
    "DESKTOP_MCP_BLOCKED_PROCESSES",
    "DESKTOP_MCP_ALLOWED_PROCESSES",
    "DESKTOP_MCP_ALLOW_AGENT_RESET",
)


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch: pytest.MonkeyPatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DESKTOP_MCP_LOG_FILE", "off")
    monkeypatch.setenv("DESKTOP_MCP_OVERLAY", "0")
    yield
    controller = overlay.get_overlay_controller()
    controller.release_by_user()
    controller.stop()
    safety.configure_safety_policy(clear=True)
    safety.clear_chat_hwnd_cache()
