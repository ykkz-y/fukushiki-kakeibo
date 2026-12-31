"""起動。python -m kakeibo"""

import argparse
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from kakeibo.backup import auto_backup
from kakeibo.db import prepare_database
from kakeibo.web.app import create_app

HOST = "127.0.0.1"  # この PC の中からしか接続できない
# Ubuntu では +20000。同じアプリを Windows と両方で動かしても番号が重ならないようにする
DEFAULT_PORT = 8765 if os.name == "nt" else 28765


def default_db_path() -> Path:
    """OneDrive が同期する「ドキュメント」などを避け、ホームの直下に置く。"""
    if path := os.environ.get("KAKEIBO_DB"):
        return Path(path)
    return Path.home() / "kakeibo-data" / "kakeibo.db"


def find_edge() -> Path | None:
    """Windows に入っている Edge を探す。見つからなければ None。"""
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if folder := os.environ.get(name):
            path = Path(folder) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if path.is_file():
                return path
    return None


def open_window(url: str) -> None:
    """タブもアドレス欄もない専用ウィンドウで開く。できなければ普通のブラウザで開く。"""
    if edge := find_edge():
        try:
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1280,900"])
            return
        except OSError:
            pass
    webbrowser.open(url)


def open_when_ready(server: uvicorn.Server, url: str) -> None:
    """サーバーが応答できるようになってから開く。先に開くと接続エラーの画面になる。"""
    while not server.started:
        if server.should_exit:
            return
        time.sleep(0.05)
    open_window(url)


def main() -> None:
    parser = argparse.ArgumentParser(prog="kakeibo", description="家計簿を起動する")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="DB ファイルの場所")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="ウィンドウを開かない")
    args = parser.parse_args()
    url = f"http://{HOST}:{args.port}/"

    with socket.socket() as s:
        if s.connect_ex((HOST, args.port)) == 0:
            sys.exit(f"{url} はすでに使われています。起動済みなら、このアドレスをブラウザで開いてください。")

    try:
        prepare_database(args.db)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as e:
        sys.exit(f"DB を開けませんでした：{e}")
    try:
        auto_backup(args.db)
    except (OSError, ValueError, sqlite3.Error) as e:
        print(f"自動バックアップに失敗しました。空き容量などを確認してください：{e}")
    print(f"DB: {args.db}\n画面: {url}\n終了するには Ctrl+C を押します。", flush=True)
    server = uvicorn.Server(
        uvicorn.Config(create_app(args.db), host=HOST, port=args.port, log_level="warning")
    )
    if not args.no_browser:
        # daemon=True は、起動に失敗したときにこのスレッドが終了を妨げないようにする指定
        threading.Thread(target=open_when_ready, args=(server, url), daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        pass  # Ctrl+C は通常の終了方法なので、エラーとして表示しない
    print("家計簿を終了しました。")


if __name__ == "__main__":
    main()
