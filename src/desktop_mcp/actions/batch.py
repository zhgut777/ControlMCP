"""Multi-step execution with variables, conditions, retries and structured errors."""

from __future__ import annotations

import re
import time
from typing import Any

from .. import ocr, overlay, screen, uia
from ..safety import audit_action, is_dry_run, log_tool_error
from . import REGISTRY, Action, input_lock, make_region

MAX_STEPS = 50

_CONTROL_KEYS = {
    "action",
    "save_as",
    "optional",
    "retries",
    "retry_delay_ms",
    "delay_ms",
    "if_window_exists",
    "if_window_missing",
    "if_text_exists",
    "if_text_missing",
}
_REGION_KEYS = {"region", "left", "top", "width", "height", "content_only", "exclude_top_px"}
_CONDITION_KEYS = {"hwnd", "monitor_id", "capture_occluded"}
_COORDINATES = {"x", "y", "x1", "y1", "x2", "y2", "offset_x", "offset_y"}
_ALIASES = {
    "drag": {
        "x1": ("start_x", "from_x"),
        "y1": ("start_y", "from_y"),
        "x2": ("end_x", "to_x"),
        "y2": ("end_y", "to_y"),
    },
    "scroll": {"clicks": ("delta", "amount")},
}
# A step with one of these results being False did not do its job.
_SUCCESS_KEY = {
    "wait_text": "found",
    "wait_text_gone": "gone",
    "wait_image": "found",
    "wait_window": "found",
    "wait_window_closed": "closed",
    "wait_content_ready": "ready",
    "wait_stable": "stable",
    "wait_cursor_idle": "idle",
    "wait_pixel": "matched",
    "wait_dialog": "found",
    "scroll_until_text": "found",
    "scroll_until_image": "found",
}
_VAR_EXPR_RE = re.compile(
    r"^\$([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+|\[\d+\])*)\s*(?:([+-])\s*(\d+))?$"
)
_BUILTIN_VARS = {"last_hwnd", "last_dialog", "last_x", "last_y"}


class StepFailed(RuntimeError):
    """A wait or search step finished without success."""


def _lookup(path: str, ctx: dict[str, Any]) -> Any:
    current: Any = ctx
    for part in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\[\d+\]", path):
        current = current[int(part[1:-1])] if part.startswith("[") else current[part]
    return current


def resolve_vars(obj: Any, ctx: dict[str, Any], declared: set[str], dry: bool = False) -> Any:
    """Resolve `$var.path` / `$var + N`.

    Only built-in and `save_as` names are variables, so literal text such as `$HOME` stays
    as it is. `$$name` always means the literal `$name`.
    """
    if isinstance(obj, str):
        if obj.startswith("$$"):
            return obj[1:]
        match = _VAR_EXPR_RE.match(obj.strip())
        if not match or re.split(r"[.\[]", match.group(1))[0] not in declared:
            return obj
        try:
            value = _lookup(match.group(1), ctx)
        except (KeyError, IndexError, TypeError) as exc:
            if dry:
                return obj
            raise KeyError(
                f"Batch variable '${match.group(1)}' could not be resolved ({exc}); "
                f"available vars: {sorted(ctx)}"
            ) from exc
        if match.group(2):
            delta = int(match.group(3))
            value = int(value) + (delta if match.group(2) == "+" else -delta)
        return value
    if isinstance(obj, list):
        return [resolve_vars(item, ctx, declared, dry) for item in obj]
    if isinstance(obj, dict):
        return {key: resolve_vars(value, ctx, declared, dry) for key, value in obj.items()}
    return obj


