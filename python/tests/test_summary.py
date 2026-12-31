"""集計の検算。"""

import pytest
from conftest import C, I, L, simple

from kakeibo.accounts import add_account
from kakeibo.months import create_first_month, create_next_month
from kakeibo.payslips import delete_item, write_payslip
from kakeibo.slips import Line, create_slip, delete_slip, update_slip
from kakeibo.summary import overview_footer, overview_rows, summarize_month, summarize_months


def test_検算データの期待値と一致する(conn, slip_ids, data):
    s = summarize_month(conn, "2604")
    expected = data["expected"]
    for code, amount in expected["balances"].items():
        assert s.row(code).closing == amount, code
    for item in (
        "expense_total", "net_profit", "asset_total", "liability_total", "total_assets",
        "investment", "cash_monthly", "cash_overview", "total_assets_ex_gain",
    ):
        assert getattr(s, item) == expected[item], item
    assert round(s.savings_rate * 100, 1) == expected["savings_rate_percent"]
    assert s.valuation_gain == 5_000
    assert s.expense_other == 2_600  # 食費 2,000 + 日用品費 600
    assert s.check_difference == 0


def test_開始残高は当月の動きではなく繰越になる(conn, slip_ids):
    s = summarize_month(conn, "2604")
    b = s.row(C["b"])
    assert (b.opening, b.debit, b.credit) == (500_000, 100_100, 70_020)
    assert s.row(C["f"]).opening == 40_000
    assert s.opening_net_assets == 773_000


def test_翌月の繰越は前月の残高と一致する(conn, slip_ids):
    assert create_next_month(conn) == "2605"
    april, may = summarize_month(conn, "2604"), summarize_month(conn, "2605")
    for before, after in zip(april.rows, may.rows, strict=True):
        if before.category in ("asset", "liability"):
            assert after.opening == before.closing, before.code
        elif before.category in ("expense", "income"):
            assert after.closing == 0, before.code
    assert may.opening_net_assets == april.total_assets


def test_過去の月を直すと翌月の繰越に反映される(conn, slip_ids):
    create_next_month(conn)
    update_slip(conn, slip_ids[3], "2026-04-03", [
        L("4", "スーパー", 2_100, 2_700, "", "f"),
        L("5", "スーパー", 600),
    ])
    assert summarize_month(conn, "2605").row(C["f"]).opening == 13_200


def test_2か月目は当月分だけを純利益にし評価益は累計で除く(conn, slip_ids):
    create_next_month(conn)
    create_slip(conn, "2605", "2026-05-01", simple("4", 1_000, "f"))
    create_slip(conn, "2605", "2026-05-20", simple("u", 3_000, "22"))
    create_slip(conn, "2605", "2026-05-31", simple("24", 2_000, "ni"))  # 評価減
    s = summarize_month(conn, "2605")
    assert s.net_profit == 2_000
    assert s.valuation_gain == -2_000
    assert s.total_assets == 994_580 + 2_000 - 2_000
    assert s.total_assets_ex_gain == s.total_assets - (5_000 - 2_000)
    assert s.check_difference == 0
    assert s.take_home is None and s.savings_rate is None
    # 後の月を足しても、前の月の集計は変わらない
    assert summarize_month(conn, "2604").total_assets == 994_580


def test_前月末の日付でも所属月に集計する(conn, slip_ids):
    create_next_month(conn)
    create_slip(conn, "2605", "2026-04-30", simple("1", 30_000, "b"))
    assert summarize_month(conn, "2604").row(C["1"]).closing == 30_000
    assert summarize_month(conn, "2605").row(C["1"]).closing == 30_000


def test_仮の伝票は集計に入らない(conn, slip_ids):
    create_slip(conn, "2604", "2026-04-15", simple("4", 999, "f"), confirm=False)
    assert summarize_month(conn, "2604").expense_total == 33_500


def test_伝票を消すと集計から外れる(conn, slip_ids):
    delete_slip(conn, slip_ids[3])
    s = summarize_month(conn, "2604")
    assert s.expense_total == 30_900
    assert s.check_difference == 0


def test_収益の科目を追加しても検算が合う(conn, slip_ids):
    code = add_account(conn, "配当", "income")
    create_slip(conn, "2604", "2026-04-30", [Line(C["b"], "", 300, 300, "", code)])
    s = summarize_month(conn, "2604")
    assert s.net_profit == 216_880
    assert s.check_difference == 0


