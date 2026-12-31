"""サブスクの計算。"""

from dataclasses import replace
from datetime import date

import pytest
from conftest import C

from kakeibo.accounts import update_account
from kakeibo.subscriptions import (
    Subscription,
    active_totals,
    delete_subscription,
    list_subscriptions,
    mark_paid,
    save_subscription,
)

MUSIC = Subscription("音楽", 1, 1_000, last_paid_on=date(2026, 1, 31), card_code=C["f"])


def only(conn):
    (s,) = list_subscriptions(conn)
    return s


def test_換算は契約中だけを丸めずに合計する(conn):
    for s in (
        replace(MUSIC, amount=100, cycle_months=3), replace(MUSIC, amount=100, cycle_months=3),
        replace(MUSIC, amount=100, cycle_months=3), replace(MUSIC, status="cancelling"),
        replace(MUSIC, status="ended"),
    ):
        save_subscription(conn, s)
    # 33.33… 円を 3 件。先に丸めると 99 円になってしまう
    assert active_totals(list_subscriptions(conn)) == (100, 1_200)


@pytest.mark.parametrize(
    ("paid", "cycle", "expected"),
    [
        (date(2026, 1, 15), 1, date(2026, 2, 15)),
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2028, 1, 31), 1, date(2028, 2, 29)),
        (date(2026, 12, 5), 1, date(2027, 1, 5)),
        (date(2026, 11, 30), 12, date(2027, 11, 30)),
        (date(2024, 2, 29), 12, date(2025, 2, 28)),
    ],
)
def test_次回更新日(paid, cycle, expected):
    assert replace(MUSIC, last_paid_on=paid, cycle_months=cycle).next_date == expected


def test_月末払いは支払いを進めても月末に戻る(conn):
    subscription_id = save_subscription(conn, MUSIC)
    assert [mark_paid(conn, subscription_id) for _ in range(3)] == [
        date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30),
    ]
    # ほかの項目を直しても、31 日払いであることは忘れない
    save_subscription(conn, replace(only(conn), amount=1_200, billing_day=None))
    assert only(conn).next_date == date(2026, 5, 31)
    # 支払日を別の日に直したら、その日が新しい支払日になる
    save_subscription(conn, replace(only(conn), last_paid_on=date(2026, 5, 10)))
    assert only(conn).next_date == date(2026, 6, 10)


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 1, 28), ""),  # あと 31 日
        (date(2026, 1, 29), "soon"),  # あと 30 日
        (date(2026, 2, 28), "soon"),  # 当日
        (date(2026, 3, 1), "overdue"),
    ],
)
def test_30日以内と期限切れを見分ける(today, expected):
    assert MUSIC.alert(today) == expected


def test_終了した契約と支払日のない契約には次回がない(conn):
    for s in (replace(MUSIC, status="ended"), replace(MUSIC, last_paid_on=None)):
        assert s.next_date is None and s.alert(date(2030, 1, 1)) == ""
        with pytest.raises(ValueError, match="支払日"):
            mark_paid(conn, save_subscription(conn, s))


def test_使用中のカードは停止できず終了すれば停止できる(conn):
    subscription_id = save_subscription(conn, MUSIC)
    with pytest.raises(ValueError, match="サブスクで使っています"):
        update_account(conn, C["f"], "カード甲", "f", 410, False)
    save_subscription(conn, replace(MUSIC, id=subscription_id, status="ended"))
    update_account(conn, C["f"], "カード甲", "f", 410, False)


def test_削除した契約は直せない(conn):
    subscription_id = save_subscription(conn, MUSIC)
    delete_subscription(conn, subscription_id)
    with pytest.raises(ValueError, match="削除されています"):
        save_subscription(conn, replace(MUSIC, id=subscription_id))


def test_要確認の契約は次回も警告も出さず印を外すと戻る(conn):
    subscription_id = save_subscription(conn, replace(MUSIC, renewal_unknown=True))
    s = only(conn)
    assert s.renewal_unknown and s.next_date is None
    assert s.days_left(date(2030, 1, 1)) is None and s.alert(date(2030, 1, 1)) == ""
    with pytest.raises(ValueError, match="要確認"):
        mark_paid(conn, subscription_id)
    save_subscription(conn, replace(s, renewal_unknown=False))
    assert only(conn).next_date == date(2026, 2, 28)
