"""起動時に開くウィンドウ。実際の Edge は起動せず、呼び出し方だけを確かめる。"""

import pytest

from kakeibo import __main__ as launcher

URL = "http://127.0.0.1:8765/"


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """Edge のない環境にし、開こうとしたものを記録する。"""
    calls = []
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args: calls.append(args))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(url))
    return calls


def install_edge(tmp_path):
    path = tmp_path / "ProgramFiles" / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    path.parent.mkdir(parents=True)
    path.touch()
    return path


def test_Edgeがあれば専用ウィンドウで開く(opened, tmp_path):
    edge = install_edge(tmp_path)
    launcher.open_window(URL)
    ((program, *options),) = opened
    assert program == str(edge)
    assert f"--app={URL}" in options


def test_Edgeがなければ普通のブラウザで開く(opened):
    launcher.open_window(URL)
    assert opened == [URL]


def test_Edgeを起動できなければ普通のブラウザで開く(opened, tmp_path, monkeypatch):
    install_edge(tmp_path)

    def fail(args):
        raise OSError

    monkeypatch.setattr(launcher.subprocess, "Popen", fail)
    launcher.open_window(URL)
    assert opened == [URL]
