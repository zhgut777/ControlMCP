"""The single registry of desktop actions used by both MCP tools and `desktop_batch`.

Every action is one function with typed keyword arguments. Actions that change anything
(`mutates=True`) get the same treatment everywhere: ESC latch, one-at-a-time input lock,
safety guard, dry-run and audit log.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import inspect
import threading
from typing import Any, Callable, Iterator

from pydantic import ConfigDict, validate_call

from .. import overlay
from ..safety import audit_action, is_dry_run


@dataclass(frozen=True)
class Action:
    name: str
    fn: Callable[..., Any]
    params: frozenset[str]
    mutates: bool
    guard: Callable[[dict[str, Any]], None] | None
    redact: frozenset[str]

    def public_params(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Arguments as they may appear in logs: typed text and values become lengths."""
        out: dict[str, Any] = {}
        for key, value in kwargs.items():
            if value is None:
                continue
            if key in self.redact:
                out[f"{key}_len"] = len(str(value))
            else:
                out[key] = value
        return out


REGISTRY: dict[str, Action] = {}
_INPUT_LOCK = threading.RLock()


def action(
    name: str,
    *,
    mutates: bool = False,
    guard: Callable[[dict[str, Any]], None] | None = None,
    redact: tuple[str, ...] = (),
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        checked = validate_call(config=ConfigDict(coerce_numbers_to_str=True))(fn)
        params = frozenset(inspect.signature(fn).parameters)
        REGISTRY[name] = Action(name, checked, params, mutates, guard, frozenset(redact))
        return checked

    return decorate


@contextmanager
def input_lock() -> Iterator[None]:
    """Serialize input so two parallel tool calls cannot interleave mouse and keyboard."""
    while not _INPUT_LOCK.acquire(timeout=0.1):
        overlay.check_abort()
    try:
        yield
    finally:
        _INPUT_LOCK.release()


def run(action_name: str, /, **kwargs: Any) -> Any:
    """Execute one action with the protections its kind requires."""
    act = REGISTRY[action_name]
    if not act.mutates:
        return act.fn(**kwargs)

    overlay.check_abort()
    with input_lock():
        public = act.public_params(kwargs)
        audit_action(action_name, public)
        if act.guard is not None:
            act.guard(kwargs)
        if is_dry_run():
            return {"dry_run": True, **public}
        with overlay.overlay_operation(f"Действие: {action_name}", hwnd=kwargs.get("hwnd")):
            overlay.check_abort()
            return act.fn(**kwargs)


def make_region(
    left: int | None, top: int | None, width: int | None, height: int | None
) -> dict[str, int] | None:
    values = (left, top, width, height)
    if all(v is None for v in values):
        return None
    if None in values:
        raise ValueError("Provide all four of left, top, width, height when specifying a region")
    return {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}


from . import batch, input_actions, screen_actions, ui_actions, wait_actions, window_actions  # noqa: E402,F401
