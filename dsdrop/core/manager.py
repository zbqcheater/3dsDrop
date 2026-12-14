"""Thread-safe single-task manager used by the local web server."""

from __future__ import annotations

import sys
import threading
import time
import traceback
from collections import deque
from typing import Any

from .fbi import FBITransfer, TransferCancelled
from .ftp_transfer import FTPBatchTransfer, FTPTransfer

MAX_LOG_LINES = 300


class TaskManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = "idle"  # idle | running | stopping | success | error | cancelled
        self._mode: str | None = None
        self._filename = ""
        self._total_bytes = 0
        self._transferred_bytes = 0
        self._file_index = 0
        self._file_count = 0
        self._current_file = ""
        self._message = "等待任务"
        self._logs: deque[dict[str, str]] = deque(maxlen=MAX_LOG_LINES)
        self._transfer: FBITransfer | FTPBatchTransfer | None = None
        self._thread: threading.Thread | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._samples: deque[tuple[float, int]] = deque()

    def _log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self._logs.append({"time": stamp, "text": text})

    def _on_progress(self, sent: int, total: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._transferred_bytes = sent
            self._total_bytes = total
            self._samples.append((now, sent))
            while self._samples and now - self._samples[0][0] > 3.0:
                self._samples.popleft()

    def _on_file(self, index: int, count: int, label: str) -> None:
        with self._lock:
            self._file_index = index
            self._file_count = count
            self._current_file = label
            self._message = f"正在传输第 {index}/{count} 个文件"

    def _speed_locked(self) -> float:
        if len(self._samples) < 2 or self._state not in ("running", "stopping"):
            return 0.0
        t0, b0 = self._samples[0]
        t1, b1 = self._samples[-1]
        elapsed = t1 - t0
        return max(0.0, (b1 - b0) / elapsed) if elapsed > 0 else 0.0

    def is_busy(self) -> bool:
        with self._lock:
            return self._state in ("running", "stopping")

    def start(self, mode: str, params: dict[str, Any]) -> None:
        with self._lock:
            if self._state in ("running", "stopping"):
                raise RuntimeError("已有任务正在运行，请先停止当前任务")

        if mode == "ftp_batch":
            transfer: FBITransfer | FTPBatchTransfer = FTPBatchTransfer(
                host=str(params.get("ftp_host") or ""),
                port=params.get("ftp_port") or 21,
                username=str(params.get("ftp_username") or "anonymous"),
                password=str(params.get("ftp_password") or ""),
                tasks=params.get("tasks") or [],
                overwrite=bool(params.get("overwrite", True)),
                progress_cb=self._on_progress,
                file_cb=self._on_file,
                log_cb=self._log,
            )
            label = f"FTP 队列（{len(transfer.tasks)} 个文件）"
        else:
            file_path = str(params.get("file_path") or "").strip()
            if not file_path:
                raise ValueError("请先选择本机文件")
            common = {
                "file_path": file_path,
                "progress_cb": self._on_progress,
                "log_cb": self._log,
            }
            if mode == "ftp":
                transfer = FTPTransfer(
                    host=str(params.get("ftp_host") or ""),
                    port=params.get("ftp_port") or 21,
                    username=str(params.get("ftp_username") or "anonymous"),
                    password=str(params.get("ftp_password") or ""),
                    remote_dir=str(params.get("ftp_remote_dir") or "/"),
                    **common,
                )
            elif mode == "fbi":
                transfer = FBITransfer(
                    host_ip=str(params.get("fbi_host_ip") or ""),
                    http_port=params.get("fbi_http_port") or 8080,
                    ds_ip=str(params.get("fbi_ds_ip") or ""),
                    ds_port=params.get("fbi_ds_port") or 5000,
                    keep_serving=bool(params.get("fbi_keep_serving") or False),
                    **common,
                )
            else:
                raise ValueError(f"不支持的传输模式：{mode}")
            label = transfer.filename

        with self._lock:
            if self._state in ("running", "stopping"):
                raise RuntimeError("已有任务正在运行，请先停止当前任务")
            self._state = "running"
            self._mode = mode
            self._filename = label
            self._total_bytes = getattr(transfer, "total_size", getattr(transfer, "file_size", 0))
            self._transferred_bytes = 0
            self._file_index = 0
            self._file_count = len(transfer.tasks) if isinstance(transfer, FTPBatchTransfer) else 1
            self._current_file = ""
            self._message = "FBI 远程安装进行中" if mode == "fbi" else "FTP 传输进行中"
            self._logs.clear()
            self._samples.clear()
            self._transfer = transfer
            self._started_at = time.time()
            self._finished_at = None
            self._thread = threading.Thread(
                target=self._worker,
                args=(transfer,),
                name="transfer-worker",
                daemon=True,
            )
            thread = self._thread

        mode_name = {"fbi": "FBI 远程安装", "ftp": "FTP 直传", "ftp_batch": "FTP 文件管理"}.get(mode, mode)
        self._log(f"开始任务：模式={mode_name}，{label}")
        thread.start()

    def _worker(self, transfer: FBITransfer | FTPBatchTransfer) -> None:
        final_state = "success"
        final_message = "传输完成"
        try:
            transfer.run()
        except TransferCancelled:
            final_state = "cancelled"
            final_message = "任务已停止"
        except Exception as exc:  # surfaced to the UI in plain language
            final_state = "error"
            final_message = str(exc)
            self._log(f"错误：{final_message}")
            if sys.stderr is not None:
                traceback.print_exc()
        else:
            self._log("任务完成")
        finally:
            with self._lock:
                self._state = final_state
                self._message = final_message
                if final_state == "success":
                    self._transferred_bytes = self._total_bytes
                self._finished_at = time.time()
                self._transfer = None

    def stop(self) -> bool:
        with self._lock:
            if self._state not in ("running", "stopping"):
                return False
            self._state = "stopping"
            self._message = "正在停止并释放资源…"
            transfer = self._transfer
        self._log("收到停止请求…")
        if transfer is not None:
            transfer.stop()
        return True

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            total = self._total_bytes
            sent = self._transferred_bytes
            percent = round(sent * 100.0 / total, 1) if total > 0 else (100.0 if self._state == "success" else 0.0)
            return {
                "state": self._state,
                "mode": self._mode,
                "filename": self._filename,
                "total_bytes": total,
                "transferred_bytes": sent,
                "percent": min(100.0, percent),
                "speed_bps": round(self._speed_locked(), 1),
                "file_index": self._file_index,
                "file_count": self._file_count,
                "current_file": self._current_file,
                "message": self._message,
                "logs": list(self._logs),
                "started_at": self._started_at,
                "finished_at": self._finished_at,
            }

    def shutdown(self) -> None:
        self.stop()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
