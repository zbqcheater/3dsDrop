"""Local filesystem listing helpers for the dual-pane file manager."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any


def list_windows_drives() -> list[dict[str, Any]]:
    drives: list[str] = []
    if sys.platform.startswith("win"):
        if hasattr(os, "listdrives"):
            drives = [d.rstrip("\\") + "\\" for d in os.listdrives()]
        else:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if bitmask & (1 << i):
                    drives.append(f"{chr(65 + i)}:\\")
    else:
        drives = ["/"]
    return [
        {"name": d, "is_dir": True, "is_drive": True, "size": None, "mtime": None}
        for d in drives
    ]


def list_local_dir(path: str | None) -> dict[str, Any]:
    """List a local directory, or the drive list when path is empty/'::drives::'."""
    raw = (path or "").strip()
    if not raw or raw == "::drives::":
        return {"path": "::drives::", "parent": None, "is_drives": True, "entries": list_windows_drives()}

    full = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(full):
        raise ValueError(f"本机目录不存在：{full}")

    parent = str(Path(full).parent)
    if os.path.normcase(parent) == os.path.normcase(full):
        parent = "::drives::" if sys.platform.startswith("win") else None

    entries: list[dict[str, Any]] = []
    with os.scandir(full) as it:
        for item in it:
            try:
                stat = item.stat(follow_symlinks=False)
                is_dir = item.is_dir(follow_symlinks=False)
                entries.append(
                    {
                        "name": item.name,
                        "is_dir": is_dir,
                        "is_drive": False,
                        "size": None if is_dir else stat.st_size,
                        "mtime": stat.st_mtime,
                    }
                )
            except OSError:
                # Inaccessible system entries (e.g. System Volume Information) stay visible as folders.
                entries.append(
                    {"name": item.name, "is_dir": True, "is_drive": False, "size": None, "mtime": None}
                )

    entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
    return {"path": full, "parent": parent, "is_drives": False, "entries": entries}
