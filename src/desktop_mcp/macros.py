"""Persistent parameterized batch macro storage and expansion."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any

_PARAM_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def get_macros_path() -> Path:
    env_path = os.environ.get("DESKTOP_MCP_MACROS_FILE", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return Path.home() / ".desktop_mcp" / "macros.json"


def _load_all() -> dict[str, dict[str, Any]]:
    path = get_macros_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("top level is not an object")
    except ValueError as exc:  # keep the damaged file: saving now would erase every macro
        backup = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy2(path, backup)
        raise RuntimeError(
            f"Macro file {path} is damaged ({exc}). A copy was saved to {backup}; "
            "fix or remove the original file."
        ) from exc
    return data


def _save_all(data: dict[str, dict[str, Any]]) -> None:
    path = get_macros_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


_ESCAPED = "\x00param\x00"


def _expand_value(val: Any, params: dict[str, Any]) -> Any:
    if isinstance(val, str) and "$${" in val:  # `$${name}` stays a literal `${name}`
        expanded = _expand_value(val.replace("$${", _ESCAPED), params)
        return str(expanded).replace(_ESCAPED, "${")
    if isinstance(val, str):
        full = _PARAM_RE.fullmatch(val.strip())
        if full:
            key = full.group(1)
            if key not in params:
                raise KeyError(f"Missing macro parameter: {key!r}")
            return params[key]
        if "${" in val:
            def _sub(m: re.Match[str]) -> str:
                key = m.group(1)
                if key not in params:
                    raise KeyError(f"Missing macro parameter: {key!r}")
                return str(params[key])

            return _PARAM_RE.sub(_sub, val)
        return val
    if isinstance(val, list):
        return [_expand_value(item, params) for item in val]
    if isinstance(val, dict):
        return {k: _expand_value(v, params) for k, v in val.items()}
    return val


def save_macro(name: str, actions: list[dict[str, Any]], description: str = "") -> dict[str, Any]:
    clean = name.strip()
    if not clean:
        raise ValueError("macro name must not be empty")
    if not actions:
        raise ValueError("macro actions must not be empty")
    data = _load_all()
    data[clean] = {"name": clean, "description": description, "actions": actions}
    _save_all(data)
    return {"saved": True, "name": clean, "steps": len(actions), "path": str(get_macros_path())}


def list_macros() -> list[dict[str, Any]]:
    data = _load_all()
    return [
        {"name": k, "description": v.get("description", ""), "steps": len(v.get("actions", []))}
        for k, v in sorted(data.items())
    ]


def delete_macro(name: str) -> dict[str, Any]:
    clean = name.strip()
    data = _load_all()
    existed = clean in data
    if existed:
        del data[clean]
        _save_all(data)
    return {"deleted": existed, "name": clean}


def render_macro_actions(name: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    clean = name.strip()
    data = _load_all()
    if clean not in data:
        raise LookupError(f"Macro {clean!r} not found")
    return _expand_value(data[clean]["actions"], params or {})
