"""FTP transfer backends for 3DS ``ftpd`` (single file and batch queue)."""

from __future__ import annotations

import ftplib
import os
import posixpath
import socket
import threading
from collections.abc import Callable
from typing import Any

from .fbi import TransferCancelled
from .netutils import validate_ipv4, validate_port

ProgressCallback = Callable[[int, int], None]
LogCallback = Callable[[str], None]
FileCallback = Callable[[int, int, str], None]


def normalize_remote_dir(remote_dir: str) -> str:
    text = (remote_dir or "/").strip().replace("\\", "/")
    if not text.startswith("/"):
        text = "/" + text
    while "//" in text:
        text = text.replace("//", "/")
    if not text.endswith("/"):
        text += "/"
    return text


class FTPBatchTransfer:
    """Upload and/or download a queue of files over one FTP session."""

    def __init__(
        self,
        host: str,
        port: int | str = 21,
        username: str = "anonymous",
        password: str = "",
        tasks: list[dict[str, Any]] | None = None,
        overwrite: bool = True,
        timeout: float = 15.0,
        progress_cb: ProgressCallback | None = None,
        file_cb: FileCallback | None = None,
        log_cb: LogCallback | None = None,
    ) -> None:
        self.host = validate_ipv4(host, "3DS IP")
        self.port = validate_port(port, "FTP 端口")
        self.username = (username or "anonymous").strip()
        self.password = password or ""
        self.overwrite = bool(overwrite)
        self.timeout = float(timeout)
        self.progress_cb = progress_cb
        self.file_cb = file_cb
        self.log_cb = log_cb
        self.cancel_event = threading.Event()
        self._ftp: ftplib.FTP | None = None
        self._data_sock: socket.socket | None = None

        self.tasks: list[dict[str, Any]] = []
        total = 0
        for raw in tasks or []:
            direction = raw.get("direction")
            if direction == "upload":
                local_path = os.path.abspath(str(raw["local_path"]))
                if not os.path.isfile(local_path):
                    raise ValueError(f"本机文件不存在：{local_path}")
                size = os.path.getsize(local_path)
                remote_dir = normalize_remote_dir(str(raw.get("remote_dir") or "/"))
                remote_name = posixpath.basename(str(raw.get("remote_name") or os.path.basename(local_path)))
                if not remote_name or remote_name in (".", ".."):
                    raise ValueError("远程文件名无效")
                label = f"{os.path.basename(local_path)} → {posixpath.join(remote_dir, remote_name)}"
                self.tasks.append({
                    "direction": "upload",
                    "local_path": local_path,
                    "remote_path": posixpath.join(remote_dir, remote_name),
                    "size": size,
                    "label": label,
                })
                total += size
            elif direction == "download":
                remote_path = str(raw["remote_path"]).replace("\\", "/")
                if not remote_path.startswith("/"):
                    raise ValueError(f"远程路径必须是绝对路径：{remote_path}")
                local_dir = os.path.abspath(str(raw["local_dir"]))
                if not os.path.isdir(local_dir):
                    raise ValueError(f"本机保存目录不存在：{local_dir}")
                filename = posixpath.basename(remote_path)
                if not filename or filename in (".", ".."):
                    raise ValueError(f"远程文件名无效：{remote_path}")
                local_path = os.path.join(local_dir, filename)
                if os.path.exists(local_path) and not self.overwrite:
                    raise ValueError(f"本机文件已存在：{local_path}")
                size = int(raw.get("size") or 0)
                label = f"{remote_path} → {local_path}"
                self.tasks.append({
                    "direction": "download",
                    "remote_path": remote_path,
                    "local_path": local_path,
                    "size": size,
                    "label": label,
                })
                total += size
            else:
                raise ValueError(f"未知的传输方向：{direction}")

        if not self.tasks:
            raise ValueError("请先选择要传输的文件")
        self.total_size = total
        self.filename = f"{len(self.tasks)} 个文件"

    def _log(self, message: str) -> None:
        if self.log_cb:
            self.log_cb(message)

    def stop(self) -> None:
        self.cancel_event.set()
        sock = self._data_sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        ftp = self._ftp
        if ftp is not None:
            try:
                ftp.close()
            except Exception:
                pass

    def run(self) -> None:
        ftp = ftplib.FTP()
        self._ftp = ftp
        completed = 0
        try:
            if self.cancel_event.is_set():
                raise TransferCancelled("已取消")
            self._log(f"正在连接 FTP {self.host}:{self.port} …")
            ftp.connect(self.host, self.port, timeout=self.timeout)
            ftp.login(user=self.username, passwd=self.password)
            try:
                ftp.sendcmd("OPTS UTF8 ON")
            except ftplib.FTPError:
                pass
            ftp.voidcmd("TYPE I")
            self._log(f"FTP 登录成功，共 {len(self.tasks)} 个文件待传输")

            for index, task in enumerate(self.tasks, start=1):
                if self.cancel_event.is_set():
                    raise TransferCancelled("用户取消传输")
                if self.file_cb:
                    self.file_cb(index, len(self.tasks), task["label"])
                self._log(f"[{index}/{len(self.tasks)}] {task['label']}（{task['size']} 字节）")
                if task["direction"] == "upload":
                    self._upload_one(ftp, task, completed)
                else:
                    self._download_with_retry(ftp, task, completed)
                completed += task["size"]
                if self.progress_cb:
                    self.progress_cb(completed, self.total_size)
            self._log("全部文件传输完成")
        except TransferCancelled:
            self._log("传输已取消（未传完的文件可能保留 .part 或不完整副本）")
            raise
        except (OSError, EOFError, ftplib.Error) as exc:
            if self.cancel_event.is_set():
                raise TransferCancelled("用户取消传输") from exc
            raise RuntimeError(f"FTP 传输失败：{exc}") from exc
        finally:
            self._data_sock = None
            self._ftp = None
            try:
                ftp.quit()
            except Exception:
                try:
                    ftp.close()
                except Exception:
                    pass

    def _open_data(self, ftp: ftplib.FTP, command: str) -> socket.socket:
        sock = ftp.transfercmd(command)
        self._data_sock = sock
        sock.settimeout(self.timeout)
        return sock

    def _close_data(self, sock: socket.socket) -> None:
        try:
            sock.close()
        except OSError:
            pass
        self._data_sock = None

    def _upload_one(self, ftp: ftplib.FTP, task: dict[str, Any], base_done: int) -> None:
        remote_dir = posixpath.dirname(task["remote_path"]) or "/"
        ftp.cwd(remote_dir)
        sock = self._open_data(ftp, f"STOR {posixpath.basename(task['remote_path'])}")
        sent = 0
        try:
            with open(task["local_path"], "rb") as handle:
                while True:
                    if self.cancel_event.is_set():
                        raise TransferCancelled("用户取消上传")
                    chunk = handle.read(64 * 1024)
                    if not chunk:
                        break
                    sock.sendall(chunk)
                    sent += len(chunk)
                    if self.progress_cb:
                        self.progress_cb(base_done + sent, self.total_size)
            sock.shutdown(socket.SHUT_WR)
        finally:
            self._close_data(sock)
        if self.cancel_event.is_set():
            raise TransferCancelled("用户取消上传")
        ftp.voidresp()

    def _download_with_retry(self, ftp: ftplib.FTP, task: dict[str, Any], base_done: int) -> None:
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            if self.cancel_event.is_set():
                raise TransferCancelled("用户取消下载")
            try:
                self._download_one(ftp, task, base_done)
                return
            except TransferCancelled:
                raise
            except (ConnectionResetError, TimeoutError, EOFError, ftplib.error_temp) as exc:
                last_exc = exc
                if attempt < 3:
                    self._log(f"传输中断（{exc}），正在重试（{attempt + 1}/3）…")
            except RuntimeError as exc:
                # Raised when 0 bytes arrived after an RST; worth one retry.
                if "未收到数据" in str(exc) and attempt < 3:
                    last_exc = exc
                    self._log(f"未收到数据，正在重试（{attempt + 1}/3）…")
                else:
                    raise
        raise RuntimeError(f"下载失败（已重试 3 次）：{last_exc}")

    def _download_one(self, ftp: ftplib.FTP, task: dict[str, Any], base_done: int) -> None:
        part_path = task["local_path"] + ".part"
        remote_dir = posixpath.dirname(task["remote_path"]) or "/"
        ftp.cwd(remote_dir)
        sock = self._open_data(ftp, f"RETR {posixpath.basename(task['remote_path'])}")
        received = 0
        reset_seen = False
        try:
            try:
                handle = open(part_path, "wb")
            except PermissionError as exc:
                raise RuntimeError(
                    f"没有写入权限：{part_path}\n"
                    "可能原因：程序是从沙箱/浏览器保护模式/压缩包中启动的（低完整性权限），或目录只读。\n"
                    "解决办法：从 Windows 资源管理器正常双击 3dsDrop.exe，或在左侧切换到其他可写目录（如 D:\\）。"
                ) from exc
            with handle:
                while True:
                    if self.cancel_event.is_set():
                        raise TransferCancelled("用户取消下载")
                    try:
                        chunk = sock.recv(16 * 1024)
                    except ConnectionResetError:
                        # 3DS ftpd closes sockets with SO_LINGER=0 (TCP RST).
                        # If all expected bytes already arrived, verify via 226 below.
                        reset_seen = True
                        break
                    if not chunk:
                        break
                    handle.write(chunk)
                    received += len(chunk)
                    if self.progress_cb:
                        self.progress_cb(base_done + received, self.total_size)
        finally:
            self._close_data(sock)
        if self.cancel_event.is_set():
            raise TransferCancelled("用户取消下载")
        try:
            ftp.voidresp()
        except (ConnectionResetError, EOFError, OSError):
            if not (reset_seen and received > 0):
                raise
            self._log("提示：3DS 关闭控制连接较快，已按数据接收完成处理")
        if task["size"] and received == 0:
            raise RuntimeError(f"下载失败：未收到数据（目录缓存大小为 {task['size']} 字节）")
        if task["size"] and received != task["size"]:
            self._log(f"提示：实际接收 {received} 字节，与目录缓存大小 {task['size']} 不一致，已保存接收完成的文件")
        os.replace(part_path, task["local_path"])
        self._log(f"已保存到本机：{task['local_path']}")


