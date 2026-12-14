"""Native Windows file drag-and-drop (WM_DROPFILES) via ctypes.

Attaches to any Tk widget's HWND so dropping files from Explorer delivers the
real local filesystem paths directly to the desktop app (no browser involved).
"""

from __future__ import annotations

import ctypes
import queue
import sys
from ctypes import wintypes

WM_DROPFILES = 0x0233
GWL_WNDPROC = -4

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class DropTarget:
    """Keep one instance alive per registered widget for the window lifetime.

    The WNDPROC callback only pushes paths into ``drop_queue`` and returns;
    it must never call back into Tk (which would re-enter Tcl from ctypes).
    """

    def __init__(self, widget: object, drop_queue: object) -> None:
        if not sys.platform.startswith("win"):
            raise RuntimeError("原生拖放目前仅支持 Windows")
        self.widget = widget
        self.drop_queue = drop_queue
        self.user32 = ctypes.windll.user32
        self.shell32 = ctypes.windll.shell32

        self.user32.GetParent.restype = wintypes.HWND
        self.user32.GetParent.argtypes = [wintypes.HWND]
        self.shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        self.shell32.DragQueryFileW.restype = wintypes.UINT
        self.shell32.DragQueryFileW.argtypes = [
            wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT
        ]
        self.shell32.DragFinish.argtypes = [wintypes.HANDLE]
        self.user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        self.user32.SetWindowLongPtrW.argtypes = [
            wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t
        ]
        self.user32.CallWindowProcW.restype = LRESULT
        self.user32.CallWindowProcW.argtypes = [
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]

        raw_id = widget.winfo_id()  # type: ignore[attr-defined]
        # Tk root wraps its client HWND in an outer top-level HWND; child
        # widgets already own a real HWND and should be subclassed directly.
        if widget is getattr(widget, "master", None) or widget.__class__.__name__ == "Tk":
            self.hwnd = self.user32.GetParent(raw_id) or raw_id
        else:
            self.hwnd = raw_id
        self._prev_proc = 0
        self._wndproc = WNDPROC(self._handle_message)

        self.shell32.DragAcceptFiles(self.hwnd, True)
        self._prev_proc = self.user32.SetWindowLongPtrW(
            self.hwnd, GWL_WNDPROC, ctypes.cast(self._wndproc, ctypes.c_void_p).value or 0
        )
        if not self._prev_proc:
            raise ctypes.WinError()

    def _extract_paths(self, hdrop: int) -> list[str]:
        count = self.shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths: list[str] = []
        for i in range(count):
            length = self.shell32.DragQueryFileW(hdrop, i, None, 0)
            buf = ctypes.create_unicode_buffer(length + 1)
            self.shell32.DragQueryFileW(hdrop, i, buf, length + 1)
            if buf.value:
                paths.append(buf.value)
        return paths

    def _handle_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_DROPFILES:
            try:
                paths = self._extract_paths(wparam)
            finally:
                self.shell32.DragFinish(wparam)
            if paths:
                self.drop_queue.put(paths)  # type: ignore[attr-defined]
            return 0
        return self.user32.CallWindowProcW(self._prev_proc, hwnd, msg, wparam, lparam)
