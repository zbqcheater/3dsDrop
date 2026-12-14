"""Native Windows file picker and clipboard file-path reader (stdlib only).

Run as a short-lived child process so the web server never has to host a GUI
toolkit on an HTTP handler thread, and errors can be reported back verbatim.
"""

from __future__ import annotations

import base64
import ctypes
import sys
import time
from ctypes import wintypes

RESULT_MARKER = "__3DSDROP_PATH__"


def pick_file_dialog() -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        root.update()
        return filedialog.askopenfilename(
            parent=root,
            title="选择要传输到 3DS 的文件",
        ) or ""
    finally:
        root.destroy()


def clipboard_file_path() -> str:
    """Read the first file path copied in Explorer (CF_HDROP) on Windows."""
    if not sys.platform.startswith("win"):
        raise RuntimeError("读取剪贴板文件路径目前仅支持 Windows")

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32

    CF_HDROP = 13
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.03)
    if not opened:
        raise RuntimeError("剪贴板正被其他程序占用，请稍后重试")
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        if not handle:
            return ""
        hdrop = wintypes.HANDLE(handle)
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        if count == 0:
            return ""
        length = shell32.DragQueryFileW(hdrop, 0, None, 0)
        buffer = ctypes.create_unicode_buffer(length + 1)
        shell32.DragQueryFileW(hdrop, 0, buffer, length + 1)
        return buffer.value
    finally:
        user32.CloseClipboard()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    out_path = sys.argv[2] if len(sys.argv) > 2 else None
    if mode == "pick":
        path = pick_file_dialog()
    elif mode == "clipboard":
        path = clipboard_file_path()
    else:
        raise SystemExit(f"unknown native picker mode: {mode}")
    encoded = base64.b64encode((path or "").encode("utf-8")).decode("ascii")
    payload = f"\n{RESULT_MARKER}{encoded}\n"
    if out_path:
        from pathlib import Path

        Path(out_path).write_text(payload, encoding="utf-8")
    elif sys.stdout is not None:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
