"""Dependency-free local web server (stdlib only, works on Python 3.10+)."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__ as APP_VERSION
from ..core.ftp_browser import FTPBrowser
from ..core.ftp_transfer import test_ftp_connection
from ..core.fs_utils import list_local_dir
from ..core.manager import TaskManager
from ..core.netutils import get_lan_ip
from ..native_picker import RESULT_MARKER
from ..settings import SettingsStore
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    STATIC_DIR = Path(sys._MEIPASS) / "dsdrop" / "web" / "static"  # type: ignore[attr-defined]
else:
    STATIC_DIR = Path(__file__).resolve().parent / "static"


class LocalWebServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        manager: TaskManager,
        session_token: str,
        initial_file: str | None = None,
    ) -> None:
        super().__init__(address, WebHandler)
        self.manager = manager
        self.browser = FTPBrowser()
        self.settings = SettingsStore()
        self.session_token = session_token
        self.initial_file = initial_file


class WebHandler(BaseHTTPRequestHandler):
    server_version = "3dsDropWeb/2.1"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> LocalWebServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, fmt: str, *args: object) -> None:
        # Keep routine polling quiet; errors are returned as JSON.
        pass

    # ---------- helpers ----------

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status=status)

    def _send_error_json(self, message: str, status: int = 400) -> None:
        # Close the connection on errors so a half-read body can never be
        # misinterpreted as the next request on a keep-alive connection.
        self.close_connection = True
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json(self) -> dict[str, Any]:
        raw = getattr(self, "_raw_body", b"")
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("无效的 JSON 请求") from exc
        if not isinstance(data, dict):
            raise ValueError("请求格式必须是对象")
        return data

    def _check_token(self) -> bool:
        token = self.headers.get("X-Session-Token") or ""
        if not secrets.compare_digest(token, self.app.session_token):
            self._send_error_json("会话令牌无效，请刷新页面", status=403)
            return False
        return True

    def _serve_static(self, relative: str) -> None:
        safe = os.path.normpath(relative).lstrip("/\\")
        if safe.startswith("..") or os.path.isabs(safe):
            self.send_error(403)
            return
        target = (STATIC_DIR / safe).resolve()
        if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
            self.send_error(403)
            return
        if not target.is_file():
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._send_bytes(target.read_bytes(), content_type)

    # ---------- GET ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
                html = html.replace("__SESSION_TOKEN__", self.app.session_token)
                html = html.replace("__APP_VERSION__", APP_VERSION)
                self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/style.css":
                self._serve_static("style.css")
            elif path == "/app.js":
                self._serve_static("app.js")
            elif path == "/api/info":
                self._send_json(
                    {
                        "ok": True,
                        "version": APP_VERSION,
                        "lan_ip": get_lan_ip(),
                        "initial_file": self.app.initial_file,
                        "settings": self.app.settings.get_all(),
                    }
                )
            elif path == "/api/status":
                self._send_json({"ok": True, **self.app.manager.snapshot()})
            elif path == "/api/local/list":
                params = urllib.parse.parse_qs(parsed.query)
                self._send_json({"ok": True, **list_local_dir((params.get("path") or [""])[0])})
            elif path == "/api/ftp/status":
                self._send_json({"ok": True, **self.app.browser.status()})
            else:
                self.send_error(404)
        except Exception as exc:
            self._send_error_json(str(exc), status=500)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    # ---------- POST ----------

    def do_POST(self) -> None:  # noqa: N802
        # Always drain the request body first, even for token checks or
        # endpoints that take no parameters (HTTP/1.1 keep-alive safety).
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1024 * 1024:
            self._send_error_json("请求体过大", status=413)
            return
        self._raw_body = self.rfile.read(length) if length > 0 else b""
        if not self._check_token():
            return
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path == "/api/settings":
                updated = self.app.settings.update(self._read_json())
                self._send_json({"ok": True, "settings": updated})
            elif path == "/api/pick-file":
                self._handle_pick_file()
            elif path == "/api/clipboard-file":
                self._handle_clipboard_file()
            elif path == "/api/file-info":
                self._handle_file_info()
            elif path == "/api/ftp/test":
                self._handle_ftp_test()
            elif path == "/api/ftp/connect":
                body = self._read_json()
                self._ftp_call(
                    self.app.browser.connect,
                    str(body.get("host") or ""),
                    body.get("port") or 21,
                    str(body.get("username") or "anonymous"),
                    str(body.get("password") or ""),
                )
            elif path == "/api/ftp/disconnect":
                self.app.browser.disconnect()
                self._send_json({"ok": True, "connected": False})
            elif path == "/api/ftp/list":
                body = self._read_json()
                self._ftp_call(self.app.browser.list_dir, body.get("path") or None)
            elif path == "/api/ftp/mkdir":
                body = self._read_json()
                self._ftp_call(self.app.browser.mkdir, str(body.get("name") or ""))
            elif path == "/api/ftp/delete":
                body = self._read_json()
                self._ftp_call(self.app.browser.delete, str(body.get("path") or ""), bool(body.get("is_dir")))
            elif path == "/api/start":
                body = self._read_json()
                mode = str(body.get("mode") or "")
                self.app.manager.start(mode, body)
                self.app.settings.update({**body, "mode": mode})
                self._send_json({"ok": True})
            elif path == "/api/stop":
                stopped = self.app.manager.stop()
                self._send_json({"ok": True, "stopped": stopped})
            elif path == "/api/logs/clear":
                self.app.manager.clear_logs()
                self._send_json({"ok": True})
            else:
                self.send_error(404)
        except ValueError as exc:
            self._send_error_json(str(exc), status=400)
        except RuntimeError as exc:
            self._send_error_json(str(exc), status=409)
        except Exception as exc:
            self._send_error_json(str(exc), status=500)

    def _handle_pick_file(self) -> None:
        if self.app.manager.is_busy():
            self._send_error_json("任务运行中，无法更换文件", status=409)
            return
        path = run_native_picker("pick")
        self._send_json({"ok": True, "file_path": path})

    def _handle_clipboard_file(self) -> None:
        if self.app.manager.is_busy():
            self._send_error_json("任务运行中，无法更换文件", status=409)
            return
        path = run_native_picker("clipboard")
        if not path:
            raise ValueError("剪贴板中没有文件，请先在资源管理器里右键复制一个文件")
        self._send_json({"ok": True, "file_path": path})

    def _handle_file_info(self) -> None:
        body = self._read_json()
        raw = str(body.get("path") or "").strip().strip('"')
        if not raw:
            raise ValueError("文件路径为空")
        full = os.path.abspath(raw)
        if not os.path.isfile(full):
            raise ValueError(f"本机找不到该文件：{full}")
        self.app.settings.update({"file_path": full})
        self._send_json(
            {
                "ok": True,
                "file_path": full,
                "filename": os.path.basename(full),
                "size": os.path.getsize(full),
            }
        )

    def _ftp_call(self, fn: Any, *args: Any) -> None:
        try:
            result = fn(*args)
        except (ValueError, RuntimeError) as exc:
            self._send_error_json(str(exc), status=400)
            return
        self._send_json({"ok": True, **(result or {})})

    def _handle_ftp_test(self) -> None:
        body = self._read_json()
        try:
            result = test_ftp_connection(
                host=str(body.get("host") or ""),
                port=body.get("port") or 21,
                username=str(body.get("username") or "anonymous"),
                password=str(body.get("password") or ""),
                remote_dir=str(body.get("remote_dir") or "/"),
            )
        except RuntimeError as exc:
            self._send_error_json(str(exc), status=400)
            return
        self._send_json({"ok": True, **result})


def run_native_picker(mode: str) -> str:
    """Run the stdlib native picker in a child process and surface errors."""
    import tempfile
    import uuid

    out_file = Path(tempfile.gettempdir()) / f"3dsdrop_picker_{uuid.uuid4().hex}.txt"
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--native-dialog", mode, str(out_file)]
    else:
        picker = Path(__file__).resolve().parents[1] / "native_picker.py"
        cmd = [sys.executable, str(picker), mode, str(out_file)]
    try:
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("文件选择窗口长时间未操作，已关闭") from exc
        stdout = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
        stderr = proc.stderr.decode("utf-8", errors="replace").strip() if proc.stderr else ""
        if proc.returncode != 0:
            detail = stderr or stdout.strip() or f"退出码 {proc.returncode}"
            raise RuntimeError(f"无法打开文件选择器：{detail}")
        if out_file.is_file():
            stdout = out_file.read_text(encoding="utf-8", errors="replace")
        # Extract only our marker so any stray DLL/Tk output is ignored.
        match = re.search(re.escape(RESULT_MARKER) + r"([A-Za-z0-9+/=]+)", stdout)
        if not match:
            raise RuntimeError("文件选择器未返回有效结果")
        return base64.b64decode(match.group(1)).decode("utf-8")
    finally:
        out_file.unlink(missing_ok=True)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    initial_file: str | None = None,
) -> LocalWebServer:
    manager = TaskManager()
    token = secrets.token_urlsafe(24)
    clean_initial: str | None = None
    if initial_file:
        candidate = os.path.abspath(initial_file.strip().strip('"'))
        if os.path.isfile(candidate):
            clean_initial = candidate

    last_error: OSError | None = None
    for candidate in range(port, port + 10):
        try:
            return LocalWebServer((host, candidate), manager, token, clean_initial)
        except OSError as exc:
            last_error = exc
    raise RuntimeError(f"无法在 {port}-{port + 9} 之间找到可用的本地 Web 端口：{last_error}")