def test_給与と賞与の手取りを合計する(conn, slip_ids):
    write_payslip(conn, "2604", "bonus", "2026-04-25", {I["給料"]: 100_000, I["所得税"]: 20_000})
    assert summarize_month(conn, "2604").take_home == 330_000


def test_検算の差を検出できる(conn):
    """トリガーを外して壊れたデータを作り、警告の元になる値が 0 でなくなることを見る。"""
    create_first_month(conn, "2604", {C["b"]: 1_000})
    conn.execute("DROP TRIGGER trg_slip_confirm")
    create_slip(conn, "2604", "2026-04-01", [L("b", "", 50)])
    assert summarize_month(conn, "2604").check_difference == -50


def test_一覧は月次と同じ値になる(conn, slip_ids):
    create_next_month(conn)
    create_slip(conn, "2605", "2026-05-01", simple("4", 1_000, "f"))
    create_slip(conn, "2605", "2026-05-31", simple("ni", 700, "24"))
    create_next_month(conn)
    months = summarize_months(conn)
    assert [m.yymm for m in months] == ["2604", "2605", "2606"]
    assert months == [summarize_month(conn, m.yymm) for m in months]
    assert [m.total_assets for m in months] == [994_580, 994_280, 994_280]
    assert [m.total_assets_ex_gain for m in months] == [989_580, 988_580, 988_580]


def test_ない月は集計できない(conn):
    with pytest.raises(ValueError, match="2604"):
        summarize_month(conn, "2604")


def test_当月支給計と企業型DCは給与と賞与を合計する(conn, slip_ids):
    write_payslip(conn, "2604", "salary", "2026-04-20", {
        I["給料"]: 300_000, I["通勤手当"]: 10_000, I["所得税"]: 60_000, I["企業型DC"]: 5_000,
    })
    write_payslip(conn, "2604", "bonus", "2026-04-25", {I["給料"]: 100_000, I["企業型DC"]: 1_000})
    s = summarize_month(conn, "2604")
    assert (s.gross_pay, s.corporate_dc, s.take_home) == (410_000, 6_000, 350_000)
    create_next_month(conn)
    s = summarize_month(conn, "2605")
    assert (s.gross_pay, s.corporate_dc, s.take_home) == (None, None, None)
    with pytest.raises(ValueError, match="一覧でも使う"):
        delete_item(conn, I["企業型DC"])


def test_割合は総資産に対する負債を引いた後の割合(conn, slip_ids):
    s = summarize_month(conn, "2604")
    assert s.cash_ratio == 869_580 / 994_580 and s.investment_ratio == 125_000 / 994_580
    assert [r.name for r in s.expenses][:2] == ["生活費", "経費含定期"]


def test_総資産が0なら割合はない(conn):
    create_first_month(conn, "2604", {})
    s = summarize_month(conn, "2604")
    assert s.cash_ratio is None and s.investment_ratio is None


def test_最下行の平均と合計(conn, slip_ids):
    create_next_month(conn)
    create_slip(conn, "2605", "2026-05-01", simple("4", 1_001, "f"))
    create_slip(conn, "2605", "2026-05-31", simple("24", 700, "ni"))
    footer = overview_footer(overview_rows(summarize_months(conn)))
    assert footer.total_assets == 993_730  # (994,580 + 992,879) ÷ 2 = 993,729.5
    # 給与明細のない 5 月は、平均にも貯蓄率にも入れない
    assert footer.take_home == footer.gross_pay == 250_000
    assert footer.savings_rate == 216_580 / 250_000
    assert footer.net_profit == 107_790  # (216,580 − 1,001) ÷ 2 = 107,789.5
    assert footer.valuation_gain == 4_300 and footer.corporate_dc == 0  # 合計
    assert footer.expenses[3] == 1_501  # 食費 (2,000 + 1,001) ÷ 2
    assert footer.year_change is None


def test_前年同月比は含み益を除いた差額も出す(conn, slip_ids):
    for _ in range(12):
        create_next_month(conn)
    create_slip(conn, "2704", "2027-04-01", simple("b", 1_000, "23"))
    create_slip(conn, "2704", "2027-04-30", simple("ni", 300, "24"))
    rows = overview_rows(summarize_months(conn))
    assert rows[0].year_change is None and rows[0].year_change_ex_gain is None
    assert (rows[-1].year_change, rows[-1].year_change_ex_gain) == (1_300, 1_000)