def _update_ctx(step: dict[str, Any], res: Any, ctx: dict[str, Any]) -> None:
    if step.get("save_as"):
        ctx[str(step["save_as"])] = res
    if not isinstance(res, dict):
        return
    if res.get("hwnd"):
        ctx["last_hwnd"] = int(res["hwnd"])
    elif isinstance(res.get("target_window"), dict) and res["target_window"].get("hwnd"):
        ctx["last_hwnd"] = int(res["target_window"]["hwnd"])
    elif isinstance(res.get("windows"), list) and res["windows"]:
        ctx["last_hwnd"] = int(res["windows"][0]["hwnd"])
    elif isinstance(res.get("dialogs"), list) and res["dialogs"]:
        ctx["last_dialog"] = ctx["last_hwnd"] = int(res["dialogs"][0]["hwnd"])
    elif res.get("dialog_hwnd"):
        ctx["last_dialog"] = int(res["dialog_hwnd"])

    if res.get("x") is not None and res.get("y") is not None:
        ctx["last_x"], ctx["last_y"] = int(res["x"]), int(res["y"])
    elif isinstance(res.get("best"), dict) and "x" in res["best"]:
        ctx["last_x"], ctx["last_y"] = int(res["best"]["x"]), int(res["best"]["y"])


def step_region(step: dict[str, Any], monitor_id: int) -> dict[str, int] | None:
    """Region from nested `region` or flat keys, with `content_only` / `exclude_top_px` applied."""
    nested = step.get("region")
    if isinstance(nested, dict):
        base = make_region(nested["left"], nested["top"], nested["width"], nested["height"])
    else:
        base = make_region(step.get("left"), step.get("top"), step.get("width"), step.get("height"))
    content_only = bool(step.get("content_only", False))
    exclude_top_px = int(step.get("exclude_top_px", 0) or 0)
    if not content_only and exclude_top_px <= 0:
        return base
    hwnd = int(step["hwnd"]) if step.get("hwnd") is not None else None
    return screen.resolve_content_region(
        region=base,
        hwnd=hwnd,
        monitor_id=int(step.get("monitor_id", monitor_id)),
        exclude_top_px=exclude_top_px,
        content_only=content_only,
    )


def step_arguments(act: Action, step: dict[str, Any], monitor_id: int) -> tuple[dict[str, Any], list[str]]:
    """Turn a raw step into keyword arguments; report keys the action does not understand."""
    raw = {k: v for k, v in step.items() if k not in _CONTROL_KEYS}
    for target, names in _ALIASES.get(act.name, {}).items():
        for alias in names:
            value = raw.pop(alias, None)
            if raw.get(target) is None and value is not None:
                raw[target] = value
    kwargs: dict[str, Any] = {}
    ignored: list[str] = []
    for key, value in raw.items():
        if key in act.params:
            if value is not None:
                kwargs[key] = round(value) if key in _COORDINATES and isinstance(value, float) else value
        elif key not in _REGION_KEYS and key not in _CONDITION_KEYS:
            ignored.append(key)
    if "region" in act.params:
        region = step_region(step, monitor_id)
        if region is not None:
            kwargs["region"] = region
    if "monitor_id" in act.params:
        kwargs.setdefault("monitor_id", monitor_id)
    return kwargs, ignored


def _condition(step: dict[str, Any], monitor_id: int) -> str | None:
    """Return why the step must be skipped, or None to run it."""
    for key, want_present in (("if_window_exists", True), ("if_window_missing", False)):
        if key in step:
            title = str(step[key])
            if bool(uia.list_windows(only_visible=True, title_contains=title)) != want_present:
                return f"{key}({title!r})=False"
    for key, want_present in (("if_text_exists", True), ("if_text_missing", False)):
        if key not in step:
            continue
        text = str(step[key])
        try:
            ocr.find_text_center(
                text=text,
                hwnd=int(step["hwnd"]) if step.get("hwnd") is not None else None,
                monitor_id=int(step.get("monitor_id", monitor_id)),
                region=step_region(step, monitor_id),
                capture_occluded=bool(step.get("capture_occluded", False)),
                fuzzy=want_present,
            )
            present = True
        except LookupError:
            present = False
        if present != want_present:
            return f"{key}({text!r})=False"
    return None


def _check_success(act: str, kwargs: dict[str, Any], res: Any) -> None:
    key = _SUCCESS_KEY.get(act)
    if key is None or not isinstance(res, dict) or res.get(key) is not False:
        return
    if act == "wait_stable" and not res.get("changed"):
        return  # nothing moved at all: the screen had already settled
    if act == "wait_dialog" and kwargs.get("timeout_ms", 1) <= 0:
        return  # a listing, not a wait
    raise StepFailed(f"{act} did not succeed ({key}=false): {res}")


