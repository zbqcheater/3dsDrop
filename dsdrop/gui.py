"""Legacy Tkinter GUI, backed by the fixed FBITransfer core.

For the full web interface (including FTP direct upload to 3DS ftpd), run
``python app.py`` from the project root instead.
"""

import threading
from tkinter import Tk, StringVar, N, W, E, S
from tkinter import filedialog, messagebox, ttk

try:
    from . import simplelocalize
    from .core.fbi import FBITransfer, TransferCancelled
    from .core.netutils import get_lan_ip
except ImportError:  # allow ``python dsdrop/gui.py``
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dsdrop import simplelocalize
    from dsdrop.core.fbi import FBITransfer, TransferCancelled
    from dsdrop.core.netutils import get_lan_ip


active_transfer: FBITransfer | None = None


def _reset_buttons() -> None:
    stopButton.state(["disabled"])
    launchButton.state(["!disabled"])


def launch():
    global active_transfer
    if active_transfer is not None:
        return
    if filePath.get().strip() == "":
        messagebox.showwarning(localiDict["nofilemsg"]["title"], localiDict["nofilemsg"]["msg"])
        return
    if not filePath.get().endswith((".cia", ".3dsx", ".cetk", ".tik")):
        messagebox.showerror(localiDict["fileerrormsg"]["title"], localiDict["fileerrormsg"]["msg"])
        return
    if _3dsIp.get().strip() == "":
        messagebox.showwarning(localiDict["3dsiperrormsg"]["title"], localiDict["3dsiperrormsg"]["msg"])
        return

    try:
        transfer = FBITransfer(
            file_path=filePath.get().strip(),
            host_ip=ip.get().strip(),
            http_port=port.get().strip(),
            ds_ip=_3dsIp.get().strip(),
            keep_serving=True,  # legacy GUI serves until the user clicks Stop
        )
    except ValueError as exc:
        messagebox.showerror("Error", str(exc))
        return

    active_transfer = transfer
    launchButton.state(["disabled"])
    stopButton.state(["!disabled"])

    def worker():
        error: Exception | None = None
        try:
            transfer.run()
        except TransferCancelled:
            pass
        except Exception as exc:
            error = exc
        root.after(0, lambda: on_finished(error))

    threading.Thread(target=worker, name="legacy-fbi-worker", daemon=True).start()


def on_finished(error: Exception | None) -> None:
    global active_transfer
    active_transfer = None
    _reset_buttons()
    if error is not None:
        messagebox.showerror("Error", "An error occurred: " + str(error))


def stop():
    transfer = active_transfer
    if transfer is not None:
        transfer.stop()
    _reset_buttons()


def selectFile():
    selected = filedialog.askopenfilename(filetypes=[("cia files", "*.cia"), ("3dsx file", "*.3dsx")])
    if selected:
        filePath.set(selected)


localiDict = simplelocalize.setupLocalization()
root = Tk()
root.title("3dsDrop")

ip = StringVar(value=get_lan_ip())
port = StringVar(value="8080")
_3dsIp = StringVar()
filePath = StringVar()

mainFrame = ttk.Frame(root, padding="3 3 12 12")
mainFrame.grid(column=0, row=0, sticky=(N, W, E, S))
root.columnconfigure(0, weight=1)
root.rowconfigure(0, weight=1)

tipLabel = ttk.Label(mainFrame, text=localiDict["filetip"])
tipLabel.grid(row=0, column=0, columnspan=4, sticky=(W))

fileEntry = ttk.Entry(mainFrame, textvariable=filePath)
fileEntry.grid(row=1, column=0, columnspan=3, sticky=(W, E))

browseButton = ttk.Button(mainFrame, text=localiDict["browsebtn"], command=selectFile)
browseButton.grid(row=1, column=3)

ttk.Label(mainFrame, text="IP").grid(row=2, column=0)
ttk.Entry(mainFrame, textvariable=ip).grid(row=2, column=1, sticky=(W, E))
ttk.Label(mainFrame, text=localiDict["port"]).grid(row=2, column=2)
ttk.Entry(mainFrame, textvariable=port, width=4).grid(row=2, column=3)

ttk.Label(mainFrame, text=localiDict["3dsip"]).grid(row=3, column=0)
ttk.Entry(mainFrame, textvariable=_3dsIp).grid(row=3, column=1)

stopButton = ttk.Button(mainFrame, text=localiDict["stopbtn"], command=stop)
stopButton.grid(row=5, column=2)
stopButton.state(["disabled"])

launchButton = ttk.Button(mainFrame, text=localiDict["launchbtn"], command=launch)
launchButton.grid(row=5, column=3)

root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
mainFrame.bind("<Destroy>", lambda e: stop())
root.mainloop()
