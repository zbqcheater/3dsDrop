"""Persistent local settings stored next to the app (with writable fallback)."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

ALLOWED_KEYS = {
    "mode",
    "file_path",
    "local_path",
    "ds_ip",
    "ftp_host",
    "ftp_port",
    "ftp_username",
    "fbi_ds_ip",
    "fbi_ds_port",
    "fbi_host_ip",
    "fbi_http_port",
    "fbi_keep_serving",
}


def _candidate_paths() -> list[Path]:
    if getattr(sys, "frozen", False):
        primary = Path(sys.executable).resolve().parent / "3dsdrop_config.json"
    else:
        primary = Path(__file__).resolve().parent.parent / "3dsdrop_config.json"
    local_appdata = os.environ.get("LOCALAPPDATA")
    fallback = (
        Path(local_appdata) / "3dsDrop" / "config.json"
        if local_appdata
        else Path.home() / ".3dsdrop_config.json"
    )
    return [primary, fallback]


def _legacy_config_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "3adiostation_config.json"
    return Path(__file__).resolve().parent.parent / "3adiostation_config.json"


class SettingsStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._data: dict[str, Any] = {}
        for candidate in _candidate_paths():
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                if candidate.exists():
                    raw = json.loads(candidate.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = {k: v for k, v in raw.items() if k in ALLOWED_KEYS}
                else:
                    legacy = _legacy_config_path()
                    if legacy.is_file():
                        raw = json.loads(legacy.read_text(encoding="utf-8"))
                        if isinstance(raw, dict):
                            self._data = {k: v for k, v in raw.items() if k in ALLOWED_KEYS}
                # Verify the directory is writable without leaving a file behind.
                with open(candidate, "a", encoding="utf-8"):
                    pass
                if not candidate.exists() or candidate.stat().st_size == 0:
                    candidate.unlink(missing_ok=True)
                self._path = candidate
                break
            except (OSError, ValueError):
                continue

    @property
    def path(self) -> Path | None:
        return self._path

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def update(self, values: dict[str, Any]) -> dict[str, Any]:
        clean = {k: v for k, v in values.items() if k in ALLOWED_KEYS}
        with self._lock:
            self._data.update(clean)
            if self._path is not None:
                tmp = self._path.with_suffix(".json.tmp")
                try:
                    tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
                    os.replace(tmp, self._path)
                except OSError:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
            return dict(self._data)
