"""Installed Windows application discovery and fast direct launching (no Win+R needed)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Any
import winreg

from .uia import list_windows


def _iter_app_paths() -> dict[str, dict[str, str]]:
    """Read registered executables from Windows App Paths registry hives."""
    found: dict[str, dict[str, str]] = {}
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as root:
                count = winreg.QueryInfoKey(root)[0]
                for i in range(count):
                    try:
                        name = winreg.EnumKey(root, i)
                        with winreg.OpenKey(root, name) as item:
                            val, _ = winreg.QueryValueEx(item, None)
                            exe_path = str(val).strip().strip('"')
                            if exe_path and Path(exe_path).exists():
                                key = name.lower()
                                found.setdefault(
                                    key,
                                    {
                                        "id": name,
                                        "name": Path(name).stem,
                                        "path": exe_path,
                                        "source": "app_paths",
                                    },
                                )
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _iter_start_menu_shortcuts() -> list[dict[str, str]]:
    """Scan Start Menu folders for top-level application shortcuts (.lnk)."""
    entries: list[dict[str, str]] = []
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]
    seen_names: set[str] = set()
    for base in roots:
        if not base.exists():
            continue
        for lnk in base.rglob("*.lnk"):
            stem = lnk.stem
            low = stem.lower()
            if any(skip in low for skip in ("uninstall", "удалить", "readme", "help", "справка")):
                continue
            if low in seen_names:
                continue
            seen_names.add(low)
            entries.append(
                {
                    "id": stem,
                    "name": stem,
                    "path": str(lnk),
                    "source": "start_menu",
                }
            )
    return entries


def list_apps(query: str | None = None, running_only: bool = False) -> list[dict[str, Any]]:
    """List running Windows apps (with their open windows) plus installed launchable apps."""
    q = query.lower().strip() if query else None
    running_by_proc: dict[str, list[dict[str, Any]]] = {}
    for win in list_windows(only_visible=True):
        proc = (win.get("process") or "").lower()
        if not proc:
            continue
        running_by_proc.setdefault(proc, []).append(
            {
                "hwnd": win["hwnd"],
                "title": win["title"],
                "is_minimized": win["is_minimized"],
                "is_foreground": win["is_foreground"],
            }
        )

    apps: dict[str, dict[str, Any]] = {}
    for proc, wins in running_by_proc.items():
        apps[proc] = {
            "id": proc,
            "name": Path(proc).stem,
            "is_running": True,
            "windows": wins,
            "source": "running",
        }

    if not running_only:
        for proc_key, info in _iter_app_paths().items():
            entry = apps.get(proc_key)
            if entry is not None:
                entry["path"] = info["path"]
            else:
                apps[proc_key] = {
                    "id": info["id"],
                    "name": info["name"],
                    "path": info["path"],
                    "is_running": False,
                    "windows": [],
                    "source": info["source"],
                }

        for sc in _iter_start_menu_shortcuts():
            sc_key = sc["name"].lower()
            if sc_key not in apps and f"{sc_key}.exe" not in apps:
                apps[sc_key] = {
                    "id": sc["id"],
                    "name": sc["name"],
                    "path": sc["path"],
                    "is_running": False,
                    "windows": [],
                    "source": sc["source"],
                }

    results = list(apps.values())
    if q:
        results = [
            a
            for a in results
            if q in a["id"].lower()
            or q in a["name"].lower()
            or q in str(a.get("path", "")).lower()
            or any(q in (w.get("title") or "").lower() for w in a["windows"])
        ]

    results.sort(key=lambda a: (not a["is_running"], a["name"].lower()))
    return results


def launch_app(app: str, args: str | None = None) -> dict[str, Any]:
    """Launch an application by exact path, executable name, or fuzzy installed-app name."""
    raw = app.strip().strip('"')
    if not raw:
        raise ValueError("app must not be empty")

    target_path: str | None = None
    explicit = Path(raw)
    if explicit.exists():
        target_path = str(explicit)
    else:
        in_path = shutil.which(raw) or (shutil.which(f"{raw}.exe") if not raw.lower().endswith(".exe") else None)
        if in_path:
            target_path = in_path
        else:
            candidates = list_apps(query=raw, running_only=False)
            low = raw.lower()
            exact = [
                c
                for c in candidates
                if c.get("path") and (c["id"].lower() in {low, f"{low}.exe"} or c["name"].lower() == low)
            ]
            chosen = exact[0] if exact else next((c for c in candidates if c.get("path")), None)
            if chosen is not None:
                target_path = chosen["path"]

    if not target_path:
        raise FileNotFoundError(f"Could not find installed application matching {app!r}")

    if target_path.lower().endswith(".lnk") and not args:
        os.startfile(target_path)
        return {"launched": True, "app": app, "path": target_path, "method": "ShellExecute"}

    cmd: list[str] = [target_path]
    if args:
        import shlex

        cmd.extend(shlex.split(args, posix=False))
    proc = subprocess.Popen(cmd, shell=False)
    return {"launched": True, "app": app, "path": target_path, "pid": proc.pid, "method": "Popen"}
