"""全部の検証を1回で行う。1つでも失敗したら、終了コード 1 で終わる

使い方: python tools/check.py
python/README.md の「準備」と、Node.js 22 以降が要る。python/.venv があれば、その Python を使う。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "python"


def commands():
    venv = [p for p in (ROOT / ".venv/Scripts/python.exe", ROOT / ".venv/bin/python") if p.is_file()]
    py = str(venv[0]) if venv else sys.executable
    # 止まったときに場所が分かるよう、テスト名と、2分を超えたテストの呼び出し履歴を出す
    yield "pytest", [py, "-m", "pytest", "-v", "-o", "faulthandler_timeout=120"]
    yield "mypy", [py, "-m", "mypy"]
    for path in sorted(ROOT.glob("src/kakeibo/web/static/*.js")):
        yield path.name, ["node", "--check", str(path)]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    failed = []
    for name, command in commands():
        print(f"== {name}", flush=True)
        if subprocess.run(command, cwd=ROOT).returncode:
            failed.append(name)
    print("失敗: " + ", ".join(failed) if failed else "OK すべて通りました")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
