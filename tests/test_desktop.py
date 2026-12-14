"""GUI tests for the native desktop window and WM_DROPFILES drag-and-drop."""

from __future__ import annotations

import ctypes
import os
import shutil
import time
import unittest
import uuid
from ctypes import wintypes
from pathlib import Path
from unittest import mock

import tkinter as tk

from dsdrop.desktop import DesktopApp
from dsdrop.win32_dnd import WM_DROPFILES


@unittest.skipUnless(os.name == "nt", "Windows native desktop tests")
class DesktopTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_tmp = Path(__file__).resolve().parent.parent / ".test_tmp"
        self.work_dir = workspace_tmp / uuid.uuid4().hex
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.file_path = self.work_dir / "drag me.cia"
        self.file_path.write_bytes(b"drag-payload")
        self._cfg_patch = mock.patch(
            "dsdrop.settings._candidate_paths",
            return_value=[self.work_dir / "config.json"],
        )
        self._cfg_patch.start()

    def tearDown(self) -> None:
        self._cfg_patch.stop()
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def _post_drop(self, hwnd: int, paths: list[str]) -> None:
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
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

        raw = ("\x00".join(paths) + "\x00\x00").encode("utf-16-le")
        header_size = ctypes.sizeof(DROPFILES)
        hdrop = kernel32.GlobalAlloc(0x0042, header_size + len(raw))
        ptr = kernel32.GlobalLock(hdrop)
        header = DROPFILES()
        header.pFiles = header_size
        header.fWide = 1
        ctypes.memmove(ptr, ctypes.byref(header), header_size)
        ctypes.memmove(ptr + header_size, raw, len(raw))
        kernel32.GlobalUnlock(hdrop)
        self.assertTrue(user32.PostMessageW(hwnd, WM_DROPFILES, hdrop, 0))

    def test_desktop_window_and_native_drop_selects_file(self) -> None:
        with mock.patch("tkinter.messagebox.showerror") as show_err:
            root = tk.Tk()
            app = DesktopApp(root)
            try:
                app._load_local(str(self.work_dir))
                deadline = time.time() + 5
                while app.local_dir != str(self.work_dir) and time.time() < deadline:
                    root.update()
                    time.sleep(0.05)
                self.assertEqual(app.local_dir, str(self.work_dir))
                self.assertEqual(len(app._drop_targets), 3)

                self._post_drop(app.local_tree.winfo_id(), [str(self.file_path)])
                deadline = time.time() + 5
                while not app.local_tree.selection() and time.time() < deadline:
                    root.update()
                    time.sleep(0.05)
                # Allow the async directory reload after the drop to settle.
                for _ in range(10):
                    root.update()
                    time.sleep(0.05)

                selected = [
                    app.local_items[i]["path"]
                    for i in app.local_tree.selection()
                    if i in app.local_items
                ]
                self.assertIn(str(self.file_path), selected)
                self.assertEqual(show_err.call_count, 0, show_err.call_args)

                # Dropping onto the FBI tab fills the FBI path directly.
                app._on_drop_fbi([str(self.file_path)])
                self.assertEqual(app.fbi_file_var.get(), str(self.file_path))
            finally:
                app.on_close()
            with self.assertRaises(tk.TclError):
                root.winfo_exists()

    def test_shared_ip_connect_retry_and_download_button(self) -> None:
        with mock.patch("tkinter.messagebox.showerror"), \
             mock.patch("tkinter.messagebox.showinfo"), \
             mock.patch("tkinter.filedialog.askdirectory", return_value=str(self.work_dir)):
            root = tk.Tk()
            app = DesktopApp(root)
            try:
                root.update()
                # 1. Shared 3DS IP across FTP and FBI tabs + per-tab port defaults.
                app.ds_ip.set("192.168.1.77")
                self.assertEqual(app._ftp_params()["ftp_host"], "192.168.1.77")
                self.assertEqual(app.shared_port.get(), "")
                app.notebook.select(app.fbi_tab)
                app._on_tab_changed()
                self.assertEqual(app.shared_port.get(), "")
                app.shared_port.set("5001")
                app.notebook.select(app.ftp_tab)
                app._on_tab_changed()
                self.assertEqual(app.shared_port.get(), "")
                app.notebook.select(app.fbi_tab)
                app._on_tab_changed()
                self.assertEqual(app.shared_port.get(), "5001")
                app.notebook.select(app.ftp_tab)
                app._on_tab_changed()

                # 2. Connect failure re-enables the Connect button.
                app.connect_btn.configure(state=tk.DISABLED)
                app._on_connect_error(RuntimeError("模拟连接失败"))
                self.assertEqual(str(app.connect_btn.cget("state")), "normal")

                # 3. Download button enabled even in drives view; asks for target folder.
                app.remote_connected = True
                app.local_is_drives = True
                app.local_dir = "::drives::"
                app._render_remote({
                    "path": "/",
                    "parent": "/",
                    "entries": [{"name": "a.cia", "is_dir": False, "size": 4, "mtime": None, "perm": ""}],
                })
                iid = next(iter(app.remote_items))
                app.remote_tree.selection_set(iid)
                app._update_action_states()
                self.assertEqual(str(app.download_btn.cget("state")), "normal")

                with mock.patch.object(app.manager, "start") as start_mock:
                    app._download_selected()
                    root.update()
                    self.assertTrue(start_mock.called)
                    args = start_mock.call_args[0]
                    self.assertEqual(args[0], "ftp_batch")
                    self.assertEqual(args[1]["tasks"][0]["local_dir"], str(self.work_dir))
            finally:
                app.on_close()

    def test_desktop_real_ftp_connect_and_download_with_up_row(self) -> None:
        from test_core import MockFTPServer

        server = MockFTPServer()
        payload = "测试内容 hello".encode("utf-8")
        server.files["/使用说明.txt"] = payload
        try:
            with mock.patch("tkinter.messagebox.showerror") as show_err, \
                 mock.patch("tkinter.messagebox.askyesno", return_value=True):
                root = tk.Tk()
                app = DesktopApp(root)
                try:
                    app._load_local(str(self.work_dir))
                    app.ds_ip.set("127.0.0.1")
                    app.shared_port.set(str(server.port))
                    app._connect_ftp()
                    deadline = time.time() + 5
                    while (not app.remote_connected or not app.remote_items) and time.time() < deadline:
                        root.update()
                        time.sleep(0.05)
                    self.assertTrue(app.remote_connected)
                    # Ensure the ".." row exists in the local pane (regression for KeyError: 'name').
                    self.assertTrue(any(e.get("up") for e in app.local_items.values()))

                    iid = next(iter(app.remote_items))
                    app.remote_tree.selection_set(iid)
                    app._download_selected()
                    deadline = time.time() + 5
                    while app.manager.is_busy() and time.time() < deadline:
                        root.update()
                        time.sleep(0.05)
                    for _ in range(10):
                        root.update()
                        time.sleep(0.05)

                    snap = app.manager.snapshot()
                    self.assertEqual(snap["state"], "success", snap["message"])
                    out = self.work_dir / "使用说明.txt"
                    self.assertTrue(out.is_file())
                    self.assertEqual(out.read_bytes(), payload)
                    self.assertEqual(show_err.call_count, 0, show_err.call_args)
                finally:
                    app.on_close()
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
