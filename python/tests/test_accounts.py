"""科目の番号と入力キー。"""

import pytest
from conftest import C

from kakeibo.accounts import (
    BUSINESS,
    CARRYOVER,
    INVESTMENT_CODES,
    LIVING,
    VALUATION,
    add_account,
    list_accounts,
    update_account,
)
from kakeibo.db import connect, init_db
from kakeibo.recurring import RecurringEntry, save_recurring
from kakeibo.summary import summarize_month


def test_集計の規則で使う番号は初期データの科目を指す(conn):
    keys = {a.code: a.input_key for a in list_accounts(conn)}
    assert [keys[c] for c in (LIVING, BUSINESS, VALUATION, *INVESTMENT_CODES, CARRYOVER)] == [
        "1", "2", "24", "n", "ni", "21",
    ]


def test_番号は区分ごとに続けて振る(conn):
    assert add_account(conn, "銀行X", "asset") == 318
    assert add_account(conn, "カードX", "liability", "x") == 404
    accounts = [a.name for a in list_accounts(conn)]
    assert accounts.index("銀行X") == accounts.index("貯蓄口座") + 1


def test_区分に科目が1つもなくても追加できる():
    conn = connect(":memory:")
    init_db(conn)
    assert [a for a in list_accounts(conn) if a.category == "liability"] == []
    assert [add_account(conn, name, "liability") for name in ("カードX", "カードY")] == [401, 402]
    added = [(a.name, a.sort_order) for a in list_accounts(conn) if a.category == "liability"]
    assert added == [("カードX", 410), ("カードY", 411)]
    conn.close()


def test_番号がほかの区分とぶつかるときは全体の最後にする(conn):
    conn.execute("UPDATE account SET code = 400 WHERE code = 317")
    assert add_account(conn, "銀行X", "asset") == 502


@pytest.mark.parametrize(
    ("name", "key", "message"),
    [
        ("銀行X", "b", "「銀行甲」で使っています"),
        ("銀行X", "Ｂ", "「銀行甲」で使っています"),  # 全角や大文字も同じキーとみなす
        ("銀行X", "あ", "英数字"),
        ("銀行甲", "x", "すでにあります"),
        (" ", "x", "科目名"),
    ],
)
def test_使えない名称や入力キーは理由を示す(conn, name, key, message):
    with pytest.raises(ValueError, match=message):
        add_account(conn, name, "asset", key)


def test_名称と入力キーを変えても仕訳と集計は変わらない(conn, slip_ids):
    before = summarize_month(conn, "2604")
    update_account(conn, C["b"], "メイン銀行", "x", 1, True)
    after = summarize_month(conn, "2604")
    assert after.row(C["b"]).name == "メイン銀行"
    assert after.total_assets == before.total_assets
    # 空いたキーは、ほかの科目に使える
    update_account(conn, C["t"], "銀行丙", "b", 210, True)


def test_定型仕訳で使っている科目は停止できない(conn):
    save_recurring(conn, RecurringEntry(C["1"], C["b"], 100))
    with pytest.raises(ValueError, match="定型仕訳で使っています"):
        update_account(conn, C["b"], "銀行甲", "b", 220, False)


def test_入力キーはなくてもよい(conn):
    add_account(conn, "銀行X", "asset")
    add_account(conn, "銀行W", "asset")