def _execute(act: Action, kwargs: dict[str, Any], dry: bool) -> Any:
    if act.mutates:
        overlay.check_abort()
        if act.guard is not None:
            act.guard(kwargs)
    if dry and act.name != "wait":
        return {"dry_run": True, **act.public_params(kwargs)}
    res = act.fn(**kwargs)
    _check_success(act.name, kwargs, res)
    return res


def run_batch(actions: list[dict[str, Any]], monitor_id: int = 1) -> dict[str, Any]:
    if not actions:
        raise ValueError("actions must not be empty")
    if len(actions) > MAX_STEPS:
        raise ValueError(f"actions list cannot exceed {MAX_STEPS} steps per batch")

    dry = is_dry_run()
    results: list[dict[str, Any]] = []
    trail: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {}
    declared = _BUILTIN_VARS | {str(s["save_as"]) for s in actions if isinstance(s, dict) and s.get("save_as")}
    first_hwnd = next((s["hwnd"] for s in actions if isinstance(s, dict) and isinstance(s.get("hwnd"), int)), None)
    failed: dict[str, Any] | None = None

    with input_lock(), overlay.overlay_operation(f"Пакет (0/{len(actions)})", hwnd=first_hwnd):
        for idx, raw_step in enumerate(actions):
            name = str(raw_step.get("action", "")).lower().strip() if isinstance(raw_step, dict) else ""
            started = time.perf_counter()
            try:
                overlay.check_abort()
                step = resolve_vars(raw_step, ctx, declared, dry=dry)
                if not name:
                    raise ValueError(f"Step {idx} is missing 'action'")
                if name not in REGISTRY:
                    raise ValueError(f"Unsupported batch action: {name!r}")
                act = REGISTRY[name]
                overlay.update_overlay(
                    message=f"Шаг {idx + 1}/{len(actions)}: {name}",
                    hwnd=step["hwnd"] if isinstance(step.get("hwnd"), int) else None,
                )

                skip = None if dry else _condition(step, monitor_id)
                ignored: list[str] = []
                if skip:
                    res: Any = {"skipped": True, "reason": skip}
                else:
                    kwargs, ignored = step_arguments(act, step, monitor_id)
                    trail.append({"step": idx, "action": name, **act.public_params(kwargs)})
                    retries = max(0, min(int(step.get("retries", 0)), 5))
                    delay_s = max(0.05, min(int(step.get("retry_delay_ms", 200)), 2000) / 1000.0)
                    attempt = 0
                    while True:
                        overlay.check_abort()
                        try:
                            res = _execute(act, kwargs, dry)
                            break
                        except overlay.AutomationAbortedError:
                            raise
                        except Exception as exc:
                            if not dry and attempt < retries:
                                attempt += 1
                                overlay.interruptible_sleep(delay_s)
                                continue
                            if step.get("optional"):
                                res = {"skipped": True, "error": str(exc), "attempts": attempt + 1}
                                break
                            raise
                    _update_ctx(step, res, ctx)
                    pause_ms = int(step.get("delay_ms", 5 if act.mutates and name != "ensure_window" else 0))
                    if pause_ms > 0 and not dry:
                        overlay.interruptible_sleep(min(pause_ms, 2000) / 1000.0)

                entry = {
                    "step": idx,
                    "action": name,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                    "result": res,
                }
                if ignored:
                    entry["ignored_keys"] = ignored
                results.append(entry)
            except Exception as exc:
                log_tool_error(
                    "desktop_batch",
                    exc,
                    {"failed_step": idx, "failed_action": name, "steps_executed": len(results)},
                )
                failed = {
                    "ok": False,
                    "aborted": isinstance(exc, overlay.AutomationAbortedError),
                    "failed_step": idx,
                    "failed_action": name,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                }
                break

    audit_action(
        "desktop_batch",
        {
            "steps": len(results),
            "ok": failed is None,
            "actions": trail,
            **({"failed_step": failed["failed_step"], "error_type": failed["error_type"]} if failed else {}),
        },
    )
    payload: dict[str, Any] = {"ok": failed is None, "steps_executed": len(results), "results": results}
    if failed:
        payload.update(failed)
    return payload
