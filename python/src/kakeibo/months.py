"""月次と開始残高。"""

import sqlite3
from collections.abc import Mapping

from kakeibo.accounts import CARRYOVER
from kakeibo.db import transaction
from kakeibo.recurring import add_recurring_slips
from kakeibo.slips import Line, create_slip


def next_yymm(yymm: str) -> str:
    """翌月を返す。2612 の次は 2701。"""
    year, month = int(yymm[:2]), int(yymm[2:])
    if month == 12:
        return f"{year + 1:02d}01"
    return f"{year:02d}{month + 1:02d}"


def list_months(conn: sqlite3.Connection) -> list[str]:
    return [r["yymm"] for r in conn.execute("SELECT yymm FROM month ORDER BY yymm")]


def create_first_month(
    conn: sqlite3.Connection, yymm: str, opening: Mapping[int, int]
) -> None:
    """最初の月を作り、開始残高を入れる。

    opening は {科目の番号: 残高}。負債の残高もプラスで渡す。
    """
    with transaction(conn):
        if list_months(conn):
            raise ValueError("最初の月はすでに作られています")
        conn.execute("INSERT INTO month (yymm) VALUES (?)", (yymm,))
        set_opening(conn, opening)


def set_opening(conn: sqlite3.Connection, opening: Mapping[int, int]) -> None:
    """最初の月の開始残高を、渡された内容で置き換える。"""
    with transaction(conn):
        months = list_months(conn)
        if not months:
            raise ValueError("最初の月がまだありません")
        first = months[0]
        lines = _opening_lines(conn, opening)
        conn.execute("DELETE FROM slip WHERE kind = 'opening'")
        if lines:
            create_slip(conn, first, f"20{first[:2]}-{first[2:]}-01", lines, kind="opening")


def get_opening(conn: sqlite3.Connection) -> dict[int, int]:
    """開始残高を {科目の番号: 残高} で返す。負債の残高もプラスで返す。"""
    return {
        r["code"]: r["amount"]
        for r in conn.execute(
            """
            SELECT p.code,
                   sum(p.debit - p.credit) * iif(a.category = 'asset', 1, -1) AS amount
            FROM v_posting p JOIN account a ON a.code = p.code
            WHERE p.kind = 'opening' AND a.category IN ('asset', 'liability')
            GROUP BY p.code
            """
        )
    }


def create_next_month(conn: sqlite3.Connection) -> str:
    """最新月の翌月を作って定型仕訳を入れ、その YYMM を返す。

    繰越は前月までの仕訳の合計なので、書き込むものはない。
    月と定型仕訳を 1 つのトランザクションで作るので、月だけできて定型仕訳が
    漏れることも、やり直して二重に入ることもない。
    """
    with transaction(conn):
        months = list_months(conn)
        if not months:
            raise ValueError("最初の月がまだありません")
        yymm = next_yymm(months[-1])
        conn.execute("INSERT INTO month (yymm) VALUES (?)", (yymm,))
        add_recurring_slips(conn, yymm)
    return yymm


def delete_last_month(conn: sqlite3.Connection, yymm: str) -> None:
    """間違えて作った最新月を消す。中身のある月と、最初の月は消せない。"""
    with transaction(conn):
        months = list_months(conn)
        if len(months) < 2 or yymm != months[-1]:
            raise ValueError("削除できるのは最新の月だけです。最初の月は削除できません")
        for table in ("slip", "payslip"):
            if conn.execute(f"SELECT 1 FROM {table} WHERE yymm = ?", (yymm,)).fetchone():
                raise ValueError("仕訳か給与明細が残っている月は削除できません")
        conn.execute("DELETE FROM month WHERE yymm = ?", (yymm,))


def _opening_lines(conn: sqlite3.Connection, opening: Mapping[int, int]) -> list[Line]:
    """開始残高を、相手科目を繰越とする明細に直す。"""
    categories = {
        r["code"]: r["category"] for r in conn.execute("SELECT code, category FROM account")
    }
    lines: list[Line] = []
    net_assets = 0  # 資産 − 負債
    for code, amount in opening.items():
        category = categories.get(code)
        if category not in ("asset", "liability"):
            raise ValueError(f"開始残高を入れられるのは資産と負債だけです: {code}")
        # 借方をプラスとした金額。負債は貸方に立つのでマイナスになる
        signed = amount if category == "asset" else -amount
        net_assets += signed
        if signed:
            lines.append(_one_side(code, signed))
    if net_assets:
        lines.append(_one_side(CARRYOVER, -net_assets))
    return lines


def _one_side(code: int, signed: int) -> Line:
    """プラスなら借方、マイナスなら貸方の明細にする。"""
    if signed > 0:
        return Line(debit_code=code, debit_note="開始残高", debit_amount=signed)
    return Line(credit_code=code, credit_note="開始残高", credit_amount=-signed)
