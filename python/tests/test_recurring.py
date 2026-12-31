"""定型仕訳と翌月の作成。"""

from dataclasses import replace

import pytest
from conftest import C, simple

from kakeibo.months import create_next_month, delete_last_month, list_months
from kakeibo.recurring import RecurringEntry, delete_recurring, list_recurring, save_recurring
from kakeibo.slips import SlipError, create_slip, delete_slip, list_slips
from kakeibo.summary import summarize_month

LIVING = RecurringEntry(C["1"], C["b"], 30_000, "生活費")


def test_翌月に前月末の日付で入り翌月分として集計する(conn, slip_ids):
    save_recurring(conn, RecurringEntry(C["b"], C["u"], 100_000, "振替"))
    save_recurring(conn, LIVING)
    assert create_next_month(conn) == "2605"
    slips = list_slips(conn, "2605")
    assert [(s.slip_date, s.status, s.lines[0].debit_note) for s in slips] == [
        ("2026-04-30", "confirmed", "振替"), ("2026-04-30", "confirmed", "生活費"),
    ]
    april, may = summarize_month(conn, "2604"), summarize_month(conn, "2605")
    assert april.total_assets == 994_580  # 前の月は変わらない
    assert may.expense_total == 30_000
    assert may.row(C["b"]).opening == april.row(C["b"]).closing
    assert may.row(C["b"]).closing == 530_080 + 100_000 - 30_000
    assert may.check_difference == 0


def test_金額のない定型仕訳は仮で入る(conn, slip_ids):
    save_recurring(conn, replace(LIVING, amount=None))
    create_next_month(conn)
    assert [s.status for s in list_slips(conn, "2605")] == ["draft"]
    assert summarize_month(conn, "2605").expense_total == 0


def test_使用をやめた定型仕訳は入らない(conn, slip_ids):
    save_recurring(conn, replace(LIVING, is_active=False))
    create_next_month(conn)
    assert list_slips(conn, "2605") == []


def test_ひな形を直しても作成済みの伝票は変わらない(conn, slip_ids):
    entry_id = save_recurring(conn, LIVING)
    create_next_month(conn)
    save_recurring(conn, replace(LIVING, id=entry_id, amount=40_000))
    create_next_month(conn)
    assert [summarize_month(conn, m).expense_total for m in ("2605", "2606")] == [30_000, 40_000]
    delete_recurring(conn, entry_id)
    assert list_recurring(conn) == []
    assert len(list_slips(conn, "2606")) == 1


def test_途中で失敗したら月も作られない(conn, slip_ids):
    save_recurring(conn, LIVING)
    # 画面からは登録できない「繰越」を直接入れて、2 件目で失敗させる
    conn.execute(
        "INSERT INTO recurring_entry (debit_code, amount, credit_code) VALUES (?, 1, ?)",
        (C["b"], C["21"]),
    )
    with pytest.raises(SlipError, match="繰越"):
        create_next_month(conn)
    assert list_months(conn) == ["2604"]


@pytest.mark.parametrize("code", [C["21"], 999])
def test_使えない科目では登録できない(conn, code):
    with pytest.raises(ValueError, match="使用中の科目"):
        save_recurring(conn, RecurringEntry(C["1"], code, 1))


def test_空の最新月だけを削除できる(conn, slip_ids):
    with pytest.raises(ValueError, match="最初の月"):
        delete_last_month(conn, "2604")
    create_next_month(conn)
    slip_id = create_slip(conn, "2605", "2026-05-01", simple("4", 1, "f"))
    with pytest.raises(ValueError, match="残っている"):
        delete_last_month(conn, "2605")
    delete_slip(conn, slip_id)
    delete_last_month(conn, "2605")
    assert list_months(conn) == ["2604"]
