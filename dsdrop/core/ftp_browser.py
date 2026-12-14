"""Remote FTP directory browser with MLSD/LIST parsing and auto-reconnect."""

from __future__ import annotations

import ftplib
import posixpath
import re
import threading
import time
from typing import Any, Callable

from .netutils import validate_ipv4, validate_port

_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1
)}


def _parse_mlsx_facts(fact_str: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for part in fact_str.strip().split(";"):
        if "=" in part:
            key, val = part.split("=", 1)
            facts[key.strip().casefold()] = val.strip()
    return facts


def parse_list_line(line: str) -> dict[str, Any] | None:
    """Parse one Unix-style or DOS-style FTP LIST line."""
    line = line.rstrip("\r\n")
    if not line or line.startswith("total "):
        return None

    # DOS / Windows style: 04-02-24  07:58PM  <DIR>  folder name
    dos = re.match(r"^(\d{2})-(\d{2})-(\d{2,4})\s+(\d{2}):(\d{2})(AM|PM)\s+(<DIR>|\d+)\s+(.+)$", line, re.I)
    if dos:
        mon, day, year, hour, minute, ampm, size_or_dir, name = dos.groups()
        year_i = int(year)
        if year_i < 100:
            year_i += 2000 if year_i < 70 else 1900
        hour_i = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
        ts = time.mktime((year_i, int(mon), int(day), hour_i, int(minute), 0, 0, 0, -1))
        is_dir = size_or_dir.upper() == "<DIR>"
        return {
            "name": name.strip(),
            "is_dir": is_dir,
            "size": None if is_dir else int(size_or_dir),
            "mtime": ts,
            "perm": "",
            "owner": "",
        }

    # Unix style: drwxrwxrwx 1 cdflmp cdflmp 4096 Apr 02 19:58 folder name
    parts = line.split(None, 8)
    if len(parts) >= 9 and parts[0][0] in ("d", "-", "l", "b", "c"):
        perm = parts[0]
        is_dir = perm.startswith("d")
        try:
            size = int(parts[4])
        except ValueError:
            size = 0
        mon_s, day_s, time_or_year = parts[5], parts[6], parts[7]
        month = _MONTHS.get(mon_s[:3].title(), 1)
        now = time.localtime()
        hour, minute = 0, 0
        if ":" in time_or_year:
            year = now.tm_year
            hh, mm = time_or_year.split(":", 1)
            hour, minute = int(hh), int(mm)
        else:
            year = int(time_or_year)
        try:
            ts = time.mktime((year, month, int(day_s), hour, minute, 0, 0, 0, -1))
        except (ValueError, OverflowError):
            ts = None
        owner = f"{parts[2]}:{parts[3]}" if len(parts) >= 4 else ""
        return {
            "name": parts[8].strip(),
            "is_dir": is_dir,
            "size": None if is_dir else size,
            "mtime": ts,
            "perm": perm,
            "owner": owner,
        }
    return None


def list_mlsd(ftp: ftplib.FTP) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        for name, facts in ftp.mlsd():
            if name in (".", ".."):
                continue
            ftype = facts.get("type", "").casefold()
            is_dir = ftype in ("dir", "cdir", "pdir")
            size_raw = facts.get("size")
            modify = facts.get("modify", "")
            ts = None
            if len(modify) >= 14 and modify[:14].isdigit():
                try:
                    ts = time.mktime((
                        int(modify[0:4]), int(modify[4:6]), int(modify[6:8]),
                        int(modify[8:10]), int(modify[10:12]), int(modify[12:14]), 0, 0, -1,
                    ))
                except (ValueError, OverflowError):
                    ts = None
            entries.append(
                {
                    "name": name,
                    "is_dir": is_dir,
                    "size": int(size_raw) if size_raw and size_raw.isdigit() and not is_dir else None,
                    "mtime": ts,
                    "perm": facts.get("perm", ""),
                    "owner": "",
                }
            )
        return entries
    except ftplib.all_errors:
        entries.clear()
        lines: list[str] = []
        ftp.retrlines("LIST", lines.append)
        for line in lines:
            parsed = parse_list_line(line)
            if parsed and parsed["name"] not in (".", ".."):
                entries.append(parsed)
        return entries


class FTPBrowser:
    """Thread-safe FTP browser that reconnects transparently after idle drops."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ftp: ftplib.FTP | None = None
        self._config: dict[str, Any] | None = None

    def _log_connect(self, ftp: ftplib.FTP) -> None:
        try:
            ftp.sendcmd("OPTS UTF8 ON")
        except ftplib.all_errors:
            pass
        ftp.voidcmd("TYPE I")

    def connect(self, host: str, port: int | str = 21, username: str = "anonymous", password: str = "") -> dict[str, Any]:
        clean = {
            "host": validate_ipv4(host, "3DS IP"),
            "port": validate_port(port, "FTP 端口"),
            "username": (username or "anonymous").strip(),
            "password": password or "",
        }
        with self._lock:
            self.disconnect()
            ftp = ftplib.FTP()
            try:
                ftp.connect(clean["host"], clean["port"], timeout=10)
                welcome = (ftp.getwelcome() or "").strip()
                ftp.login(user=clean["username"], passwd=clean["password"])
                self._log_connect(ftp)
                pwd = ftp.pwd()
            except ftplib.all_errors as exc:
                try:
                    ftp.close()
                except Exception:
                    pass
                raise RuntimeError(f"FTP 连接失败：{exc}") from exc
            self._ftp = ftp
            self._config = clean
            return {"connected": True, "pwd": pwd, "welcome": welcome}

    def disconnect(self) -> None:
        with self._lock:
            ftp, self._ftp = self._ftp, None
            if ftp is not None:
                try:
                    ftp.quit()
                except Exception:
                    try:
                        ftp.close()
                    except Exception:
                        pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "connected": self._ftp is not None,
                "host": self._config["host"] if self._config else None,
            }

    def _call(self, fn: Callable[[ftplib.FTP], Any]) -> Any:
        with self._lock:
            if self._ftp is None or self._config is None:
                raise RuntimeError("尚未连接 3DS FTP，请先点击“连接”")
            try:
                return fn(self._ftp)
            except (OSError, EOFError, ftplib.error_temp, ftplib.error_proto):
                # ftpd closes idle sessions; reconnect once with saved credentials.
                cfg = self._config
                try:
                    self._ftp.close()
                except Exception:
                    pass
                ftp = ftplib.FTP()
                try:
                    ftp.connect(cfg["host"], cfg["port"], timeout=10)
                    ftp.login(user=cfg["username"], passwd=cfg["password"])
                    self._log_connect(ftp)
                except ftplib.all_errors as exc:
                    self._ftp = None
                    try:
                        ftp.close()
                    except Exception:
                        pass
                    raise RuntimeError(f"FTP 重连失败：{exc}") from exc
                self._ftp = ftp
                return fn(ftp)

    def list_dir(self, path: str | None = None) -> dict[str, Any]:
        def work(ftp: ftplib.FTP) -> dict[str, Any]:
            if path:
                target = path if path.startswith("/") else posixpath.join(ftp.pwd(), path)
                ftp.cwd(target)
            current = ftp.pwd()
            entries = list_mlsd(ftp)
            entries.sort(key=lambda e: (not e["is_dir"], e["name"].casefold()))
            parent = posixpath.dirname(current.rstrip("/")) or "/"
            return {"path": current, "parent": parent, "entries": entries}

        try:
            return self._call(work)
        except ftplib.all_errors as exc:
            raise RuntimeError(f"读取远程目录失败：{exc}") from exc

    def mkdir(self, path: str) -> None:
        clean = (path or "").strip()
        if not clean or "/" in clean.strip("/"):
            raise ValueError("文件夹名称不能为空，且不能包含 /")

        def work(ftp: ftplib.FTP) -> None:
            ftp.mkd(clean)

        try:
            self._call(work)
        except ftplib.all_errors as exc:
            raise RuntimeError(f"新建文件夹失败：{exc}") from exc

    def delete(self, path: str, is_dir: bool) -> None:
        clean = (path or "").strip()
        if not clean or clean in ("/", "."):
            raise ValueError("不能删除根目录")

        def work(ftp: ftplib.FTP) -> None:
            if is_dir:
                ftp.rmd(clean)
            else:
                ftp.delete(clean)

        try:
            self._call(work)
        except ftplib.all_errors as exc:
            raise RuntimeError(f"删除失败：{exc}") from exc
