# 3dsDrop

[中文说明](./README.md)

A local, dependency-free web console for transferring files to a Nintendo 3DS over your LAN. Runs entirely on your computer — no cloud server required.

## Features

- **Dual-pane FTP Manager (3DS `ftpd`)**: Browse your PC and the 3DS SD card side by side (like FileZilla). Double-click folders, multi-select files, upload/download queues, create/delete remote folders, overwrite confirmation, speed/progress display, and cancellation. Uses `MLSD` with automatic fallback to `LIST`, and reconnects transparently after idle drops.
- **FBI Remote Install**: GUI/web implementation of FBI's `servefiles` protocol (HTTP server + TCP 5000 URL push) for `.cia`, `.tik`, `.cetk`, and `.3dsx`.
- **Zero runtime dependencies**: Built entirely on the Python standard library (compatible with Python 3.10–3.15).
- **Local path only**: Uses native file dialogs, clipboard file paths, or drag-onto-launcher without uploading/copying files into a browser cache.
- **Persistent settings**: Remembers your last file, local directory, and device settings across restarts and port changes.

## Quick Start (Windows)

1. Install [Python 3](https://www.python.org/downloads/).
2. Double-click **`start.bat`** (or run `python app.py`).
3. Your browser opens `http://127.0.0.1:8765/`.

To share the UI with other devices on the same LAN:

```bash
python app.py --host 0.0.0.0
```

### Build a standalone Windows package (optional)

Double-click **`build_exe.bat`**. The portable app is generated in `dist\3dsDrop\` (copy the whole folder to another PC and run `3dsDrop.exe`).

## Usage

### FTP File Manager (3DS `ftpd`)

1. Start `ftpd` on your 3DS and note its IP address.
2. Enter the IP in the FTP connection bar (default port `21`, user `anonymous`, blank password) and click **Connect**.
3. Browse local folders on the left and the 3DS SD card on the right.
4. Select files and click **Upload** or **Download**.

### FBI Remote Install

1. Connect both the PC and 3DS to the same LAN.
2. On the 3DS, open FBI → **Remote Install**.
3. Switch to the **FBI Remote Install** tab, select a `.cia` / `.3dsx` file, verify the IPs/ports, and click **Start**.

## Tests

```bash
python -m unittest discover -s tests -v
```

## License

GPLv3 (see [LICENSE](./LICENSE)).
