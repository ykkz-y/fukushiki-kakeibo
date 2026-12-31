import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kakeibo.accounts import add_account, list_accounts
from kakeibo.db import connect, init_db, prepare_database
from kakeibo.months import create_first_month
from kakeibo.payslips import BASE_PAY, list_items, write_payslip
from kakeibo.slips import Line, create_slip

TESTDATA = Path(__file__).resolve().parents[2] / "shared" / "testdata" / "2604.json"


# 検算データにはないが、テストで使う口座とカード
MORE_ACCOUNTS = [
    {"key": "t", "name": "銀行丙", "category": "asset"},
    {"key": "sa", "name": "貯蓄口座", "category": "asset"},
    {"key": "k", "name": "カード乙", "category": "liability"},
    {"key": "w", "name": "カード丙", "category": "liability"},
]


def add_test_accounts(conn: sqlite3.Connection) -> None:
    """架空の口座とカードを足す。利用者が画面で足すのと同じ処理を使う。"""
    shared = json.loads(TESTDATA.read_text(encoding="utf-8"))["accounts"]
    for a in [*shared, *MORE_ACCOUNTS]:
        add_account(conn, a["name"], a["category"], a["key"])


def prepare_test_database(path: Path) -> None:
    """架空の口座とカードが入った DB のファイルを作る。"""
    prepare_database(path)
    c = connect(path)
    add_test_accounts(c)
    c.close()


def _numbers() -> tuple[dict[str, int], dict[str, int]]:
    c = connect(":memory:")
    init_db(c)
    add_test_accounts(c)
    codes = {a.input_key: a.code for a in list_accounts(c) if a.input_key}
    items = {i.name: i.id for i in list_items(c)}
    c.close()
    return codes, items


# テストは、読みやすいように入力キーで書き、ここで科目の番号に直す。
# I は給与明細の項目。{項目名: id}
C, I = _numbers()
UNKNOWN = 999


def L(
    debit_key: str | None = None, debit_note: str = "", debit_amount: int | None = None,
    credit_amount: int | None = None, credit_note: str = "", credit_key: str | None = None,
) -> Line:
    """科目を入力キーで指定して明細を作る。知らないキーは、存在しない番号にする。"""
    return Line(
        C.get(debit_key, UNKNOWN) if debit_key else None, debit_note, debit_amount,
        credit_amount, credit_note, C.get(credit_key, UNKNOWN) if credit_key else None,
    )


@pytest.fixture
def raw_data() -> dict[str, Any]:
    """共通の検算データ。科目は入力キーのまま。"""
    return json.loads(TESTDATA.read_text(encoding="utf-8"))


@pytest.fixture
def data(raw_data: dict[str, Any]) -> dict[str, Any]:
    """共通の検算データ。科目は番号、明細は Line に直してある。"""
    expected = raw_data["expected"]
    return {
        **raw_data,
        "opening": {C[k]: v for k, v in raw_data["opening"].items()},
        "slips": [{**s, "lines": [L(*v) for v in s["lines"]]} for s in raw_data["slips"]],
        "expected": {**expected, "balances": {C[k]: v for k, v in expected["balances"].items()}},
    }


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """科目だけが入った空の DB。テストごとに作り直す。"""
    c = connect(":memory:")
    init_db(c)
    add_test_accounts(c)
    yield c
    c.close()


@pytest.fixture
def slip_ids(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[int, int]:
    """検算データを 2604 に入れ、{伝票番号: id} を返す。"""
    create_first_month(conn, data["yymm"], data["opening"])
    ids = {
        s["no"]: create_slip(
            conn, data["yymm"], s["date"],
            s["lines"],
        )
        for s in data["slips"]
    }
    write_payslip(conn, data["yymm"], "salary", "2026-04-20", {BASE_PAY: data["take_home"]})
    return ids


def simple(debit: str, amount: int, credit: str) -> list[Line]:
    """1 行で完結する仕訳。"""
    return [L(debit, "", amount, amount, "", credit)]