class FTPTransfer(FTPBatchTransfer):
    """Backward-compatible single-file upload."""

    def __init__(
        self,
        file_path: str,
        host: str,
        port: int | str = 21,
        username: str = "anonymous",
        password: str = "",
        remote_dir: str = "/",
        timeout: float = 15.0,
        progress_cb: ProgressCallback | None = None,
        log_cb: LogCallback | None = None,
    ) -> None:
        self.file_path = os.path.abspath(file_path)
        self.file_size = os.path.getsize(self.file_path) if os.path.isfile(self.file_path) else 0
        super().__init__(
            host=host,
            port=port,
            username=username,
            password=password,
            tasks=[{"direction": "upload", "local_path": file_path, "remote_dir": remote_dir}],
            timeout=timeout,
            progress_cb=progress_cb,
            log_cb=log_cb,
        )


def test_ftp_connection(
    host: str,
    port: int | str = 21,
    username: str = "anonymous",
    password: str = "",
    remote_dir: str = "/",
    timeout: float = 10.0,
) -> dict[str, str]:
    """Connect, log in, and verify the remote directory without uploading."""
    clean_host = validate_ipv4(host, "3DS IP")
    clean_port = validate_port(port, "FTP 端口")
    clean_user = (username or "anonymous").strip()
    clean_dir = normalize_remote_dir(remote_dir)

    ftp = ftplib.FTP()
    try:
        ftp.connect(clean_host, clean_port, timeout=float(timeout))
        welcome = (ftp.getwelcome() or "").strip()
        ftp.login(user=clean_user, passwd=password or "")
        try:
            ftp.sendcmd("OPTS UTF8 ON")
        except ftplib.FTPError:
            pass
        ftp.cwd(clean_dir)
        current = ftp.pwd()
        return {"welcome": welcome, "pwd": current, "user": clean_user}
    except ftplib.all_errors as exc:
        raise RuntimeError(f"FTP 连接测试失败：{exc}") from exc
    finally:
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass
