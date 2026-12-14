"""Integration tests for the 3dsDrop core and local web server (stdlib only)."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
import unittest
import urllib.error
from unittest import mock
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from dsdrop.core.fbi import FBITransfer, TransferCancelled
from dsdrop.core.ftp_browser import FTPBrowser, parse_list_line
from dsdrop.core.ftp_transfer import FTPBatchTransfer, FTPTransfer, test_ftp_connection
from dsdrop.core.fs_utils import list_local_dir
from dsdrop.core.manager import TaskManager
from dsdrop.native_picker import RESULT_MARKER
from dsdrop.web.server import create_server, run_native_picker


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Mock3DSControl:
    """Minimal FBI TCP 5000 control endpoint."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.received: bytes | None = None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
            with conn:
                header = conn.recv(4)
                if len(header) == 4:
                    size = struct.unpack("!L", header)[0]
                    self.received = conn.recv(size)
                conn.sendall(b"\x01")
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


class MockFTPServer:
    """Tiny stateful FTP server exercising MLSD/LIST/STOR/RETR/MKD/DELE."""

    def __init__(
        self,
        password: str = "",
        use_mlsd: bool = True,
        rst_on_close: bool = False,
        abrupt_rst_count: int = 0,
    ) -> None:
        self.password = password
        self.use_mlsd = use_mlsd
        self.rst_on_close = rst_on_close
        self.abrupt_rst_count = abrupt_rst_count
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.uploaded = bytearray()
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = {"/"}
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()

    def _resolve(self, cwd: str, arg: str) -> str:
        if not arg:
            return cwd
        path = arg if arg.startswith("/") else cwd.rstrip("/") + "/" + arg
        parts: list[str] = []
        for part in path.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(part)
        return "/" + "/".join(parts)

    def _accept_loop(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _send_data(self, conn: socket.socket, listener: socket.socket, payload: bytes) -> None:
        conn.sendall(b"150 Opening data connection\r\n")
        data_conn, _ = listener.accept()
        listener.close()
        with data_conn:
            if self.abrupt_rst_count > 0:
                self.abrupt_rst_count -= 1
                data_conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                conn.sendall(b"426 Connection broken\r\n")
                return
            data_conn.sendall(payload)
            if self.rst_on_close:
                # Mimic 3DS ftpd's closeSocket(): shutdown(SHUT_WR) then SO_LINGER(1, 0).
                data_conn.shutdown(socket.SHUT_WR)
                data_conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.sendall(b"226 Transfer complete\r\n")

    def _handle_client(self, conn: socket.socket) -> None:
        data_listener: socket.socket | None = None
        cwd = "/"
        authed = False
        try:
            conn.sendall(b"220 Mock ftpd ready\r\n")
            buf = b""
            while not self._stop.is_set():
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    cmd = line.decode("utf-8", errors="replace").strip()
                    verb, _, arg = cmd.partition(" ")
                    verb = verb.upper()
                    if verb == "USER":
                        conn.sendall(b"331 Password required\r\n")
                    elif verb == "PASS":
                        valid = (arg == self.password) or (self.password == "" and arg == "anonymous@")
                        if valid:
                            authed = True
                            conn.sendall(b"230 Logged in\r\n")
                        else:
                            conn.sendall(b"530 Login incorrect\r\n")
                    elif verb == "OPTS":
                        conn.sendall(b"200 UTF8 enabled\r\n")
                    elif verb in ("TYPE", "SYST"):
                        conn.sendall(b"200 OK\r\n")
                    elif verb == "PWD":
                        conn.sendall(f'257 "{cwd}" is current directory\r\n'.encode())
                    elif verb == "CWD":
                        target = self._resolve(cwd, arg)
                        if target in self.dirs:
                            cwd = target
                            conn.sendall(b"250 Directory changed\r\n")
                        else:
                            conn.sendall(b"550 No such directory\r\n")
                    elif verb == "MKD":
                        target = self._resolve(cwd, arg)
                        self.dirs.add(target)
                        conn.sendall(b"257 Directory created\r\n")
                    elif verb == "DELE":
                        target = self._resolve(cwd, arg)
                        if target in self.files:
                            del self.files[target]
                            conn.sendall(b"250 Deleted\r\n")
                        else:
                            conn.sendall(b"550 Not found\r\n")
                    elif verb == "PASV":
                        data_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        data_listener.bind(("127.0.0.1", 0))
                        data_listener.listen(1)
                        p = data_listener.getsockname()[1]
                        conn.sendall(f"227 Entering Passive Mode (127,0,0,1,{p // 256},{p % 256})\r\n".encode())
                    elif verb in ("MLSD", "LIST"):
                        if data_listener is None:
                            conn.sendall(b"425 Use PASV first\r\n")
                            continue
                        if verb == "MLSD" and not self.use_mlsd:
                            data_listener.close()
                            data_listener = None
                            conn.sendall(b"502 MLSD not implemented\r\n")
                            continue
                        target_dir = self._resolve(cwd, arg)
                        prefix = target_dir.rstrip("/") + "/"
                        out = bytearray()
                        for d in sorted(self.dirs):
                            if d != "/" and d.startswith(prefix) and "/" not in d[len(prefix):]:
                                name = d[len(prefix):]
                                if verb == "MLSD":
                                    out.extend(f"type=dir;modify=20240402195818;perm=el; {name}\r\n".encode())
                                else:
                                    out.extend(f"drwxrwxrwx 1 cdflmp cdflmp 0 Apr 02 19:58 {name}\r\n".encode())
                        for f, content in sorted(self.files.items()):
                            if f.startswith(prefix) and "/" not in f[len(prefix):]:
                                name = f[len(prefix):]
                                if verb == "MLSD":
                                    out.extend(f"type=file;size={len(content)};modify=20240402195818;perm=rw; {name}\r\n".encode())
                                else:
                                    out.extend(f"-rw-rw-rw- 1 cdflmp cdflmp {len(content)} Apr 02 19:58 {name}\r\n".encode())
                        listener, data_listener = data_listener, None
                        self._send_data(conn, listener, bytes(out))
                    elif verb == "STOR":
                        if not authed or data_listener is None:
                            conn.sendall(b"550 Not ready\r\n")
                            continue
                        target = self._resolve(cwd, arg)
                        conn.sendall(b"150 Opening data connection\r\n")
                        data_conn, _ = data_listener.accept()
                        data_listener.close()
                        data_listener = None
                        received = bytearray()
                        with data_conn:
                            data_conn.settimeout(5)
                            try:
                                while True:
                                    block = data_conn.recv(65536)
                                    if not block:
                                        break
                                    received.extend(block)
                                    self.uploaded.extend(block)
                            except (TimeoutError, OSError):
                                pass
                        self.files[target] = bytes(received)
                        conn.sendall(b"226 Transfer complete\r\n")
                    elif verb == "RETR":
                        target = self._resolve(cwd, arg)
                        if data_listener is None or target not in self.files:
                            conn.sendall(b"550 Not found\r\n")
                            continue
                        listener, data_listener = data_listener, None
                        self._send_data(conn, listener, self.files[target])
                    elif verb == "QUIT":
                        conn.sendall(b"221 Goodbye\r\n")
                        return
                    else:
                        conn.sendall(b"200 OK\r\n")
        except OSError:
            pass
        finally:
            if data_listener is not None:
                data_listener.close()
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self.sock.close()


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        # Use normal mkdir (inherits workspace permissions) rather than
        # tempfile.TemporaryDirectory, which strips inherited ACLs on Python 3.15.
        workspace_tmp = Path(__file__).resolve().parent.parent / ".test_tmp"
        self.work_dir = workspace_tmp / uuid.uuid4().hex
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.file_path = self.work_dir / "test file.cia"
        self.payload = os.urandom(256 * 1024)
        self.file_path.write_bytes(self.payload)
        self._cfg_patch = mock.patch(
            "dsdrop.settings._candidate_paths",
            return_value=[self.work_dir / "test_config.json"],
        )
        self._cfg_patch.start()

    def tearDown(self) -> None:
        self._cfg_patch.stop()
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def test_fbi_serves_only_selected_file_and_releases_port(self) -> None:
        http_port = get_free_port()
        mock = Mock3DSControl()
        done = threading.Event()
        errors: list[Exception] = []

        transfer = FBITransfer(
            file_path=str(self.file_path),
            host_ip="127.0.0.1",
            http_port=http_port,
            ds_ip="127.0.0.1",
            ds_port=mock.port,
            response_timeout=2,
            wait_download_timeout=5,
        )
        thread = threading.Thread(target=lambda: self._run_capture(transfer, done, errors), daemon=True)
        thread.start()

        self.assertTrue(mock_received(mock), "3DS control endpoint did not receive payload")
        self.assertEqual(mock.received.decode(), f"127.0.0.1:{http_port}/test%20file.cia")

        conn = http.client.HTTPConnection("127.0.0.1", http_port, timeout=5)
        conn.request("GET", "/test%20file.cia")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.read(), self.payload)
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", http_port, timeout=5)
        conn.request("GET", "/")
        self.assertEqual(conn.getresponse().status, 404)
        conn.close()

        self.assertTrue(done.wait(5), "FBI transfer did not finish after file download")
        self.assertEqual(errors, [])
        mock.close()

        # Port must be immediately rebindable without SO_REUSEADDR tricks.
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("0.0.0.0", http_port))
        probe.close()

    def test_fbi_repeated_start_stop_releases_port(self) -> None:
        http_port = get_free_port()
        for _ in range(4):
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            transfer = FBITransfer(
                file_path=str(self.file_path),
                host_ip="127.0.0.1",
                http_port=http_port,
                ds_ip="127.0.0.1",
                ds_port=listener.getsockname()[1],
            )
            thread = threading.Thread(target=lambda: self._ignore_errors(transfer), daemon=True)
            thread.start()
            time.sleep(0.15)
            transfer.stop()
            thread.join(timeout=3)
            listener.close()
            self.assertFalse(thread.is_alive())
            self.assertIsNone(transfer._httpd)

            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.bind(("0.0.0.0", http_port))
            probe.close()

    def test_fbi_port_conflict_message(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        try:
            transfer = FBITransfer(
                file_path=str(self.file_path),
                host_ip="127.0.0.1",
                http_port=port,
                ds_ip="127.0.0.1",
            )
            with self.assertRaises(RuntimeError) as ctx:
                transfer.run()
            self.assertIn("占用", str(ctx.exception))
        finally:
            blocker.close()

    def test_ftp_upload_and_test_connection(self) -> None:
        server = MockFTPServer(password="")
        server.dirs.add("/sdmc")
        try:
            info = test_ftp_connection("127.0.0.1", server.port, "anonymous", "", "/sdmc/")
            self.assertEqual(info["pwd"], "/sdmc")

            progress: list[int] = []
            transfer = FTPTransfer(
                file_path=str(self.file_path),
                host="127.0.0.1",
                port=server.port,
                username="anonymous",
                password="",
                remote_dir="/sdmc/",
                progress_cb=lambda sent, total: progress.append(sent),
            )
            transfer.run()
            self.assertEqual(bytes(server.uploaded), self.payload)
            self.assertEqual(progress[-1], len(self.payload))
        finally:
            server.close()

    def test_ftp_bad_password_and_manager_recovery(self) -> None:
        server = MockFTPServer(password="secret")
        try:
            with self.assertRaises(RuntimeError):
                test_ftp_connection("127.0.0.1", server.port, "anonymous", "wrong", "/")

            manager = TaskManager()
            with self.assertRaises(ValueError):
                manager.start("ftp", {"file_path": ""})

            manager.start(
                "ftp",
                {
                    "file_path": str(self.file_path),
                    "ftp_host": "127.0.0.1",
                    "ftp_port": server.port,
                    "ftp_username": "anonymous",
                    "ftp_password": "secret",
                    "ftp_remote_dir": "/",
                },
            )
            deadline = time.time() + 5
            while manager.is_busy() and time.time() < deadline:
                time.sleep(0.05)
            snap = manager.snapshot()
            self.assertEqual(snap["state"], "success", snap["message"])
            self.assertEqual(snap["percent"], 100.0)
        finally:
            server.close()

    def test_web_api_file_info_and_token_guard(self) -> None:
        server = create_server(
            host="127.0.0.1",
            port=get_free_port(),
            initial_file=str(self.file_path),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            html = urllib.request.urlopen(base + "/", timeout=5).read().decode()
            token = server.session_token
            self.assertIn(token, html)

            info = json.loads(urllib.request.urlopen(base + "/api/info", timeout=5).read().decode())
            self.assertEqual(info["initial_file"], str(self.file_path))

            req = urllib.request.Request(base + "/api/stop", method="POST", data=b"{}")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

            def post(path: str, payload: dict) -> dict:
                req = urllib.request.Request(
                    base + path,
                    method="POST",
                    data=json.dumps(payload).encode(),
                    headers={"X-Session-Token": token, "Content-Type": "application/json"},
                )
                return json.loads(urllib.request.urlopen(req, timeout=5).read().decode())

            result = post("/api/file-info", {"path": str(self.file_path)})
            self.assertEqual(result["size"], len(self.payload))
            self.assertEqual(result["filename"], "test file.cia")

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post("/api/file-info", {"path": str(self.work_dir / "missing.cia")})
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

            # Browser upload endpoint has been removed entirely.
            req = urllib.request.Request(
                base + "/api/upload?filename=x.cia",
                method="POST",
                data=b"abc",
                headers={"X-Session-Token": token},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post("/api/ftp/test", {"host": "not-an-ip"})
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        finally:
            server.manager.shutdown()
            server.shutdown()
            server.server_close()

    @unittest.skipUnless(os.name == "nt", "Windows clipboard CF_HDROP test")
    def test_clipboard_file_path_unicode(self) -> None:
        import ctypes
        from ctypes import wintypes

        from dsdrop.native_picker import clipboard_file_path

        cn_file = self.work_dir / "中文 测试.cia"
        cn_file.write_bytes(b"abc")
        expected = str(cn_file)

        class DROPFILES(ctypes.Structure):
            _fields_ = [
                ("pFiles", wintypes.DWORD),
                ("pt", wintypes.POINT),
                ("fNC", wintypes.BOOL),
                ("fWide", wintypes.BOOL),
            ]

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

        raw = expected.encode("utf-16-le") + b"\x00\x00\x00\x00"
        header_size = ctypes.sizeof(DROPFILES)
        hglobal = kernel32.GlobalAlloc(0x0042, header_size + len(raw))
        ptr = kernel32.GlobalLock(hglobal)
        header = DROPFILES()
        header.pFiles = header_size
        header.fWide = 1
        ctypes.memmove(ptr, ctypes.byref(header), header_size)
        ctypes.memmove(ptr + header_size, raw, len(raw))
        kernel32.GlobalUnlock(hglobal)

        self.assertTrue(user32.OpenClipboard(None))
        try:
            user32.EmptyClipboard()
            self.assertTrue(user32.SetClipboardData(13, hglobal))
        finally:
            user32.CloseClipboard()

        self.assertEqual(clipboard_file_path(), expected)

    def test_parse_list_line_formats(self) -> None:
        d = parse_list_line("drwxrwxrwx 1 cdflmp cdflmp 0 Apr 02 19:58 Nintendo 3DS")
        self.assertIsNotNone(d)
        assert d is not None
        self.assertTrue(d["is_dir"])
        self.assertEqual(d["name"], "Nintendo 3DS")
        self.assertEqual(d["owner"], "cdflmp:cdflmp")

        f = parse_list_line("-rw-rw-rw- 1 cdflmp cdflmp 4096 Apr 02 19:58 game.cia")
        self.assertIsNotNone(f)
        assert f is not None
        self.assertFalse(f["is_dir"])
        self.assertEqual(f["size"], 4096)

        dos = parse_list_line("04-02-24  07:58PM       <DIR>          roms")
        self.assertIsNotNone(dos)
        assert dos is not None
        self.assertTrue(dos["is_dir"])
        self.assertEqual(dos["name"], "roms")

    def test_list_local_dir(self) -> None:
        sub = self.work_dir / "sub"
        sub.mkdir()
        result = list_local_dir(str(self.work_dir))
        self.assertFalse(result["is_drives"])
        self.assertEqual(result["entries"][0]["name"], "sub")
        self.assertTrue(result["entries"][0]["is_dir"])
        file_entry = next(e for e in result["entries"] if e["name"] == "test file.cia")
        self.assertEqual(file_entry["size"], len(self.payload))

        drives = list_local_dir("::drives::")
        self.assertTrue(drives["is_drives"])
        self.assertGreaterEqual(len(drives["entries"]), 1)

    def test_ftp_download_permission_error_message(self) -> None:
        server = MockFTPServer()
        server.files["/a.cia"] = b"abc"
        missing_dir = self.work_dir / "not_writable"
        missing_dir.mkdir()
        batch = FTPBatchTransfer(
            host="127.0.0.1",
            port=server.port,
            tasks=[{
                "direction": "download",
                "remote_path": "/a.cia",
                "local_dir": str(missing_dir),
                "size": 3,
            }],
        )
        try:
            with mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")):
                with self.assertRaises(RuntimeError) as ctx:
                    batch.run()
            self.assertIn("没有写入权限", str(ctx.exception))
            self.assertIn("资源管理器", str(ctx.exception))
        finally:
            server.close()

    def test_ftp_download_retries_after_abrupt_rst(self) -> None:
        server = MockFTPServer(abrupt_rst_count=1)
        payload = b"retry-payload"
        server.files["/a.cia"] = payload
        download_dir = self.work_dir / "dl_retry"
        download_dir.mkdir()
        logs: list[str] = []
        batch = FTPBatchTransfer(
            host="127.0.0.1",
            port=server.port,
            tasks=[{
                "direction": "download",
                "remote_path": "/a.cia",
                "local_dir": str(download_dir),
                "size": len(payload),
            }],
            log_cb=logs.append,
        )
        try:
            batch.run()
            self.assertEqual((download_dir / "a.cia").read_bytes(), payload)
            self.assertTrue(any("重试" in line for line in logs))
        finally:
            server.close()

    def test_ftp_download_handles_3ds_rst_on_close(self) -> None:
        server = MockFTPServer(rst_on_close=True)
        server.dirs.add("/sdmc")
        payload = os.urandom(192 * 1024)
        server.files["/sdmc/使用说明.txt"] = payload
        download_dir = self.work_dir / "dl_rst"
        download_dir.mkdir()
        batch = FTPBatchTransfer(
            host="127.0.0.1",
            port=server.port,
            tasks=[{
                "direction": "download",
                "remote_path": "/sdmc/使用说明.txt",
                "local_dir": str(download_dir),
                "size": len(payload),
            }],
        )
        try:
            batch.run()
            self.assertEqual((download_dir / "使用说明.txt").read_bytes(), payload)
            self.assertFalse((download_dir / "使用说明.txt.part").exists())
        finally:
            server.close()

    def test_ftp_download_tolerates_stale_listing_size(self) -> None:
        server = MockFTPServer()
        server.files["/remote.cia"] = b"from-3ds"
        download_dir = self.work_dir / "dl"
        download_dir.mkdir()
        logs: list[str] = []
        batch = FTPBatchTransfer(
            host="127.0.0.1",
            port=server.port,
            tasks=[{
                "direction": "download",
                "remote_path": "/remote.cia",
                "local_dir": str(download_dir),
                "size": 9999,  # stale size from directory listing
            }],
            log_cb=logs.append,
        )
        try:
            batch.run()
            self.assertEqual((download_dir / "remote.cia").read_bytes(), b"from-3ds")
            self.assertTrue(any("不一致" in line for line in logs))
        finally:
            server.close()

    def test_ftp_browser_mlsd_and_list_fallback(self) -> None:
        for use_mlsd in (True, False):
            with self.subTest(use_mlsd=use_mlsd):
                server = MockFTPServer(use_mlsd=use_mlsd)
                server.dirs.update({"/sdmc", "/sdmc/CIAs"})
                server.files["/sdmc/CIAs/game.cia"] = b"12345"
                browser = FTPBrowser()
                try:
                    browser.connect("127.0.0.1", server.port)
                    root = browser.list_dir("/")
                    self.assertEqual([e["name"] for e in root["entries"]], ["sdmc"])
                    sub = browser.list_dir("/sdmc/CIAs")
                    self.assertEqual(sub["entries"][0]["name"], "game.cia")
                    self.assertEqual(sub["entries"][0]["size"], 5)
                    browser.mkdir("new folder")
                    self.assertIn("/sdmc/CIAs/new folder", server.dirs)
                    browser.delete("/sdmc/CIAs/game.cia", is_dir=False)
                    self.assertNotIn("/sdmc/CIAs/game.cia", server.files)
                finally:
                    browser.disconnect()
                    server.close()

    def test_ftp_batch_upload_and_download(self) -> None:
        server = MockFTPServer()
        server.dirs.add("/sdmc")
        second_local = self.work_dir / "第二个.cia"
        second_local.write_bytes(b"second-payload")
        server.files["/sdmc/remote.cia"] = b"from-3ds"
        download_dir = self.work_dir / "downloads"
        download_dir.mkdir()

        batch = FTPBatchTransfer(
            host="127.0.0.1",
            port=server.port,
            tasks=[
                {"direction": "upload", "local_path": str(self.file_path), "remote_dir": "/sdmc"},
                {"direction": "upload", "local_path": str(second_local), "remote_dir": "/sdmc"},
                {"direction": "download", "remote_path": "/sdmc/remote.cia", "local_dir": str(download_dir), "size": 8},
            ],
        )
        files_seen: list[int] = []
        batch.file_cb = lambda idx, count, label: files_seen.append(idx)
        try:
            batch.run()
            self.assertEqual(server.files["/sdmc/test file.cia"], self.payload)
            self.assertEqual(server.files["/sdmc/第二个.cia"], b"second-payload")
            self.assertEqual((download_dir / "remote.cia").read_bytes(), b"from-3ds")
            self.assertFalse((download_dir / "remote.cia.part").exists())
            self.assertEqual(files_seen, [1, 2, 3])
        finally:
            server.close()

    def test_web_ftp_browser_and_batch_api(self) -> None:
        ftp_server = MockFTPServer()
        ftp_server.dirs.update({"/sdmc", "/sdmc/CIAs"})
        server = create_server(host="127.0.0.1", port=get_free_port())
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        token = server.session_token

        def post(path: str, payload: dict) -> dict:
            req = urllib.request.Request(
                base + path,
                method="POST",
                data=json.dumps(payload).encode(),
                headers={"X-Session-Token": token, "Content-Type": "application/json"},
            )
            return json.loads(urllib.request.urlopen(req, timeout=5).read().decode())

        try:
            local = json.loads(urllib.request.urlopen(
                base + "/api/local/list?path=" + urllib.parse.quote(str(self.work_dir)), timeout=5
            ).read().decode())
            self.assertTrue(any(e["name"] == "test file.cia" for e in local["entries"]))

            post("/api/ftp/connect", {"host": "127.0.0.1", "port": ftp_server.port})
            listing = post("/api/ftp/list", {"path": "/sdmc"})
            self.assertEqual([e["name"] for e in listing["entries"]], ["CIAs"])

            post("/api/start", {
                "mode": "ftp_batch",
                "ftp_host": "127.0.0.1",
                "ftp_port": ftp_server.port,
                "tasks": [{"direction": "upload", "local_path": str(self.file_path), "remote_dir": "/sdmc/CIAs"}],
            })
            deadline = time.time() + 5
            while server.manager.is_busy() and time.time() < deadline:
                time.sleep(0.05)
            snap = server.manager.snapshot()
            self.assertEqual(snap["state"], "success", snap["message"])
            self.assertEqual(ftp_server.files["/sdmc/CIAs/test file.cia"], self.payload)

            refreshed = post("/api/ftp/list", {"path": "/sdmc/CIAs"})
            self.assertEqual([e["name"] for e in refreshed["entries"]], ["test file.cia"])
        finally:
            server.manager.shutdown()
            server.browser.disconnect()
            server.shutdown()
            server.server_close()
            ftp_server.close()

    def test_keepalive_post_no_body_read_no_501(self) -> None:
        server = create_server(host="127.0.0.1", port=get_free_port())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        token = server.session_token
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            # /api/stop takes no JSON parameters; its "{}" body must still be drained.
            conn.request("POST", "/api/stop", body="{}", headers={"X-Session-Token": token})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            resp.read()

            # Reuse the SAME keep-alive connection for a normal API call.
            conn.request("GET", "/api/status")
            resp2 = conn.getresponse()
            self.assertEqual(resp2.status, 200)
            self.assertIn(b'"state"', resp2.read())
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_native_picker_marker_ignores_stdout_noise(self) -> None:
        import base64

        clean = r"C:\baidunetdiskdownload\塞尔达传说\game.cia"
        noisy = (
            "some dll banner\n"
            + RESULT_MARKER
            + base64.b64encode(clean.encode("utf-8")).decode("ascii")
            + "\ncan't open file for write !"
        )
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout=noisy.encode(), stderr=b"")
        with mock.patch("dsdrop.web.server.subprocess.run", return_value=fake):
            self.assertEqual(run_native_picker("pick"), clean)

    def test_settings_persist_across_restart_and_ports(self) -> None:
        cfg = self.work_dir / "config.json"
        with mock.patch("dsdrop.settings._candidate_paths", return_value=[cfg]):
            s1 = create_server(host="127.0.0.1", port=get_free_port())
            threading.Thread(target=s1.serve_forever, daemon=True).start()
            p1 = s1.server_address[1]
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{p1}/api/settings",
                    method="POST",
                    data=json.dumps({"file_path": str(self.file_path), "ftp_host": "192.168.1.50"}).encode(),
                    headers={"X-Session-Token": s1.session_token, "Content-Type": "application/json"},
                )
                urllib.request.urlopen(req, timeout=5).read()
            finally:
                s1.shutdown()
                s1.server_close()

            s2 = create_server(host="127.0.0.1", port=get_free_port())
            threading.Thread(target=s2.serve_forever, daemon=True).start()
            try:
                info = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{s2.server_address[1]}/api/info", timeout=5
                ).read().decode())
                self.assertEqual(info["settings"]["file_path"], str(self.file_path))
                self.assertEqual(info["settings"]["ftp_host"], "192.168.1.50")
            finally:
                s2.shutdown()
                s2.server_close()

    @staticmethod
    def _run_capture(transfer: FBITransfer, done: threading.Event, errors: list[Exception]) -> None:
        try:
            transfer.run()
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()

    @staticmethod
    def _ignore_errors(transfer: FBITransfer) -> None:
        try:
            transfer.run()
        except (TransferCancelled, Exception):
            pass


def mock_received(mock: Mock3DSControl) -> bool:
    for _ in range(50):
        if mock.received is not None:
            return True
        time.sleep(0.05)
    return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
