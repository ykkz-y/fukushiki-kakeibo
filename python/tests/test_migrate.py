"""古い版の DB を、中身を残したまま今の版に直す。"""

import sqlite3

import pytest
from conftest import C, prepare_test_database

from kakeibo.accounts import list_accounts, update_account
from kakeibo.backup import backup_dir, create_backup, list_backups, restore_backup
from kakeibo.db import SCHEMA_VERSION, connect, prepare_database, schema_version
from kakeibo.payslips import list_items, update_item
from kakeibo.subscriptions import Subscription, list_subscriptions, save_subscription


def to_version_3(path):
    conn = connect(path)
    conn.executescript(
        "ALTER TABLE subscription DROP COLUMN renewal_unknown; PRAGMA user_version = 3;"
    )
    conn.close()


@pytest.fixture
def old(tmp_path):
    """科目名、給与明細の項目、サブスクを画面で変えてある、版 3 の DB。"""
    path = tmp_path / "kakeibo.db"
    prepare_test_database(path)
    conn = connect(path)
    update_account(conn, C["b"], "架空銀行", "b", 220, True)
    update_item(conn, 101, "基本給", 10, True)
    save_subscription(conn, Subscription("音楽", 1, 1_000))
    conn.close()
    to_version_3(path)
    return path


def check(path):
    conn = connect(path)
    assert schema_version(conn) == SCHEMA_VERSION
    assert {a.code: a.name for a in list_accounts(conn)}[C["b"]] == "架空銀行"
    assert {i.id: i.name for i in list_items(conn)}[101] == "基本給"
    (s,) = list_subscriptions(conn)
    assert (s.service, s.renewal_unknown) == ("音楽", False)
    conn.close()


def version_of(path):
    conn = sqlite3.connect(path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    return version


def test_起動すると写しを残して今の版になる(old):
    prepare_database(old)
    check(old)
    (saved,) = list_backups(old)
    assert saved.name.startswith("before-migrate-")
    assert version_of(backup_dir(old) / saved.name) == 3
    prepare_database(old)  # 2 回目は何もしない
    assert len(list_backups(old)) == 1


def test_直した後の定義は新しく作った場合と同じ(old, tmp_path):
    prepare_database(old)
    prepare_database(tmp_path / "new.db")
    columns = []
    for path in (old, tmp_path / "new.db"):
        conn = connect(path)
        columns.append([tuple(r) for r in conn.execute("PRAGMA table_info(subscription)")])
        conn.close()
    assert columns[0] == columns[1]


def test_古い版の写しからも戻せて写しは変わらない(old):
    saved = create_backup(old)
    prepare_database(old)
    conn = connect(old)
    conn.execute("DELETE FROM subscription")
    conn.close()
    restore_backup(old, saved.name)
    check(old)
    assert version_of(saved) == 3


@pytest.mark.parametrize(("version", "message"), [(2, "使えません"), (99, "アプリを更新")])
def test_直せない版なら何も変えずに止まる(old, version, message):
    conn = connect(old)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.close()
    with pytest.raises(RuntimeError, match=message):
        prepare_database(old)
    assert version_of(old) == version and list_backups(old) == []


def test_途中で失敗したら古い版のまま残る(old):
    conn = connect(old)
    conn.execute("ALTER TABLE subscription ADD COLUMN renewal_unknown INTEGER")  # 重複させる
    conn.close()
    with pytest.raises(sqlite3.Error):
        prepare_database(old)
    assert version_of(old) == 3
