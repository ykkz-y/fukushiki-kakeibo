"""バックアップと復元。"""

import sqlite3

import pytest
from conftest import C, prepare_test_database, simple

from kakeibo import backup
from kakeibo.backup import auto_backup, backup_dir, create_backup, list_backups, restore_backup
from kakeibo.db import connect
from kakeibo.months import create_first_month
from kakeibo.slips import create_slip, list_slips


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "kakeibo.db"
    prepare_test_database(p)
    conn = connect(p)
    create_first_month(conn, "2604", {C["b"]: 1_000})
    conn.close()
    return p


def add_slip(path):
    conn = connect(path)
    create_slip(conn, "2604", "2026-04-01", simple("4", 100, "b"))
    conn.close()


def slip_count(path):
    conn = connect(path)
    n = len(list_slips(conn, "2604"))
    conn.close()
    return n


def test_復元すると元に戻り復元前の状態にも戻せる(path):
    saved = create_backup(path)
    add_slip(path)
    assert slip_count(path) == 2
    restore_backup(path, saved.name)
    assert slip_count(path) == 1
    (before,) = [b for b in list_backups(path) if b.name.startswith("before-restore")]
    restore_backup(path, before.name)
    assert slip_count(path) == 2


def test_同じ秒に作っても上書きしない(path):
    assert len({create_backup(path) for _ in range(3)}) == 3
    assert len(list_backups(path)) == 3


def test_自動バックアップは1日1回で古いものから消す(path, monkeypatch):
    monkeypatch.setattr(backup, "KEEP_AUTO", 2)
    manual = create_backup(path)
    for day in ("20200101", "20200102", "20200103"):
        (backup_dir(path) / f"auto-{day}-000000.db").touch()
    auto_backup(path)
    auto_backup(path)
    names = {b.name for b in list_backups(path)}
    autos = sorted(n for n in names if n.startswith("auto-"))
    assert len(autos) == 2 and autos[0] == "auto-20200103-000000.db"
    assert manual.name in names


def test_壊れたファイルや違う版では復元せず今のDBを守る(path):
    folder = backup_dir(path)
    folder.mkdir()
    (folder / "broken.db").write_bytes(b"not a database" * 100)
    other = sqlite3.connect(folder / "other.db")
    other.execute("CREATE TABLE t (x)")
    other.close()
    for name, message in (("broken.db", "壊れている"), ("other.db", "版が違う")):
        with pytest.raises(ValueError, match=message):
            restore_backup(path, name)
    assert slip_count(path) == 1


def test_フォルダの外のファイルは指定できない(path):
    with pytest.raises(ValueError, match="見つかりません"):
        restore_backup(path, "../kakeibo.db")
