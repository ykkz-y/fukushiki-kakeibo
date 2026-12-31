"""サブスク契約の一覧。金額の換算と次回更新日は、保存せずに計算する。"""

import calendar
import sqlite3
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

STATUS_NAMES = {"active": "契約中", "cancelling": "解約予定", "ended": "終了"}
SOON_DAYS = 30  # 次回更新まで、この日数以内なら黄色で示す


@dataclass(frozen=True)
class Subscription:
    service: str
    cycle_months: int
    amount: int
    status: str = "active"
    genre: str = ""
    last_paid_on: date | None = None
    card_code: int | None = None
    note: str = ""
    billing_day: int | None = None  # 本来の支払日。last_paid_on の日と違うときだけ持つ
    renewal_unknown: bool = False  # 次回更新日は要確認。支払日から計算した日を信用しない
    id: int | None = None

    @property
    def monthly(self) -> Fraction:
        # 分数のまま持つ。1 件ずつ丸めてから足すと、合計がずれるため
        return Fraction(self.amount, self.cycle_months)

    @property
    def yearly(self) -> Fraction:
        return self.monthly * 12

    @property
    def next_date(self) -> date | None:
        """次回更新日。終了した契約、要確認の契約、支払日が未入力の契約にはない。"""
        if self.status == "ended" or self.renewal_unknown or self.last_paid_on is None:
            return None
        return add_months(
            self.last_paid_on, self.cycle_months, self.billing_day or self.last_paid_on.day
        )

    def days_left(self, today: date) -> int | None:
        return None if self.next_date is None else (self.next_date - today).days

    def alert(self, today: date) -> str:
        """過ぎていれば overdue、30 日以内なら soon、どちらでもなければ空。"""
        days = self.days_left(today)
        if days is None or days > SOON_DAYS:
            return ""
        return "overdue" if days < 0 else "soon"


def add_months(start: date, months: int, day: int) -> date:
    """months か月後の day 日。その日がない月は月末にする。"""
    index = start.year * 12 + start.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def list_subscriptions(conn: sqlite3.Connection) -> list[Subscription]:
    """契約中、解約予定、終了の順。その中は次回更新日の近い順に返す。"""
    found = [
        Subscription(
            **{
                **dict(r),
                "last_paid_on": date.fromisoformat(r["last_paid_on"]) if r["last_paid_on"] else None,
                "renewal_unknown": bool(r["renewal_unknown"]),
            }
        )
        for r in conn.execute("SELECT * FROM subscription")
    ]
    order = list(STATUS_NAMES)
    return sorted(
        found, key=lambda s: (order.index(s.status), s.next_date or date.max, s.service)
    )


def active_totals(subscriptions: list[Subscription]) -> tuple[Fraction, Fraction]:
    """契約中だけの (月換算の合計, 年換算の合計)。"""
    monthly = sum((s.monthly for s in subscriptions if s.status == "active"), Fraction(0))
    return monthly, monthly * 12


def save_subscription(conn: sqlite3.Connection, s: Subscription) -> int:
    """登録か更新をして id を返す。billing_day は、保存済みの値から引き継ぐ。"""
    if not s.service.strip():
        raise ValueError("サービス名を入力してください")
    if s.id is not None:
        saved = _get(conn, s.id)
        s = replace(s, billing_day=_keep_billing_day(saved.billing_day, s.last_paid_on))
    values = (
        s.service.strip(), s.status, s.genre.strip(), s.cycle_months, s.amount,
        s.last_paid_on.isoformat() if s.last_paid_on else None,
        s.billing_day, s.card_code, s.note.strip(), int(s.renewal_unknown),
    )
    if s.id is None:
        cur = conn.execute(
            """
            INSERT INTO subscription (service, status, genre, cycle_months, amount,
                                      last_paid_on, billing_day, card_code, note,
                                      renewal_unknown)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        assert cur.lastrowid is not None
        return cur.lastrowid
    conn.execute(
        """
        UPDATE subscription
        SET service = ?, status = ?, genre = ?, cycle_months = ?, amount = ?,
            last_paid_on = ?, billing_day = ?, card_code = ?, note = ?, renewal_unknown = ?
        WHERE id = ?
        """,
        (*values, s.id),
    )
    return s.id


def mark_paid(conn: sqlite3.Connection, subscription_id: int) -> date:
    """次回更新日に支払ったことにして、直近の支払日を進める。"""
    s = _get(conn, subscription_id)
    if s.renewal_unknown:
        raise ValueError("次回更新日が要確認です。確認できたら、編集欄で印を外してください")
    if s.next_date is None or s.last_paid_on is None:
        raise ValueError("直近の支払日を入力してください")
    # 1/31 払いを 2/28 に進めても、その次を 3/31 にできるように本来の日を残す
    conn.execute(
        "UPDATE subscription SET last_paid_on = ?, billing_day = ? WHERE id = ?",
        (s.next_date.isoformat(), s.billing_day or s.last_paid_on.day, subscription_id),
    )
    return s.next_date


def delete_subscription(conn: sqlite3.Connection, subscription_id: int) -> None:
    conn.execute("DELETE FROM subscription WHERE id = ?", (subscription_id,))


def _get(conn: sqlite3.Connection, subscription_id: int) -> Subscription:
    for s in list_subscriptions(conn):
        if s.id == subscription_id:
            return s
    raise ValueError("このサブスクはすでに削除されています")


def _keep_billing_day(billing_day: int | None, last_paid_on: date | None) -> int | None:
    """支払日を手で直したとき、本来の支払日がまだ合っていれば残し、合わなければ捨てる。"""
    if billing_day is None or last_paid_on is None:
        return None
    return billing_day if add_months(last_paid_on, 0, billing_day) == last_paid_on else None
