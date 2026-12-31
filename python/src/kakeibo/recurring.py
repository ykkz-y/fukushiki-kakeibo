"""定型仕訳。毎月同じ仕訳のひな形。"""

import sqlite3
from dataclasses import dataclass

from kakeibo.dates import previous_month_end
from kakeibo.db import transaction
from kakeibo.slips import Line, create_slip


@dataclass(frozen=True)
class RecurringEntry:
    debit_code: int
    credit_code: int
    amount: int | None  # None なら、月ごとに金額を入れる仮の伝票になる
    debit_note: str = ""
    credit_note: str = ""
    is_active: bool = True
    id: int | None = None  # 未登録なら None


def list_recurring(conn: sqlite3.Connection) -> list[RecurringEntry]:
    rows = conn.execute(
        """
        SELECT id, debit_code, credit_code, amount, debit_note, credit_note, is_active
        FROM recurring_entry ORDER BY sort_order, id
        """
    )
    return [RecurringEntry(**{**dict(r), "is_active": bool(r["is_active"])}) for r in rows]


def save_recurring(conn: sqlite3.Connection, entry: RecurringEntry) -> int:
    """登録か更新をして id を返す。すでに作られた伝票には影響しない。"""
    usable = {
        r["code"]
        for r in conn.execute(
            "SELECT code FROM account WHERE is_active = 1 AND category <> 'carryover'"
        )
    }
    if entry.is_active and not {entry.debit_code, entry.credit_code} <= usable:
        raise ValueError("借方と貸方に、使用中の科目を選んでください")
    values = (
        entry.debit_code, entry.debit_note.strip(), entry.amount,
        entry.credit_note.strip(), entry.credit_code, int(entry.is_active),
    )
    if entry.id is None:
        cur = conn.execute(
            """
            INSERT INTO recurring_entry
                (debit_code, debit_note, amount, credit_note, credit_code, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        assert cur.lastrowid is not None
        return cur.lastrowid
    cur = conn.execute(
        """
        UPDATE recurring_entry
        SET debit_code = ?, debit_note = ?, amount = ?, credit_note = ?, credit_code = ?,
            is_active = ?
        WHERE id = ?
        """,
        (*values, entry.id),
    )
    if cur.rowcount == 0:
        raise ValueError("この定型仕訳はすでに削除されています")
    return entry.id


def delete_recurring(conn: sqlite3.Connection, entry_id: int) -> None:
    conn.execute("DELETE FROM recurring_entry WHERE id = ?", (entry_id,))


def add_recurring_slips(conn: sqlite3.Connection, yymm: str) -> None:
    """使用中のひな形から、前月末の日付で yymm に属する伝票を作る。"""
    with transaction(conn):
        for e in list_recurring(conn):
            if not e.is_active:
                continue
            create_slip(
                conn, yymm, previous_month_end(yymm),
                [Line(e.debit_code, e.debit_note, e.amount, e.amount, e.credit_note, e.credit_code)],
                confirm=e.amount is not None,
            )
