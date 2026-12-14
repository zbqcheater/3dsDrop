"""3dsDrop local web entry point (runs entirely on this computer)."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

from dsdrop.web.server import APP_VERSION, create_server


def main() -> int:
    # Internal child-process entry used by the web server for native dialogs.
    if len(sys.argv) >= 3 and sys.argv[1] == "--native-dialog":
        from dsdrop.native_picker import main as picker_main

        sys.argv = [sys.argv[0], sys.argv[2]]
        return picker_main()

    parser = argparse.ArgumentParser(description="3dsDrop 本地 Web 控制台")
    parser.add_argument("file", nargs="?", help="可选：直接指定要传输的本机文件路径（也可把文件拖到本程序/start.bat 上）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机 127.0.0.1；局域网共享可用 0.0.0.0")
    parser.add_argument("--port", type=int, default=8765, help="本地网页端口，默认 8765（被占用时自动尝试后续端口）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    server = create_server(host=args.host, port=args.port, initial_file=args.file)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    print("=" * 56)
    print(f"  3dsDrop v{APP_VERSION} 已启动（无需云服务器）")
    print(f"  本机访问：{url}")
    if server.initial_file:
        print(f"  已载入文件：{server.initial_file}")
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
        print("\n正在退出…")
    finally:
        server.manager.shutdown()
        server.browser.disconnect()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
