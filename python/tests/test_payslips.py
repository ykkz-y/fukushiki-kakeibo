"""給与明細と、そこから作る伝票。"""

import sqlite3

import pytest
from conftest import C, I, simple

from kakeibo.months import create_first_month
from kakeibo.payslips import (
    BASE_PAY,
    add_item,
    delete_item,
    delete_payslip,
    has_duplicate_slip,
    list_items,
    list_payslips,
    update_item,
)
from kakeibo.payslips import save_payslip as save_with_deposit
from kakeibo.slips import SlipError, create_slip, delete_slip, list_slips, update_slip
from kakeibo.summary import summarize_month


@pytest.fixture(autouse=True)
def first_month(conn):
    create_first_month(conn, "2604", {C["u"]: 1_000})


def save_payslip(conn, yymm, kind, pay_date, items, deposit_code=C["u"]):
    """入金先が関係しないテストで、指定を省けるようにする。"""
    return save_with_deposit(conn, yymm, kind, pay_date, items, deposit_code)


def slip(conn):
    (found,) = [s for s in list_slips(conn, "2604") if s.payslip_id is not None]
    return found


def test_項目を追加して合計と手取りに入れる(conn):
    plus = add_item(conn, "taxable", " 在宅手当 ")
    minus = add_item(conn, "tax", "還付", -1)
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 1_000, plus: 200, minus: 30})
    (p,) = list_payslips(conn)
    assert p.items == {I["給料"]: 1_000, plus: 200, minus: 30}
    assert (p.totals["taxable_total"], p.totals["net_pay"]) == (1_200, 1_230)
    assert slip(conn).lines[0].debit_amount == 1_230
    taxable = [i.name for i in list_items(conn) if i.section == "taxable"]
    assert taxable[-1] == "在宅手当"  # 区分の最後に入る


def test_使った項目は消せず名前の変更と使用停止はできる(conn):
    used, unused = add_item(conn, "deduction", "組合費"), add_item(conn, "deduction", "間違い")
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 1_000, used: 100})
    with pytest.raises(ValueError, match="使用中"):
        delete_item(conn, used)
    delete_item(conn, unused)
    update_item(conn, used, "会費", 5, False)
    (item,) = [i for i in list_items(conn) if i.id == used]
    assert (item.name, item.is_active) == ("会費", False)
    assert list_payslips(conn)[0].totals["net_pay"] == 900
    # 区分や足し引きを変えると、過去の手取りが伝票と食い違うので DB が止める
    with pytest.raises(sqlite3.IntegrityError, match="変更できません"):
        conn.execute("UPDATE payslip_item SET sign = -1 WHERE id = ?", (used,))


def test_同じ区分に同じ名前の項目は作れない(conn):
    with pytest.raises(ValueError, match="すでに"):
        add_item(conn, "taxable", "給料")
    add_item(conn, "deduction", "給料")  # 区分が違えば別の項目
    with pytest.raises(ValueError, match="項目名"):
        add_item(conn, "taxable", " ")
    with pytest.raises(ValueError, match="賞与"):
        delete_item(conn, BASE_PAY)


def test_明細を直すと消した項目の金額も消える(conn):
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 1_000, I["休日"]: 100})
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 1_000, I["休日"]: 0})
    assert list_payslips(conn)[0].items == {I["給料"]: 1_000}


def test_合計と手取りを計算し手取りで伝票を作る(conn):
    save_payslip(conn, "2604", "salary", "2026-04-20", {
        I["給料"]: 300_000, I["時間外"]: 20_000, I["給与控除"]: 5_000,
        I["通勤手当"]: 10_000, I["通勤手当戻入"]: 2_000,
        I["寄付金等"]: 1_000, I["健康保険"]: 15_000, I["所得税"]: -3_000,  # 還付
        I["企業型DC"]: 9_999,
    })
    (p,) = list_payslips(conn, "2604")
    assert p.totals == {
        "taxable_total": 315_000, "nontaxable_total": 8_000, "gross_total": 323_000,
        "deduction_total": 1_000, "tax_total": 12_000, "net_pay": 310_000,
    }
    s = slip(conn)
    assert (s.slip_date, s.status) == ("2026-04-20", "confirmed")
    line = s.lines[0]
    assert (line.debit_code, line.debit_amount, line.credit_code) == (C["u"], 310_000, C["23"])
    summary = summarize_month(conn, "2604")
    assert summary.net_profit == summary.take_home == 310_000
    assert summary.savings_rate == 1


def test_明細を直すと同じ伝票の金額と日付と入金先も変わる(conn):
    first = save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 100})
    before = slip(conn)
    second = save_payslip(conn, "2604", "salary", "2026-04-21", {I["給料"]: 200}, C["b"])
    after = slip(conn)
    assert first == second and before.id == after.id
    assert after.slip_date == "2026-04-21"
    assert (after.lines[0].debit_code, after.lines[0].credit_amount) == (C["b"], 200)
    assert list_payslips(conn)[0].deposit_code == C["b"]


def test_給与と賞与は同じ月に両方持てる(conn):
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 100})
    save_payslip(conn, "2604", "bonus", "2026-04-25", {I["給料"]: 1_000})
    assert summarize_month(conn, "2604").take_home == 1_100
    assert summarize_month(conn, "2604").row(C["u"]).closing == 2_100


def test_手取りがマイナスなら逆仕訳にする(conn):
    save_payslip(conn, "2604", "salary", "2026-04-20", {I["通勤手当戻入"]: 500}, C["b"])
    line = slip(conn).lines[0]
    assert (line.debit_code, line.debit_amount, line.credit_code) == (C["23"], 500, C["b"])
    assert list_payslips(conn)[0].deposit_code == C["b"]
    assert summarize_month(conn, "2604").net_profit == -500


def test_給与の伝票は記帳から直せず明細を消すと一緒に消える(conn):
    payslip_id = save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 100})
    slip_id = slip(conn).id
    with pytest.raises(SlipError, match="給与明細"):
        update_slip(conn, slip_id, "2026-04-20", simple("u", 999, "23"))
    with pytest.raises(SlipError, match="給与明細"):
        delete_slip(conn, slip_id)
    delete_payslip(conn, payslip_id)
    assert list_payslips(conn) == []
    assert [s.kind for s in list_slips(conn, "2604")] == ["opening"]


def test_手入力の給与との二重を見つける(conn):
    payslip_id = save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 100})
    assert not has_duplicate_slip(conn, payslip_id)
    create_slip(conn, "2604", "2026-04-20", simple("u", 100, "23"))
    assert has_duplicate_slip(conn, payslip_id)


def test_決まった項目と資産の口座だけを受け付ける(conn):
    with pytest.raises(ValueError, match="知らない項目"):
        save_payslip(conn, "2604", "salary", "2026-04-20", {999: 1})
    with pytest.raises(ValueError, match="入金先"):
        save_payslip(conn, "2604", "salary", "2026-04-20", {I["給料"]: 1}, C["f"])
    assert list_payslips(conn) == []
