"""伝票（仕訳の組）と明細。"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from kakeibo.db import transaction


class SlipError(Exception):
    """伝票の決まりに反する操作。メッセージは画面にそのまま出せる。"""


@dataclass(frozen=True)
class Line:
    """明細 1 行。左から借方の科目・摘要・金額、貸方の金額・摘要・科目の順。

    code は科目の番号。金額の None は未入力。
    """

    debit_code: int | None = None
    debit_note: str = ""
    debit_amount: int | None = None
    credit_amount: int | None = None
    credit_note: str = ""
    credit_code: int | None = None


@dataclass(frozen=True)
class Slip:
    id: int
    yymm: str
    slip_date: str
    status: str
    kind: str
    lines: tuple[Line, ...]
    payslip_id: int | None = None  # 給与明細から作った伝票だけが持つ


def create_slip(
    conn: sqlite3.Connection,
    yymm: str,
    slip_date: str,
    lines: Sequence[Line],
    *,
    confirm: bool = True,
    kind: str = "normal",
    payslip_id: int | None = None,
) -> int:
    """伝票を作り、id を返す。confirm=False なら仮のまま保存する。"""
    with transaction(conn):
        slip_id = conn.execute(
            "INSERT INTO slip (yymm, slip_date, kind, payslip_id) VALUES (?, ?, ?, ?)",
            (yymm, slip_date, kind, payslip_id),
        ).lastrowid
        assert slip_id is not None
        _write_lines(conn, slip_id, lines)
        if confirm:
            _confirm(conn, slip_id)
    return slip_id


def update_slip(
    conn: sqlite3.Connection,
    slip_id: int,
    slip_date: str,
    lines: Sequence[Line],
    *,
    confirm: bool = True,
) -> None:
    """日付と明細を置き換える。失敗したら元の伝票がそのまま残る。"""
    with transaction(conn):
        _reject_managed(conn, slip_id)
        rewrite_slip(conn, slip_id, slip_date, lines, confirm=confirm)


def rewrite_slip(
    conn: sqlite3.Connection,
    slip_id: int,
    slip_date: str,
    lines: Sequence[Line],
    *,
    confirm: bool = True,
) -> None:
    """update_slip の本体。給与明細のように、伝票を管理する側から直接使う。"""
    with transaction(conn):
        # 確定済みの明細は変更できないので、いったん仮に戻す
        cur = conn.execute(
            "UPDATE slip SET status = 'draft', slip_date = ? WHERE id = ?",
            (slip_date, slip_id),
        )
        if cur.rowcount == 0:
            raise SlipError(f"伝票 {slip_id} がありません")
        conn.execute("DELETE FROM slip_line WHERE slip_id = ?", (slip_id,))
        _write_lines(conn, slip_id, lines)
        if confirm:
            _confirm(conn, slip_id)


def delete_slip(conn: sqlite3.Connection, slip_id: int) -> None:
    """伝票を消す。明細は外部キーの ON DELETE CASCADE で一緒に消える。"""
    with transaction(conn):
        _reject_managed(conn, slip_id)
        cur = conn.execute("DELETE FROM slip WHERE id = ?", (slip_id,))
        if cur.rowcount == 0:
            raise SlipError(f"伝票 {slip_id} がありません")


def list_slips(conn: sqlite3.Connection, yymm: str) -> list[Slip]:
    """その月に属する伝票を、開始残高、日付、登録の順に返す。仮の伝票も含む。"""
    lines: dict[int, list[Line]] = {}
    for r in conn.execute(
        """
        SELECT l.* FROM slip_line l JOIN slip s ON s.id = l.slip_id
        WHERE s.yymm = ? ORDER BY l.slip_id, l.line_no
        """,
        (yymm,),
    ):
        lines.setdefault(r["slip_id"], []).append(
            Line(
                r["debit_code"], r["debit_note"], r["debit_amount"],
                r["credit_amount"], r["credit_note"], r["credit_code"],
            )
        )
    return [
        Slip(
            r["id"], r["yymm"], r["slip_date"], r["status"], r["kind"],
            tuple(lines.get(r["id"], [])), r["payslip_id"],
        )
        for r in conn.execute(
            "SELECT * FROM slip WHERE yymm = ? ORDER BY kind = 'opening' DESC, slip_date, id",
            (yymm,),
        )
    ]


def _reject_managed(conn: sqlite3.Connection, slip_id: int) -> None:
    """ほかの画面の入力から作られる伝票は、元の画面だけで直す。"""
    row = conn.execute("SELECT kind, payslip_id FROM slip WHERE id = ?", (slip_id,)).fetchone()
    if row is not None and row["kind"] == "opening":
        raise SlipError("開始残高は「開始残高」の画面で直してください")
    if row is not None and row["payslip_id"] is not None:
        raise SlipError("給与の伝票は「給与明細」の画面で直してください")


def _write_lines(conn: sqlite3.Connection, slip_id: int, lines: Sequence[Line]) -> None:
    conn.executemany(
        """
        INSERT INTO slip_line (slip_id, line_no, debit_code, debit_note, debit_amount,
                               credit_amount, credit_note, credit_code)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                slip_id, no, line.debit_code, line.debit_note, line.debit_amount,
                line.credit_amount, line.credit_note, line.credit_code,
            )
            for no, line in enumerate(lines, start=1)
        ],
    )


def _confirm(conn: sqlite3.Connection, slip_id: int) -> None:
    """確定する。検査は DB のトリガーが行い、そのメッセージを SlipError にする。"""
    try:
        conn.execute("UPDATE slip SET status = 'confirmed' WHERE id = ?", (slip_id,))
    except sqlite3.IntegrityError as e:
        if e.sqlite_errorname == "SQLITE_CONSTRAINT_TRIGGER":
            raise SlipError(str(e)) from e
        raise
