"""FBI Remote Install backend (HTTP file server + TCP 5000 URL push).

Fixes from the legacy Tkinter GUI:
* SO_REUSEADDR is configured before bind via ``allow_reuse_address``.
* ``server_close()`` is always called on stop, failure, or normal completion.
* Only the selected file is served (no directory listing / os.chdir).
* The receive path never closes a socket inside a polling loop.
"""

from __future__ import annotations

import http.server
import os
import re
import select
import socket
import struct
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable

from .netutils import describe_bind_error, validate_ipv4, validate_port

ProgressCallback = Callable[[int, int], None]
LogCallback = Callable[[str], None]


class TransferCancelled(Exception):
    """Raised when the user cancels a running transfer."""


class _ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 8

    def handle_error(self, request: object, client_address: object) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (TransferCancelled, BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class _SingleFileHandler(http.server.BaseHTTPRequestHandler):
    server_version = "3dsDrop/2.0"
    protocol_version = "HTTP/1.1"

    @property
    def transfer(self) -> FBITransfer:
        return self.server.transfer  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: object) -> None:
        # Route HTTP access logs into the task log instead of stderr.
        self.transfer._log("HTTP " + (fmt % args))

    def do_HEAD(self) -> None:  # noqa: N802 (stdlib handler naming)
        self._handle(head_only=True)

    def do_GET(self) -> None:  # noqa: N802 (stdlib handler naming)
        self._handle(head_only=False)

    def _handle(self, head_only: bool) -> None:
        transfer = self.transfer
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path != "/" + transfer.filename:
            self.send_error(404, "Only the selected file is available")
            return

        if transfer.cancel_event.is_set():
            self.send_error(503, "Transfer cancelled")
            return

        total = transfer.file_size
        start, end = 0, total - 1
        status = 200
        range_header = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match and total > 0:
            first, last = match.groups()
            try:
                if first:
                    start = int(first)
                    end = int(last) if last else total - 1
                elif last:
                    length = int(last)
                    start = max(0, total - length)
                    end = total - 1
                if start > end or start >= total:
                    raise ValueError("range out of bounds")
                end = min(end, total - 1)
                status = 206
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()

        transfer._log(f"3DS 开始请求文件（{self.client_address[0]}，{length} 字节）")
        transfer._download_started.set()
        if head_only or length == 0:
            transfer._download_finished.set()
            return

        sent_this_request = 0
        try:
            with open(transfer.file_path, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    if transfer.cancel_event.is_set():
                        raise TransferCancelled("用户停止推送")
                    chunk = handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
                    sent_this_request += len(chunk)
                    transfer._report_progress(sent_this_request, total)
            self.wfile.flush()
            if remaining == 0:
                transfer._download_finished.set()
        except TransferCancelled:
            raise
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as exc:
            transfer._log(f"3DS 连接中断（已发送 {sent_this_request}/{length} 字节）：{exc}")
        except OSError as exc:
            transfer._error = exc
            transfer._log(f"读取文件失败：{exc}")
        finally:
            self.close_connection = True


class FBITransfer:
    """One FBI remote-install session. Safe to start/stop repeatedly."""

    def __init__(
        self,
        file_path: str,
        host_ip: str,
        http_port: int | str,
        ds_ip: str,
        ds_port: int | str = 5000,
        response_timeout: float = 15.0,
        wait_download_timeout: float = 300.0,
        keep_serving: bool = False,
        progress_cb: ProgressCallback | None = None,
        log_cb: LogCallback | None = None,
    ) -> None:
        self.file_path = os.path.abspath(file_path)
        self.filename = os.path.basename(self.file_path)
        self.host_ip = validate_ipv4(host_ip, "本机局域网 IP")
        self.http_port = validate_port(http_port, "HTTP 端口")
        self.ds_ip = validate_ipv4(ds_ip, "3DS IP")
        self.ds_port = validate_port(ds_port, "3DS 控制端口")
        self.response_timeout = float(response_timeout)
        self.wait_download_timeout = float(wait_download_timeout)
        self.keep_serving = bool(keep_serving)
        self.progress_cb = progress_cb
        self.log_cb = log_cb

        if not os.path.isfile(self.file_path):
            raise ValueError(f"文件不存在：{self.file_path}")
        self.file_size = os.path.getsize(self.file_path)

        self.cancel_event = threading.Event()
        self._download_started = threading.Event()
        self._download_finished = threading.Event()
        self._progress_lock = threading.Lock()
        self._max_sent = 0
        self._error: OSError | None = None
        self._httpd: _ReusableThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._control_sock: socket.socket | None = None

    def _log(self, message: str) -> None:
        if self.log_cb:
            self.log_cb(message)

    def _report_progress(self, sent: int, total: int) -> None:
        with self._progress_lock:
            if sent > self._max_sent:
                self._max_sent = sent
                if self.progress_cb:
                    self.progress_cb(self._max_sent, total)

    def stop(self) -> None:
        self.cancel_event.set()
        httpd = self._httpd
        if httpd is not None:
            # shutdown() unblocks serve_forever(); server_close() releases the port.
            httpd.shutdown()
        sock = self._control_sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def run(self) -> None:
        try:
            self._run()
        finally:
            self.stop()

    def _connect_control(self) -> None:
        """Cancellable non-blocking connect (works reliably on Windows)."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._control_sock = sock
        sock.setblocking(False)
        try:
            sock.connect((self.ds_ip, self.ds_port))
        except BlockingIOError:
            pass
        except OSError as exc:
            # Windows reports WSAEWOULDBLOCK (10035) via BlockingIOError, but
            # keep errno 10035/115 covered for alternate stacks.
            if getattr(exc, "winerror", None) not in (10035, 10036, 10037) and exc.errno not in (115, 36):
                raise
        deadline = time.monotonic() + 10.0
        while not self.cancel_event.is_set():
            _, writable, _ = select.select([], [sock], [], 0.2)
            if writable:
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err:
                    raise OSError(err, os.strerror(err))
                sock.setblocking(True)
                return
            if time.monotonic() > deadline:
                raise TimeoutError("连接 3DS 控制端口超时")
        raise TransferCancelled("用户停止推送")

    def _wait_control_reply(self) -> None:
        """Poll with short timeouts so stop() never waits for a long recv."""
        assert self._control_sock is not None
        sock = self._control_sock
        sock.settimeout(0.2)
        deadline = time.monotonic() + self.response_timeout
        while not self.cancel_event.is_set():
            try:
                reply = sock.recv(1)
                if reply:
                    self._log("3DS 已接收地址；请在 3DS 上确认开始下载")
                else:
                    self._log("3DS 已关闭控制连接，等待其发起 HTTP 下载")
                return
            except socket.timeout:
                if time.monotonic() >= deadline:
                    self._log("等待 3DS 控制响应超时（若 3DS 已开始下载可忽略）")
                    return
            except OSError as exc:
                if not self.cancel_event.is_set():
                    self._log(f"读取 3DS 控制响应结束：{exc}")
                return

    def _run(self) -> None:
        if self.cancel_event.is_set():
            raise TransferCancelled("已取消")

        handler = type("BoundSingleFileHandler", (_SingleFileHandler,), {})
        try:
            self._httpd = _ReusableThreadingHTTPServer(("", self.http_port), handler)
        except OSError as exc:
            raise RuntimeError(describe_bind_error(exc, self.http_port)) from exc
        self._httpd.transfer = self  # type: ignore[attr-defined]

        self._server_thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="fbi-http-server",
            daemon=True,
        )
        self._server_thread.start()
        self._log(f"HTTP 服务已启动：0.0.0.0:{self.http_port}（仅共享 {self.filename}）")

        try:
            payload = f"{self.host_ip}:{self.http_port}/{urllib.parse.quote(self.filename)}".encode("ascii")
            self._log(f"正在连接 3DS {self.ds_ip}:{self.ds_port}，发送 {payload.decode('ascii')}")

            try:
                self._connect_control()
                if self.cancel_event.is_set():
                    raise TransferCancelled("用户停止推送")
                assert self._control_sock is not None
                self._control_sock.sendall(struct.pack("!L", len(payload)) + payload)
                self._log("下载地址已发送，等待 3DS 响应…")
                self._wait_control_reply()
            except TransferCancelled:
                raise
            except OSError as exc:
                raise RuntimeError(f"无法连接 3DS 控制端口 {self.ds_ip}:{self.ds_port}：{exc}") from exc
            finally:
                if self._control_sock is not None:
                    try:
                        self._control_sock.close()
                    except OSError:
                        pass
                    self._control_sock = None

            started_at = time.monotonic()
            while not self.cancel_event.is_set():
                if self._error is not None:
                    raise RuntimeError(f"HTTP 服务读取文件出错：{self._error}")
                if self._download_finished.is_set():
                    # Give the kernel a moment to flush the final TCP segments.
                    time.sleep(0.5)
                    self._log("文件已完整发送给 3DS")
                    if not self.keep_serving:
                        return
                    self._download_finished.clear()
                    self._download_started.clear()
                if not self._download_started.is_set():
                    if time.monotonic() - started_at > self.wait_download_timeout:
                        raise TimeoutError("等待 3DS 下载超时，请确认 3DS 与电脑在同一局域网且已确认接收")
                time.sleep(0.1)
            raise TransferCancelled("用户停止推送")
        finally:
            httpd, self._httpd = self._httpd, None
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            if self._server_thread is not None:
                self._server_thread.join(timeout=3)
                self._server_thread = None
            self._log(f"HTTP 服务已停止，端口 {self.http_port} 已释放")
