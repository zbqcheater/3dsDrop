"""3dsDrop entry point: native desktop window by default, optional local web UI."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

from dsdrop import __version__


def main() -> int:
    # Internal child-process entry used by the web server for native dialogs.
    if len(sys.argv) >= 3 and sys.argv[1] == "--native-dialog":
        from dsdrop.native_picker import main as picker_main

        sys.argv = [sys.argv[0], sys.argv[2]]
        return picker_main()

    parser = argparse.ArgumentParser(description="3dsDrop · 3DS 文件管理器")
    parser.add_argument("file", nargs="?", help="可选：启动时选中的本机文件路径（也可把文件拖到本程序/start.bat 上）")
    parser.add_argument("--web", action="store_true", help="使用浏览器网页模式（默认使用原生桌面窗口）")
    parser.add_argument("--host", default="127.0.0.1", help="网页模式监听地址，默认 127.0.0.1；局域网共享可用 0.0.0.0")
    parser.add_argument("--port", type=int, default=8765, help="网页模式端口，默认 8765")
    parser.add_argument("--no-browser", action="store_true", help="网页模式下不自动打开浏览器")
    args = parser.parse_args()

    if not args.web:
        from dsdrop.desktop import run_desktop

        return run_desktop(initial_file=args.file)

    from dsdrop.web.server import create_server

    server = create_server(host=args.host, port=args.port, initial_file=args.file)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    if sys.stdout is not None:
        print("=" * 56)
        print(f"  3dsDrop v{__version__} 网页模式已启动")
        print(f"  本机访问：{url}")
        if args.host == "0.0.0.0":
            from dsdrop.core.netutils import get_lan_ip

            print(f"  局域网访问：http://{get_lan_ip()}:{port}/")
        print("  关闭本窗口或按 Ctrl+C 会停止任务并释放所有端口")
        print("=" * 56)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("\n正在退出…")
    finally:
        server.manager.shutdown()
        server.browser.disconnect()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
