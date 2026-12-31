"""伝票の決まり。どの理由で拒否されたかまで確かめる。"""

import sqlite3

import pytest
from conftest import C, L, simple

from kakeibo.accounts import list_accounts, update_account
from kakeibo.months import create_first_month
from kakeibo.slips import SlipError, create_slip, list_slips, update_slip


@pytest.fixture(autouse=True)
def first_month(conn):
    create_first_month(conn, "2604", {})


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([L("4", "", 100, 90, "", "f")], "借方合計と貸方合計が一致しません"),
        ([L("4", "", None, None, "", "f")], "片方だけ"),
        ([L("4", "", 100, 100, "", None)], "片方だけ"),
        ([L(None, "店名だけ")], "コードも金額もない"),
        ([*simple("4", 100, "f"), L()], "コードも金額もない"),
        ([], "明細がない"),
        (simple("b", 100, "21"), "繰越の科目"),
    ],
)
def test_確定できない伝票は何も残さない(conn, lines, message):
    with pytest.raises(SlipError, match=message):
        create_slip(conn, "2604", "2026-04-01", lines)
    assert list_slips(conn, "2604") == []


def test_金額が未入力でも仮なら保存でき後で確定できる(conn):
    slip_id = create_slip(
        conn, "2604", "2026-04-01", [L("4", "店", None, None, "", "f")], confirm=False
    )
    assert list_slips(conn, "2604")[0].status == "draft"
    update_slip(conn, slip_id, "2026-04-02", simple("4", 100, "f"))
    (slip,) = list_slips(conn, "2604")
    assert (slip.status, slip.slip_date) == ("confirmed", "2026-04-02")


def test_修正に失敗すると元の伝票が残る(conn):
    slip_id = create_slip(conn, "2604", "2026-04-01", simple("4", 100, "f"))
    before = list_slips(conn, "2604")
    with pytest.raises(SlipError, match="一致しません"):
        update_slip(conn, slip_id, "2026-04-02", [L("4", "", 200, 100, "", "f")])
    assert list_slips(conn, "2604") == before
    assert not conn.in_transaction


def test_費用と収益はどちらの側にも置ける(conn):
    create_slip(conn, "2604", "2026-04-01", simple("2", 900, "3"))
    create_slip(conn, "2604", "2026-04-01", simple("23", 15, "b"))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE slip_line SET debit_amount = 1 WHERE slip_id = 1",
        "DELETE FROM slip_line WHERE slip_id = 1",
        "INSERT INTO slip_line (slip_id, line_no) VALUES (1, 2)",
        "UPDATE slip_line SET slip_id = 1, line_no = 2 WHERE slip_id = 2",
        "UPDATE slip_line SET slip_id = 2, line_no = 2 WHERE slip_id = 1",
    ],
)
def test_確定済みの明細はSQLでも直接変えられない(conn, sql):
    assert create_slip(conn, "2604", "2026-04-01", simple("4", 100, "f")) == 1
    assert create_slip(conn, "2604", "2026-04-01", simple("4", 100, "f"), confirm=False) == 2
    with pytest.raises(sqlite3.IntegrityError, match="確定済み"):
        conn.execute(sql)


def test_確定状態では作れない(conn):
    with pytest.raises(sqlite3.IntegrityError, match="仮で作成"):
        conn.execute(
            "INSERT INTO slip (yymm, slip_date, status) VALUES ('2604', '2026-04-01', 'confirmed')"
        )


@pytest.mark.parametrize(
    ("yymm", "day", "lines", "message"),
    [
        ("2604", "2026-02-30", simple("4", 1, "f"), "slip_date"),
        ("2604", "2026-04-01", simple("4", -1, "f"), "debit_amount"),
        ("2604", "2026-04-01", simple("zz", 1, "f"), "FOREIGN KEY"),
        ("2605", "2026-04-01", simple("4", 1, "f"), "FOREIGN KEY"),
    ],
)
def test_不正な値は保存できない(conn, yymm, day, lines, message):
    with pytest.raises(sqlite3.IntegrityError, match=message):
        create_slip(conn, yymm, day, lines)
    assert list_slips(conn, "2604") == []


def test_使用停止の科目は候補から外れるが仕訳は残る(conn):
    create_slip(conn, "2604", "2026-04-01", simple("4", 100, "w"))
    update_account(conn, C["w"], "カード丙", "w", 412, False)
    assert C["w"] not in [a.code for a in list_accounts(conn, active_only=True)]
    assert C["w"] in [a.code for a in list_accounts(conn)]
    assert list_slips(conn, "2604")[0].lines[0].credit_code == C["w"]
