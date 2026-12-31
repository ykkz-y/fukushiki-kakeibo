"""通勤経路と、通勤の伝票。"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from kakeibo.accounts import BUSINESS, TRANSPORT
from kakeibo.db import transaction
from kakeibo.slips import Line, create_slip


@dataclass(frozen=True)
class CommuteRoute:
    name: str  # 行き・帰りの駅の組
    ic_fare: int
    card_fare: int
    ic_code: int
    card_code: int
    is_active: bool = True
    id: int | None = None

    @property
    def total(self) -> int:
        return self.ic_fare + self.card_fare


def list_routes(conn: sqlite3.Connection) -> list[CommuteRoute]:
    rows = conn.execute(
        """
        SELECT id, name, ic_fare, card_fare, ic_code, card_code, is_active
        FROM commute_route ORDER BY sort_order, id
        """
    )
    return [CommuteRoute(**{**dict(r), "is_active": bool(r["is_active"])}) for r in rows]


def save_route(conn: sqlite3.Connection, route: CommuteRoute) -> int:
    """登録か更新をして id を返す。すでに作られた伝票には影響しない。"""
    name = route.name.strip()
    if not name:
        raise ValueError("経路名を入力してください")
    if route.total <= 0:
        raise ValueError("IC とカードの少なくとも一方に運賃を入力してください")
    if any(r.name == name and r.id != route.id for r in list_routes(conn)):
        raise ValueError(f"「{name}」という経路はすでにあります")
    payable = {
        r["code"]
        for r in conn.execute(
            "SELECT code FROM account WHERE is_active = 1 AND category IN ('asset', 'liability')"
        )
    }
    if route.is_active and not {route.ic_code, route.card_code} <= payable:
        raise ValueError("支払元に、使用中の口座かカードを選んでください")
    values = (
        name, route.ic_fare, route.card_fare, route.ic_code, route.card_code,
        int(route.is_active),
    )
    if route.id is None:
        cur = conn.execute(
            """
            INSERT INTO commute_route (name, ic_fare, card_fare, ic_code, card_code, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        assert cur.lastrowid is not None
        return cur.lastrowid
    cur = conn.execute(
        """
        UPDATE commute_route
        SET name = ?, ic_fare = ?, card_fare = ?, ic_code = ?, card_code = ?, is_active = ?
        WHERE id = ?
        """,
        (*values, route.id),
    )
    if cur.rowcount == 0:
        raise ValueError("この経路はすでに削除されています")
    return route.id


def delete_route(conn: sqlite3.Connection, route_id: int) -> None:
    conn.execute("DELETE FROM commute_route WHERE id = ?", (route_id,))


def create_commute_slips(
    conn: sqlite3.Connection, yymm: str, route_id: int, dates: Sequence[str]
) -> list[str]:
    """日付ごとに、通勤の伝票と、交通費から経費へ移す伝票を作る。

    戻り値は、通勤らしい伝票がすでにあった日付。二重の記帳に気づけるように返す。
    """
    route = next((r for r in list_routes(conn) if r.id == route_id and r.is_active), None)
    if route is None:
        raise ValueError("経路を選んでください")
    # 運賃が 0 円の支払元は行を作らない
    payments = [
        (fare, code)
        for fare, code in ((route.ic_fare, route.ic_code), (route.card_fare, route.card_code))
        if fare
    ]
    lines = [
        Line(credit_amount=fare, credit_code=code)
        if i else Line(TRANSPORT, "通勤", route.total, fare, "", code)
        for i, (fare, code) in enumerate(payments)
    ]
    existing = []
    with transaction(conn):
        for day in dates:
            if _has_commute(conn, yymm, day):
                existing.append(day)
            create_slip(conn, yymm, day, lines)
            create_slip(
                conn, yymm, day,
                [Line(BUSINESS, "", route.total, route.total, "", TRANSPORT)],
            )
    return existing


def _has_commute(conn: sqlite3.Connection, yymm: str, day: str) -> bool:
    """交通費を経費へ移した伝票が同じ日にあれば、通勤を記帳済みとみなす。"""
    return conn.execute(
        """
        SELECT 1 FROM slip s JOIN slip_line l ON l.slip_id = s.id
        WHERE s.yymm = ? AND s.slip_date = ? AND l.debit_code = ? AND l.credit_code = ?
        """,
        (yymm, day, BUSINESS, TRANSPORT),
    ).fetchone() is not None
