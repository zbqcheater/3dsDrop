"""Native Windows desktop UI for 3dsDrop (Tk + WM_DROPFILES, no browser)."""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__ as APP_VERSION
from .core.ftp_browser import FTPBrowser
from .core.fs_utils import list_local_dir
from .core.manager import TaskManager
from .core.netutils import get_lan_ip
from .native_picker import clipboard_file_path
from .settings import SettingsStore
from .win32_dnd import DropTarget


def format_bytes(size: float | int | None) -> str:
    if size is None or size < 0:
        return ""
    if size == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while idx < len(units) - 1 and size >= 1024 ** (idx + 1):
        idx += 1
    value = size / (1024 ** idx)
    return f"{value:.0f} {units[idx]}" if idx == 0 else f"{value:.2f} {units[idx]}"


def format_time(ts: float | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y/%m/%d %H:%M:%S", time.localtime(ts))


def join_local(directory: str, name: str) -> str:
    if not directory or directory == "::drives::":
        return name
    return os.path.join(directory, name)


def join_remote(directory: str, name: str) -> str:
    if not directory or directory == "/":
        return "/" + name
    return directory.rstrip("/") + "/" + name


class _DropSink:
    """Thread-safe sink used by WNDPROC without touching Tk."""

    def __init__(self, target: str, out: "queue.Queue[tuple[str, list[str]]]") -> None:
        self.target = target
        self.out = out

    def put(self, paths: list[str]) -> None:
        self.out.put((self.target, paths))


class DesktopApp:
    def __init__(self, root: tk.Tk, initial_file: str | None = None) -> None:
        self.root = root
        self.manager = TaskManager()
        self.browser = FTPBrowser()
        self.settings = SettingsStore()
        self._closing = False
        self._last_log_count = 0
        self._last_state = "idle"
        self._last_finished_at: float | None = None
        self._last_mode: str | None = None
        self._last_download_names: list[str] = []
        self._writability_warning: str | None = None
        self._drop_targets: list[DropTarget] = []
        self._ui_queue: queue.Queue[tuple[Callable[[Any], None], Any]] = queue.Queue()
        self._drop_queue: queue.Queue[tuple[str, list[str]]] = queue.Queue()

        self.local_dir = ""
        self.local_parent: str | None = None
        self.local_is_drives = False
        self.local_items: dict[str, dict[str, Any]] = {}

        self.remote_connected = False
        self.remote_path = "/"
        self.remote_parent = "/"
        self.remote_items: dict[str, dict[str, Any]] = {}

        self._build_ui()
        self._load_settings(initial_file)
        self._bind_events()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(50, self._drain_ui_queue)
        self.root.after(100, self._poll_status)
        self.root.after(150, self._init_local_dir)

    def _init_local_dir(self) -> None:
        target = self._default_local_dir()
        self._load_local(target)
        if target and os.path.isdir(target):
            self._async(
                lambda: self._check_dir_writable(target),
                self._on_writable_checked,
            )

    @staticmethod
    def _check_dir_writable(directory: str) -> str | None:
        probe = os.path.join(directory, f".3dsdrop_write_test_{os.getpid()}.tmp")
        try:
            with open(probe, "wb") as handle:
                handle.write(b"")
            os.remove(probe)
            return None
        except OSError:
            return directory

    def _on_writable_checked(self, bad_dir: str | None) -> None:
        if bad_dir and not self._closing:
            self._writability_warning = "（当前目录不可写：若从沙箱/浏览器启动请改为资源管理器双击运行，或切换其他目录）"
            self._update_action_states()

    def _default_local_dir(self) -> str:
        if self.local_dir and self.local_dir != "::drives::" and os.path.isdir(self.local_dir):
            return self.local_dir
        for candidate in (Path.home() / "Downloads", Path.home() / "Desktop", Path.home()):
            if candidate.is_dir():
                return str(candidate)
        return ""

    # ---------- UI construction ----------

    def _build_ui(self) -> None:
        self.ds_ip = tk.StringVar()
        self.shared_port = tk.StringVar(value="")
        self._port_memory = {"ftp": "", "fbi": ""}
        self._current_tab = "ftp"
        self.root.report_callback_exception = self._on_ui_exception
        self.root.title("3dsDrop · 3DS 文件管理器")
        self.root.geometry("1180x800")
        self.root.minsize(900, 660)

        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Treeview", rowheight=24, font=("Microsoft YaHei UI", 9))
        style.configure("TButton", padding=(10, 4), font=("Microsoft YaHei UI", 9))
        style.configure("TLabel", font=("Microsoft YaHei UI", 9))
        style.configure("TEntry", padding=3)
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 9, "bold"))

        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        # Shared 3DS connection bar above the tabs.
        top_conn = ttk.LabelFrame(outer, text=" 3DS 连接（FTP 与 FBI 共用） ", padding=(10, 6))
        top_conn.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(top_conn, text="3DS IP:").pack(side=tk.LEFT)
        ttk.Entry(top_conn, textvariable=self.ds_ip, width=18).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(top_conn, text="端口:").pack(side=tk.LEFT)
        ttk.Entry(top_conn, textvariable=self.shared_port, width=8).pack(side=tk.LEFT, padx=(4, 8))
        ttk.Label(
            top_conn,
            text="（端口可留空：FTP 默认 21、FBI 默认 5000；手动填写则按所填端口连接）",
            foreground="#666",
        ).pack(side=tk.LEFT)

        vpanes = ttk.PanedWindow(outer, orient=tk.VERTICAL)
        vpanes.pack(fill=tk.BOTH, expand=True)

        self.notebook = ttk.Notebook(vpanes)
        bottom = ttk.Frame(vpanes)
        vpanes.add(self.notebook, weight=3)
        vpanes.add(bottom, weight=1)

        self.ftp_tab = ttk.Frame(self.notebook, padding=8)
        self.fbi_tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.ftp_tab, text="  FTP 文件管理器（ftpd）  ")
        self.notebook.add(self.fbi_tab, text="  FBI 远程安装  ")

        self._build_ftp_tab()
        self._build_fbi_tab()
        self._build_bottom(bottom)

    def _build_ftp_tab(self) -> None:
        conn = ttk.Frame(self.ftp_tab)
        conn.pack(fill=tk.X, pady=(0, 8))

        self.ftp_user = tk.StringVar(value="anonymous")
        self.ftp_pass = tk.StringVar()

        ttk.Label(conn, text="FTP 用户:").pack(side=tk.LEFT)
        ttk.Entry(conn, textvariable=self.ftp_user, width=12).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(conn, text="密码（匿名留空）:").pack(side=tk.LEFT)
        ttk.Entry(conn, textvariable=self.ftp_pass, width=12, show="*").pack(side=tk.LEFT, padx=(4, 10))

        self.connect_btn = ttk.Button(conn, text="连接 FTP", style="Accent.TButton", command=self._connect_ftp)
        self.connect_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.disconnect_btn = ttk.Button(conn, text="断开", command=self._disconnect_ftp, state=tk.DISABLED)
        self.disconnect_btn.pack(side=tk.LEFT)

        self.ftp_status_var = tk.StringVar(value="未连接（请先在 3DS 上启动 ftpd，可将文件拖到右侧直接上传）")
        ttk.Label(self.ftp_tab, textvariable=self.ftp_status_var, foreground="#555").pack(fill=tk.X, pady=(0, 6))

        panes = ttk.PanedWindow(self.ftp_tab, orient=tk.HORIZONTAL)
        panes.pack(fill=tk.BOTH, expand=True)

        # Left: local computer
        left = ttk.Frame(panes, padding=(0, 0, 6, 0))
        right = ttk.Frame(panes, padding=(6, 0, 0, 0))
        panes.add(left, weight=1)
        panes.add(right, weight=1)

        left_head = ttk.Frame(left)
        left_head.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(left_head, text="本机电脑", font=("Microsoft YaHei UI", 10, "bold")).pack(side=tk.LEFT)
        ttk.Button(left_head, text="盘符", width=6, command=lambda: self._load_local("::drives::")).pack(side=tk.RIGHT, padx=2)
        self.local_refresh_btn = ttk.Button(left_head, text="刷新", width=6, command=lambda: self._load_local(self.local_dir))
        self.local_refresh_btn.pack(side=tk.RIGHT, padx=2)
        self.local_up_btn = ttk.Button(left_head, text="↑ 上级", width=7, command=self._local_up)
        self.local_up_btn.pack(side=tk.RIGHT, padx=2)

        self.local_path_var = tk.StringVar()
        local_path_entry = ttk.Entry(left, textvariable=self.local_path_var)
        local_path_entry.pack(fill=tk.X, pady=(0, 4))

        self.local_tree = self._make_tree(
            left,
            columns=("size", "mtime"),
            headings=(("name", "名称", 260), ("size", "大小", 90), ("mtime", "修改时间", 130)),
        )
        self.local_summary_var = tk.StringVar(value="已选 0 个文件（可将文件拖到此列表选中）")
        ttk.Label(left, textvariable=self.local_summary_var, foreground="#555").pack(fill=tk.X, pady=(4, 0))

        # Right: 3DS remote
        right_head = ttk.Frame(right)
        right_head.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(right_head, text="3DS 远程目录", font=("Microsoft YaHei UI", 10, "bold")).pack(side=tk.LEFT)
        self.remote_delete_btn = ttk.Button(right_head, text="删除选中", width=9, command=self._delete_remote, state=tk.DISABLED)
        self.remote_delete_btn.pack(side=tk.RIGHT, padx=2)
        self.remote_mkdir_btn = ttk.Button(right_head, text="＋ 新建", width=7, command=self._mkdir_remote, state=tk.DISABLED)
        self.remote_mkdir_btn.pack(side=tk.RIGHT, padx=2)
        self.remote_refresh_btn = ttk.Button(right_head, text="刷新", width=6, command=lambda: self._load_remote(self.remote_path), state=tk.DISABLED)
        self.remote_refresh_btn.pack(side=tk.RIGHT, padx=2)
        self.remote_up_btn = ttk.Button(right_head, text="↑ 上级", width=7, command=self._remote_up, state=tk.DISABLED)
        self.remote_up_btn.pack(side=tk.RIGHT, padx=2)

        self.remote_path_var = tk.StringVar(value="/")
        remote_path_entry = ttk.Entry(right, textvariable=self.remote_path_var)
        remote_path_entry.pack(fill=tk.X, pady=(0, 4))

        self.remote_tree = self._make_tree(
            right,
            columns=("size", "mtime", "perm"),
            headings=(("name", "名称", 220), ("size", "大小", 80), ("mtime", "修改时间", 120), ("perm", "权限", 75)),
        )
        self.remote_summary_var = tk.StringVar(value="未连接")
        ttk.Label(right, textvariable=self.remote_summary_var, foreground="#555").pack(fill=tk.X, pady=(4, 0))

        actions = ttk.Frame(self.ftp_tab)
        actions.pack(fill=tk.X, pady=(10, 0))
        self.upload_btn = ttk.Button(
            actions, text="上传选中文件到当前目录 →", style="Accent.TButton",
            command=self._upload_selected, state=tk.DISABLED,
        )
        self.upload_btn.pack(side=tk.LEFT, expand=True, padx=(60, 8))
        self.download_btn = ttk.Button(
            actions, text="← 下载选中文件到本机目录",
            command=self._download_selected, state=tk.DISABLED,
        )
        self.download_btn.pack(side=tk.LEFT, expand=True, padx=(8, 60))

        # Native drag-and-drop targets
        if sys.platform.startswith("win"):
            self._drop_targets.append(DropTarget(self.local_tree, self._make_drop_sink("local")))
            self._drop_targets.append(DropTarget(self.remote_tree, self._make_drop_sink("remote")))

        # Bind path entries after widgets exist
        local_path_entry.bind("<Return>", lambda e: self._load_local(self.local_path_var.get().strip()))
        remote_path_entry.bind("<Return>", lambda e: self._load_remote(self.remote_path_var.get().strip()))

    def _build_fbi_tab(self) -> None:
        file_box = ttk.LabelFrame(self.fbi_tab, text=" 1. 选择本机文件（也可直接把文件拖到此页） ", padding=12)
        file_box.pack(fill=tk.X, pady=(0, 12))

        self.fbi_file_var = tk.StringVar()
        row = ttk.Frame(file_box)
        row.pack(fill=tk.X)
        ttk.Entry(row, textvariable=self.fbi_file_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        ttk.Button(row, text="本机浏览…", command=self._browse_fbi_file).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="粘贴路径", command=self._paste_fbi_file).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="清除", command=lambda: self.fbi_file_var.set("")).pack(side=tk.LEFT, padx=4)

        self.fbi_file_info_var = tk.StringVar(value="尚未选择文件")
        ttk.Label(file_box, textvariable=self.fbi_file_info_var, foreground="#555").pack(fill=tk.X, pady=(8, 0))

        settings_box = ttk.LabelFrame(self.fbi_tab, text=" 2. FBI Remote Install 设置 ", padding=12)
        settings_box.pack(fill=tk.X)

        self.fbi_host_ip = tk.StringVar(value=get_lan_ip())
        self.fbi_http_port = tk.StringVar(value="8080")
        self.fbi_keep = tk.BooleanVar(value=False)

        grid = ttk.Frame(settings_box)
        grid.pack(fill=tk.X)
        fields = [
            ("本机局域网 IP:", self.fbi_host_ip, 20),
            ("本机 HTTP 端口:", self.fbi_http_port, 10),
        ]
        for idx, (label, var, width) in enumerate(fields):
            r, c = divmod(idx, 2)
            ttk.Label(grid, text=label).grid(row=r, column=c * 2, sticky=tk.W, padx=(0, 6), pady=6)
            ttk.Entry(grid, textvariable=var, width=width).grid(row=r, column=c * 2 + 1, sticky=tk.W, padx=(0, 24), pady=6)

        ttk.Checkbutton(
            settings_box, text="文件发完后保持 HTTP 服务（用于给多台 3DS 连续安装，手动停止才释放端口）",
            variable=self.fbi_keep,
        ).pack(anchor=tk.W, pady=(8, 4))
        ttk.Label(
            settings_box,
            text="请先在 3DS 上打开 FBI → Remote Install，并确保 3DS 与电脑在同一局域网。",
            foreground="#555",
        ).pack(anchor=tk.W)

        self.start_fbi_btn = ttk.Button(
            self.fbi_tab, text="开始 FBI 远程安装", style="Accent.TButton", command=self._start_fbi,
        )
        self.start_fbi_btn.pack(anchor=tk.W, pady=16)

        self.fbi_file_var.trace_add("write", lambda *_: self._update_fbi_file_info())
        if sys.platform.startswith("win"):
            self._drop_targets.append(DropTarget(self.fbi_tab, self._make_drop_sink("fbi")))

    def _build_bottom(self, parent: ttk.Frame) -> None:
        prog = ttk.LabelFrame(parent, text=" 传输进度 ", padding=6)
        prog.pack(fill=tk.X, pady=(0, 6))

        top = ttk.Frame(prog)
        top.pack(fill=tk.X)
        self.progress_var = tk.DoubleVar(value=0.0)
        ttk.Progressbar(top, variable=self.progress_var, maximum=100.0).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.stop_btn = ttk.Button(top, text="停止传输", command=self._stop_task, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT)

        self.progress_msg_var = tk.StringVar(value="空闲")
        ttk.Label(prog, textvariable=self.progress_msg_var).pack(fill=tk.X, pady=(6, 2))
        self.progress_stats_var = tk.StringVar(value="0%  ·  0 B / 0 B")
        ttk.Label(prog, textvariable=self.progress_stats_var, foreground="#555").pack(fill=tk.X)

        log_box = ttk.LabelFrame(parent, text=" 运行日志 ", padding=6)
        log_box.pack(fill=tk.BOTH, expand=False)
        self.log_text = tk.Text(
            log_box, height=6, state=tk.DISABLED, wrap=tk.WORD,
            font=("Consolas", 9), background="#10151f", foreground="#d8e0ee",
        )
        scroll = ttk.Scrollbar(log_box, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def _make_tree(
        self,
        parent: ttk.Frame,
        columns: tuple[str, ...],
        headings: tuple[tuple[str, str, int], ...],
    ) -> ttk.Treeview:
        wrap = ttk.Frame(parent)
        wrap.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(wrap, columns=columns, show="tree headings", selectmode="extended", height=8)
        tree.heading("#0", text=headings[0][1])
        tree.column("#0", width=headings[0][2], anchor=tk.W)
        for col, title, width in headings[1:]:
            tree.heading(col, text=title)
            tree.column(col, width=width, anchor=tk.E if col == "size" else tk.W, stretch=False)
        scroll = ttk.Scrollbar(wrap, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return tree

    # ---------- Events & helpers ----------

    def _bind_events(self) -> None:
        self.local_tree.bind("<Double-Button-1>", self._on_local_double)
        self.local_tree.bind("<<TreeviewSelect>>", lambda e: self._update_action_states())
        self.remote_tree.bind("<Double-Button-1>", self._on_remote_double)
        self.remote_tree.bind("<<TreeviewSelect>>", lambda e: self._update_action_states())
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _on_tab_changed(self, _event: object = None) -> None:
        if self._closing:
            return
        self._port_memory[self._current_tab] = self.shared_port.get().strip()
        new_tab = "fbi" if self.notebook.index(self.notebook.select()) == 1 else "ftp"
        self._current_tab = new_tab
        self.shared_port.set(self._port_memory[new_tab])

    def _make_drop_sink(self, target: str) -> _DropSink:
        return _DropSink(target, self._drop_queue)

    def _select_local_names(self, names: list[str]) -> None:
        if not names:
            return
        wanted = {os.path.normcase(n) for n in names}
        for iid, item in self.local_items.items():
            if not item["is_dir"] and os.path.normcase(item["name"]) in wanted:
                self.local_tree.selection_add(iid)
                self.local_tree.see(iid)
        self._update_action_states()

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                callback, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            callback(payload)
        while True:
            try:
                target, paths = self._drop_queue.get_nowait()
            except queue.Empty:
                break
            if target == "local":
                self._on_drop_local(paths)
            elif target == "remote":
                self._on_drop_remote(paths)
            elif target == "fbi":
                self._on_drop_fbi(paths)
        self.root.after(50, self._drain_ui_queue)

    def _async(
        self,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        def worker() -> None:
            try:
                result = fn()
            except Exception as exc:
                # Never touch Tk from a worker thread; hand off via queue.
                self._ui_queue.put((on_error or self._show_error, exc))
            else:
                self._ui_queue.put((on_ok, result))

        threading.Thread(target=worker, daemon=True).start()

    def _show_error(self, exc: Exception) -> None:
        if self._closing:
            return
        messagebox.showerror("3dsDrop", str(exc), parent=self.root)
        self.ftp_status_var.set(str(exc))

    def _on_ui_exception(self, exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
        if self._closing:
            return
        messagebox.showerror(
            "3dsDrop 界面错误",
            f"{exc_type.__name__}: {exc}",
            parent=self.root,
        )

    def _load_settings(self, initial_file: str | None) -> None:
        data = self.settings.get_all()
        shared_ip = data.get("ds_ip") or data.get("ftp_host") or data.get("fbi_ds_ip")
        if shared_ip:
            self.ds_ip.set(str(shared_ip))
        if data.get("ftp_port"):
            self._port_memory["ftp"] = str(data["ftp_port"])
        if data.get("fbi_ds_port"):
            self._port_memory["fbi"] = str(data["fbi_ds_port"])
        mapping = {
            "ftp_username": self.ftp_user,
            "fbi_host_ip": self.fbi_host_ip,
            "fbi_http_port": self.fbi_http_port,
        }
        for key, var in mapping.items():
            if key in data and data[key] is not None:
                var.set(str(data[key]))
        if isinstance(data.get("fbi_keep_serving"), bool):
            self.fbi_keep.set(data["fbi_keep_serving"])
        if isinstance(data.get("local_path"), str):
            self.local_dir = data["local_path"]
        chosen = initial_file or data.get("file_path")
        if isinstance(chosen, str) and chosen:
            self.fbi_file_var.set(chosen)
        if (initial_file or data.get("mode") == "fbi"):
            self._current_tab = "fbi"
            self.notebook.select(self.fbi_tab)
        self.shared_port.set(self._port_memory[self._current_tab])

    def _save_settings(self) -> None:
        self._port_memory[self._current_tab] = self.shared_port.get().strip()
        self.settings.update({
            "mode": self._current_tab,
            "file_path": self.fbi_file_var.get().strip(),
            "local_path": self.local_dir if not self.local_is_drives else "",
            "ds_ip": self.ds_ip.get().strip(),
            "ftp_host": self.ds_ip.get().strip(),
            "ftp_port": self._port_memory["ftp"],
            "ftp_username": self.ftp_user.get().strip(),
            "fbi_ds_ip": self.ds_ip.get().strip(),
            "fbi_ds_port": self._port_memory["fbi"],
            "fbi_host_ip": self.fbi_host_ip.get().strip(),
            "fbi_http_port": self.fbi_http_port.get().strip(),
            "fbi_keep_serving": self.fbi_keep.get(),
        })

    # ---------- Local browser ----------

    def _load_local(self, path: str) -> None:
        self._async(
            lambda: list_local_dir(path),
            self._render_local,
        )

    def _render_local(self, data: dict[str, Any]) -> None:
        if self._closing:
            return
        if data["path"] != self.local_dir:
            self._writability_warning = None
        self.local_dir = data["path"]
        self.local_parent = data["parent"]
        self.local_is_drives = data["is_drives"]
        self.local_items.clear()
        self.local_tree.delete(*self.local_tree.get_children())

        self.local_path_var.set("::drives::（双击盘符进入）" if data["is_drives"] else data["path"])
        self.local_up_btn.configure(state=tk.NORMAL if data["parent"] else tk.DISABLED)

        if data["parent"]:
            iid = self.local_tree.insert("", tk.END, text="📁 ..", values=("", ""))
            self.local_items[iid] = {"is_dir": True, "path": data["parent"], "up": True}

        for entry in data["entries"]:
            full = entry["name"] if entry["is_drive"] else join_local(data["path"], entry["name"])
            icon = "💽" if entry["is_drive"] else ("📁" if entry["is_dir"] else "📄")
            iid = self.local_tree.insert(
                "", tk.END, text=f"{icon} {entry['name']}",
                values=("" if entry["is_dir"] else format_bytes(entry["size"]), format_time(entry["mtime"])),
            )
            self.local_items[iid] = {"is_dir": entry["is_dir"], "path": full, "name": entry["name"], "size": entry["size"]}
        self._update_action_states()

    def _on_local_double(self, event: tk.Event) -> None:
        iid = self.local_tree.identify_row(event.y)
        if not iid or iid not in self.local_items:
            return
        item = self.local_items[iid]
        if item["is_dir"]:
            self._load_local(item["path"])

    def _local_up(self) -> None:
        if self.local_parent:
            self._load_local(self.local_parent)

    # ---------- Remote browser ----------

    def _ftp_params(self) -> dict[str, Any]:
        return {
            "ftp_host": self.ds_ip.get().strip(),
            "ftp_port": self.shared_port.get().strip() or "21",
            "ftp_username": self.ftp_user.get().strip() or "anonymous",
            "ftp_password": self.ftp_pass.get(),
        }

    def _connect_ftp(self) -> None:
        host = self.ds_ip.get().strip()
        if not host:
            messagebox.showwarning("3dsDrop", "请填写 3DS IP", parent=self.root)
            return
        self.connect_btn.configure(state=tk.DISABLED)
        self.ftp_status_var.set(f"正在连接 {host}:{self.shared_port.get().strip() or '21'} …")
        params = self._ftp_params()
        self._async(
            lambda: self.browser.connect(params["ftp_host"], params["ftp_port"], params["ftp_username"], params["ftp_password"]),
            lambda res: self._on_connected(res, params["ftp_host"]),
            on_error=self._on_connect_error,
        )

    def _on_connect_error(self, exc: Exception) -> None:
        self.connect_btn.configure(state=tk.NORMAL)
        self._show_error(exc)

    def _on_connected(self, res: dict[str, Any], host: str) -> None:
        self.connect_btn.configure(state=tk.NORMAL)
        self.disconnect_btn.configure(state=tk.NORMAL)
        for btn in (self.remote_refresh_btn, self.remote_mkdir_btn):
            btn.configure(state=tk.NORMAL)
        self.remote_connected = True
        self.ftp_status_var.set(f"已连接 {host}（{res.get('welcome', '').splitlines()[0] if res.get('welcome') else 'FTP 就绪'}）")
        self._save_settings()
        self._load_remote(res.get("pwd") or "/")
        self._update_action_states()

    def _disconnect_ftp(self) -> None:
        self.browser.disconnect()
        self.remote_connected = False
        self.remote_items.clear()
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.connect_btn.configure(state=tk.NORMAL)
        self.disconnect_btn.configure(state=tk.DISABLED)
        for btn in (self.remote_up_btn, self.remote_refresh_btn, self.remote_mkdir_btn, self.remote_delete_btn):
            btn.configure(state=tk.DISABLED)
        self.ftp_status_var.set("未连接")
        self.remote_summary_var.set("未连接")
        self._update_action_states()

    def _load_remote(self, path: str | None) -> None:
        if not self.remote_connected:
            return
        self._async(lambda: self.browser.list_dir(path), self._render_remote)

    def _render_remote(self, data: dict[str, Any]) -> None:
        if self._closing:
            return
        self.remote_path = data["path"]
        self.remote_parent = data["parent"]
        self.remote_path_var.set(data["path"])
        self.remote_items.clear()
        self.remote_tree.delete(*self.remote_tree.get_children())

        at_root = data["path"] in ("", "/")
        self.remote_up_btn.configure(state=tk.DISABLED if at_root else tk.NORMAL)
        if not at_root:
            iid = self.remote_tree.insert("", tk.END, text="📁 ..", values=("", "", ""))
            self.remote_items[iid] = {"is_dir": True, "path": data["parent"], "up": True}

        for entry in data["entries"]:
            full = join_remote(data["path"], entry["name"])
            icon = "📁" if entry["is_dir"] else "📄"
            iid = self.remote_tree.insert(
                "", tk.END, text=f"{icon} {entry['name']}",
                values=(
                    "" if entry["is_dir"] else format_bytes(entry["size"]),
                    format_time(entry["mtime"]),
                    entry.get("perm") or "",
                ),
            )
            self.remote_items[iid] = {
                "is_dir": entry["is_dir"], "path": full,
                "name": entry["name"], "size": entry["size"],
            }
        self._update_action_states()

    def _on_remote_double(self, event: tk.Event) -> None:
        iid = self.remote_tree.identify_row(event.y)
        if not iid or iid not in self.remote_items:
            return
        item = self.remote_items[iid]
        if item["is_dir"]:
            self._load_remote(item["path"])

    def _remote_up(self) -> None:
        if self.remote_path not in ("", "/"):
            self._load_remote(self.remote_parent)

    def _mkdir_remote(self) -> None:
        name = simpledialog.askstring("新建文件夹", "文件夹名称：", parent=self.root)
        if not name or not name.strip():
            return
        self._async(lambda: self.browser.mkdir(name.strip()), lambda _: self._load_remote(self.remote_path))

    def _delete_remote(self) -> None:
        selected = [self.remote_items[i] for i in self.remote_tree.selection() if i in self.remote_items]
        files = [e for e in selected if not e["is_dir"] and not e.get("up")]
        if not files:
            messagebox.showinfo("3dsDrop", "请选择要删除的文件（暂不支持批量删除非空目录）", parent=self.root)
            return
        if not messagebox.askyesno("确认删除", f"确定删除选中的 {len(files)} 个远程文件吗？此操作不可撤销。", parent=self.root):
            return

        def work() -> None:
            for item in files:
                self.browser.delete(item["path"], is_dir=False)

        self._async(work, lambda _: self._load_remote(self.remote_path))

    # ---------- Drag & drop ----------

    def _on_drop_local(self, paths: list[str]) -> None:
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            dirs = [p for p in paths if os.path.isdir(p)]
            if dirs:
                self._load_local(dirs[0])
            return
        parent = os.path.dirname(files[0])
        wanted = {os.path.normcase(os.path.abspath(p)) for p in files}

        def after_load(_: Any) -> None:
            for iid, item in self.local_items.items():
                if not item["is_dir"] and os.path.normcase(os.path.abspath(item["path"])) in wanted:
                    self.local_tree.selection_add(iid)
            self.local_tree.focus_set()
            self._update_action_states()

        self._async(lambda: list_local_dir(parent), lambda data: (self._render_local(data), after_load(data)))

    def _on_drop_remote(self, paths: list[str]) -> None:
        if not self.remote_connected:
            messagebox.showinfo("3dsDrop", "请先点击「连接」连上 3DS 的 ftpd，再拖入文件上传。", parent=self.root)
            return
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            return
        if messagebox.askyesno(
            "上传到 3DS",
            f"将拖入的 {len(files)} 个文件上传到 3DS 当前目录\n{self.remote_path} 吗？",
            parent=self.root,
        ):
            tasks = [{"direction": "upload", "local_path": p, "remote_dir": self.remote_path} for p in files]
            self._start_batch(tasks, overwrite=True)

    def _on_drop_fbi(self, paths: list[str]) -> None:
        files = [p for p in paths if os.path.isfile(p)]
        if files:
            self.fbi_file_var.set(files[0])

    # ---------- Transfers ----------

    def _update_action_states(self) -> None:
        busy = self.manager.is_busy()
        local_files = [
            self.local_items[i] for i in self.local_tree.selection()
            if i in self.local_items and not self.local_items[i]["is_dir"]
        ]
        remote_files = [
            self.remote_items[i] for i in self.remote_tree.selection()
            if i in self.remote_items and not self.remote_items[i]["is_dir"]
        ]
        total_local = sum(e.get("size") or 0 for e in local_files)
        total_remote = sum(e.get("size") or 0 for e in remote_files)

        warning = self._writability_warning or "（拖文件到此列表可选中）"
        self.local_summary_var.set(f"已选 {len(local_files)} 个文件 · {format_bytes(total_local)} {warning}")
        if self.remote_connected:
            count = len([e for e in self.remote_items.values() if not e.get("up")])
            self.remote_summary_var.set(f"共 {count} 项 · 已选 {len(remote_files)} 个文件 · {format_bytes(total_remote)}")
            self.remote_delete_btn.configure(state=tk.NORMAL if remote_files and not busy else tk.DISABLED)
        else:
            self.remote_summary_var.set("未连接")

        self.upload_btn.configure(state=tk.NORMAL if (self.remote_connected and local_files and not busy) else tk.DISABLED)
        self.download_btn.configure(
            state=tk.NORMAL if (self.remote_connected and remote_files and not busy) else tk.DISABLED
        )
        self.start_fbi_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.stop_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)

    def _upload_selected(self) -> None:
        selected = [self.local_items[i] for i in self.local_tree.selection() if i in self.local_items and not self.local_items[i]["is_dir"]]
        if not selected or not self.remote_connected:
            return
        remote_names = {e["name"] for e in self.remote_items.values() if not e.get("up")}
        conflicts = [e["name"] for e in selected if e["name"] in remote_names]
        if conflicts:
            preview = "、".join(conflicts[:5]) + (f" 等 {len(conflicts)} 个" if len(conflicts) > 5 else "")
            if not messagebox.askyesno("覆盖确认", f"3DS 当前目录已存在：{preview}\n确定覆盖吗？", parent=self.root):
                return
        tasks = [{"direction": "upload", "local_path": e["path"], "remote_dir": self.remote_path} for e in selected]
        self._start_batch(tasks, overwrite=True)

    def _download_selected(self) -> None:
        selected = [self.remote_items[i] for i in self.remote_tree.selection() if i in self.remote_items and not self.remote_items[i]["is_dir"]]
        if not selected or not self.remote_connected:
            return
        target_dir = self.local_dir
        if not target_dir or self.local_is_drives or not os.path.isdir(target_dir):
            chosen = filedialog.askdirectory(parent=self.root, title="选择下载保存到本机的文件夹")
            if not chosen:
                return
            target_dir = chosen
            self._load_local(target_dir)
        local_names = (
            {e["name"] for e in self.local_items.values() if not e["is_dir"]}
            if os.path.normcase(target_dir) == os.path.normcase(self.local_dir)
            else set()
        )
        conflicts = [e["name"] for e in selected if e["name"] in local_names or os.path.exists(os.path.join(target_dir, e["name"]))]
        overwrite = False
        if conflicts:
            preview = "、".join(conflicts[:5]) + (f" 等 {len(conflicts)} 个" if len(conflicts) > 5 else "")
            if not messagebox.askyesno("覆盖确认", f"本机目录已存在：{preview}\n确定覆盖吗？", parent=self.root):
                return
            overwrite = True
        tasks = [
            {"direction": "download", "remote_path": e["path"], "local_dir": target_dir, "size": e.get("size") or 0}
            for e in selected
        ]
        self._last_download_names = [e["name"] for e in selected]
        self._start_batch(tasks, overwrite=overwrite)

    def _start_batch(self, tasks: list[dict[str, Any]], overwrite: bool) -> None:
        params = {**self._ftp_params(), "tasks": tasks, "overwrite": overwrite}
        try:
            self.manager.start("ftp_batch", params)
        except Exception as exc:
            self._show_error(exc)
            return
        self._last_log_count = 0
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)
        self._save_settings()
        self._update_action_states()

    def _browse_fbi_file(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title="选择要传输到 3DS 的文件")
        if path:
            self.fbi_file_var.set(path)

    def _paste_fbi_file(self) -> None:
        try:
            path = clipboard_file_path()
            if path:
                self.fbi_file_var.set(path)
            else:
                messagebox.showinfo("3dsDrop", "剪贴板中没有文件，请先在资源管理器中复制文件", parent=self.root)
        except Exception as exc:
            self._show_error(exc)

    def _update_fbi_file_info(self) -> None:
        path = self.fbi_file_var.get().strip()
        if not path:
            self.fbi_file_info_var.set("尚未选择文件")
        elif os.path.isfile(path):
            self.fbi_file_info_var.set(f"文件大小：{format_bytes(os.path.getsize(path))}")
        else:
            self.fbi_file_info_var.set("已填写路径（开始时会校验文件是否存在）")

    def _start_fbi(self) -> None:
        path = self.fbi_file_var.get().strip()
        if not path:
            messagebox.showwarning("3dsDrop", "请先选择文件", parent=self.root)
            return
        if not self.ds_ip.get().strip():
            messagebox.showwarning("3dsDrop", "请填写 3DS IP", parent=self.root)
            return
        params = {
            "file_path": path,
            "fbi_ds_ip": self.ds_ip.get().strip(),
            "fbi_ds_port": self.shared_port.get().strip() or "5000",
            "fbi_host_ip": self.fbi_host_ip.get().strip(),
            "fbi_http_port": self.fbi_http_port.get().strip() or "8080",
            "fbi_keep_serving": self.fbi_keep.get(),
        }
        try:
            self.manager.start("fbi", params)
        except Exception as exc:
            self._show_error(exc)
            return
        self._last_log_count = 0
        self._save_settings()
        self._update_action_states()

    def _stop_task(self) -> None:
        self.manager.stop()
        self._update_action_states()

    # ---------- Polling & lifecycle ----------

    def _poll_status(self) -> None:
        if self._closing:
            return
        snap = self.manager.snapshot()
        state = snap["state"]
        if snap["mode"]:
            self._last_mode = snap["mode"]
        was_busy = self._last_state in ("running", "stopping")
        is_busy = state in ("running", "stopping")
        self._last_state = state
        if was_busy and state == "error":
            messagebox.showerror("3dsDrop 传输失败", snap["message"], parent=self.root)

        self.progress_var.set(snap["percent"])
        msg = snap["message"]
        if snap["current_file"]:
            msg = f"{msg}  ({snap['file_index']}/{snap['file_count']}) {snap['current_file']}"
        self.progress_msg_var.set(msg)
        speed = f"  ·  {format_bytes(snap['speed_bps'])}/s" if is_busy else ""
        self.progress_stats_var.set(
            f"{snap['percent']:.1f}%  ·  {format_bytes(snap['transferred_bytes'])} / {format_bytes(snap['total_bytes'])}{speed}"
        )

        logs = snap["logs"]
        if len(logs) < self._last_log_count:
            self._last_log_count = 0
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.delete("1.0", tk.END)
        if len(logs) > self._last_log_count:
            self.log_text.configure(state=tk.NORMAL)
            for line in logs[self._last_log_count:]:
                self.log_text.insert(tk.END, f"[{line['time']}] {line['text']}\n")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)
            self._last_log_count = len(logs)

        self._update_action_states()
        finished_now = (
            snap["finished_at"] is not None
            and snap["finished_at"] != self._last_finished_at
            and state in ("success", "error", "cancelled")
        )
        if finished_now:
            self._last_finished_at = snap["finished_at"]
        if (was_busy and not is_busy) or finished_now:
            if self._last_mode == "ftp_batch" and self.remote_connected:
                self._load_remote(self.remote_path)
            if not self.local_is_drives and self.local_dir:
                if finished_now and state == "success" and self._last_mode == "ftp_batch":
                    self._async(
                        lambda: list_local_dir(self.local_dir),
                        lambda data: (self._render_local(data), self._select_local_names(self._last_download_names)),
                    )
                else:
                    self._load_local(self.local_dir)

        self.root.after(300, self._poll_status)

    def on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._save_settings()
        self.manager.shutdown()
        self.browser.disconnect()
        self.root.destroy()


def run_desktop(initial_file: str | None = None) -> int:
    root = tk.Tk()
    app = DesktopApp(root, initial_file=initial_file)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        app.on_close()
    return 0
