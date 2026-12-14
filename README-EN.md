# 3dsDrop

[中文说明](./README.md)

A native Windows desktop file manager for transferring files to a Nintendo 3DS over your LAN. Runs entirely on your computer — no browser or cloud server required.

## Features

- **Native Desktop Window**: Opens directly as a Windows app (no browser). Drag files straight into the window to select local paths or upload to the current 3DS folder.
- **Dual-pane FTP Manager (3DS `ftpd`)**: Browse your PC and the 3DS SD card side by side (like FileZilla). Multi-select files, upload/download queues, create/delete remote folders, overwrite confirmation, speed/progress display, and cancellation. Uses `MLSD` with automatic fallback to `LIST`, and reconnects transparently after idle drops.
- **FBI Remote Install**: Implementation of FBI's `servefiles` protocol (HTTP server + TCP 5000 URL push) for `.cia`, `.tik`, `.cetk`, and `.3dsx`.
- **Zero runtime dependencies**: Built entirely on the Python standard library (compatible with Python 3.10–3.15).
- **Persistent settings**: Remembers your last file, local directory, and device settings across restarts.

## Quick Start (Windows)

1. Install [Python 3](https://www.python.org/downloads/).
2. Double-click **`start.bat`** (or run `python app.py`) to open the desktop window.
3. Optional browser mode (e.g. for phone access on the same LAN): `python app.py --web --host 0.0.0.0`.

### Build a standalone Windows package (optional)

Double-click **`build_exe.bat`**. The portable desktop app is generated in `dist\3dsDrop\` (copy the whole folder to another PC and run `3dsDrop.exe`).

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
