"""月次の集計。結果は保存せず、呼ばれるたびに仕訳から計算する。"""

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import floor

from kakeibo.accounts import BUSINESS, INVESTMENT_CODES, LIVING, VALUATION, list_accounts
from kakeibo.payslips import CORPORATE_DC


@dataclass(frozen=True)
class AccountRow:
    """科目別集計の 1 行。opening、net、closing は、その科目が増える向きがプラス。"""

    code: int
    name: str
    category: str
    opening: int  # 月初の繰越。費用と収益は毎月 0 から始まる
    debit: int  # 当月の借方合計（開始残高は含めない）
    credit: int  # 当月の貸方合計（同上）
    net: int  # 当月の差引
    closing: int  # 月末の残高 = opening + net


@dataclass(frozen=True)
class MonthSummary:
    yymm: str
    rows: tuple[AccountRow, ...]
    opening_net_assets: int  # 開始純資産
    expense_total: int  # 費用合計
    net_profit: int  # 純利益（評価益を含まない）
    valuation_gain: int  # 当月の評価益
    asset_total: int  # 資産合計
    liability_total: int  # 負債合計
    total_assets: int  # 総資産 = 資産合計 − 負債合計
    investment: int  # 投信資産
    cash_monthly: int  # 現金資産（月次）。負債を引く前
    cash_overview: int  # 現金資産（一覧）。負債を引いた後
    total_assets_ex_gain: int  # 総資産（含み益除く）
    expense_other: int  # 経費以外
    gross_pay: int | None  # 当月支給計（賞与を含む）。給与明細がなければ None
    corporate_dc: int | None  # 企業型DC。同上
    take_home: int | None  # 手取り（賞与を含む）。同上
    savings_rate: float | None  # 貯蓄率。手取りがなければ None
    check_difference: int  # 検算の差。0 でなければ画面で警告する

    def row(self, code: int) -> AccountRow:
        return next(r for r in self.rows if r.code == code)

    @property
    def expenses(self) -> tuple[AccountRow, ...]:
        """費目別の費用。科目の表示順。"""
        return tuple(r for r in self.rows if r.category == "expense")

    @property
    def cash_ratio(self) -> float | None:
        return _ratio(self.cash_overview, self.total_assets)

    @property
    def investment_ratio(self) -> float | None:
        return _ratio(self.investment, self.total_assets)


@dataclass(frozen=True)
class OverviewRow:
    """一覧の 1 か月分。前年同月比は差額で、前年の月がなければ None。"""

    month: MonthSummary
    year_change: int | None
    year_change_ex_gain: int | None


@dataclass(frozen=True)
class OverviewFooter:
    """一覧の最下行。valuation_gain と corporate_dc だけは合計で、ほかは平均。"""

    total_assets: int
    year_change: int | None
    total_assets_ex_gain: int
    year_change_ex_gain: int | None
    cash_overview: int
    investment: int
    gross_pay: int | None
    take_home: int | None
    expense_total: int
    expenses: tuple[int, ...]
    expense_other: int
    net_profit: int
    cash_ratio: float | None
    investment_ratio: float | None
    savings_rate: float | None
    valuation_gain: int
    corporate_dc: int


# 月・科目ごとの合計。開始残高の伝票は最初の月に属するが、当月の動きではなく
# 繰越として扱うので、kind で分けておく。
_TOTALS = """
SELECT yymm, kind, code, sum(debit) AS debit, sum(credit) AS credit
FROM v_posting
WHERE yymm <= :until
GROUP BY yymm, kind, code
"""


def summarize_months(conn: sqlite3.Connection, until: str = "9999") -> list[MonthSummary]:
    """最初の月から until までの集計を、古い順に返す。

    DB を読むのは月数によらず 3 回だけで、残高は古い月から順に足して求める。
    月次も一覧もこの関数を使うので、計算の規則はここにしかない。
    """
    accounts = list_accounts(conn)
    months = [
        r["yymm"]
        for r in conn.execute(
            "SELECT yymm FROM month WHERE yymm <= ? ORDER BY yymm", (until,)
        )
    ]
    totals = {
        (r["yymm"], r["kind"], r["code"]): (r["debit"], r["credit"])
        for r in conn.execute(_TOTALS, {"until": until})
    }
    pay = {
        r["yymm"]: (r["gross"], r["dc"], r["net"])
        for r in conn.execute(
            """
            SELECT p.yymm, sum(p.gross_total) AS gross, coalesce(sum(a.amount), 0) AS dc,
                   sum(p.net_pay) AS net
            FROM v_payslip p
            LEFT JOIN payslip_amount a ON a.payslip_id = p.id AND a.item_id = ?
            GROUP BY p.yymm
            """,
            (CORPORATE_DC,),
        )
    }

    balances = {a.code: 0 for a in accounts}  # 前月末の残高
    cumulative_gain = 0  # 開始月から当月までの評価益の累計
    result = []
    for yymm in months:
        rows = []
        for a in accounts:
            # 費用と資産は借方、収益・負債・繰越は貸方がプラス
            sign = 1 if a.category in ("expense", "asset") else -1
            opening_debit, opening_credit = totals.get((yymm, "opening", a.code), (0, 0))
            debit, credit = totals.get((yymm, "normal", a.code), (0, 0))
            opening = balances[a.code] + sign * (opening_debit - opening_credit)
            net = sign * (debit - credit)
            rows.append(
                AccountRow(a.code, a.name, a.category, opening, debit, credit, net, opening + net)
            )
            # 費用と収益は毎月 0 から始まるので、残高を持ち越さない
            if a.category not in ("expense", "income"):
                balances[a.code] = opening + net
            if a.code == VALUATION:
                cumulative_gain += net
        result.append(_summarize(yymm, rows, cumulative_gain, pay.get(yymm, (None, None, None))))
    return result


def summarize_month(conn: sqlite3.Connection, yymm: str) -> MonthSummary:
    months = summarize_months(conn, until=yymm)
    if not months or months[-1].yymm != yymm:
        raise ValueError(f"月 {yymm} がありません")
    return months[-1]


def overview_rows(months: Sequence[MonthSummary]) -> list[OverviewRow]:
    by_month = {m.yymm: m for m in months}
    result = []
    for m in months:
        before = by_month.get(f"{int(m.yymm[:2]) - 1:02d}{m.yymm[2:]}")
        result.append(OverviewRow(
            m,
            m.total_assets - before.total_assets if before else None,
            m.total_assets_ex_gain - before.total_assets_ex_gain if before else None,
        ))
    return result


def overview_footer(rows: Sequence[OverviewRow]) -> OverviewFooter:
    """渡された月（1 か月以上）の平均。値のない月は、その項目の平均に入れない。"""
    months = [r.month for r in rows]

    def mean(item: Callable[[MonthSummary], int]) -> int:
        return _round(Fraction(sum(map(item, months)), len(months)))

    def mean_known(values: Sequence[int | None]) -> int | None:
        known = [v for v in values if v is not None]
        return _round(Fraction(sum(known), len(known))) if known else None

    # 率は、月ごとの率を平均すると金額の小さい月に引きずられるので、合計どうしで割る
    paid = [m for m in months if m.take_home]
    assets = sum(m.total_assets for m in months)
    return OverviewFooter(
        total_assets=mean(lambda m: m.total_assets),
        year_change=mean_known([r.year_change for r in rows]),
        total_assets_ex_gain=mean(lambda m: m.total_assets_ex_gain),
        year_change_ex_gain=mean_known([r.year_change_ex_gain for r in rows]),
        cash_overview=mean(lambda m: m.cash_overview),
        investment=mean(lambda m: m.investment),
        gross_pay=mean_known([m.gross_pay for m in months]),
        take_home=mean_known([m.take_home for m in months]),
        expense_total=mean(lambda m: m.expense_total),
        expenses=tuple(
            _round(Fraction(sum(r.net for r in column), len(months)))
            for column in zip(*(m.expenses for m in months), strict=True)
        ),
        expense_other=mean(lambda m: m.expense_other),
        net_profit=mean(lambda m: m.net_profit),
        cash_ratio=_ratio(sum(m.cash_overview for m in months), assets),
        investment_ratio=_ratio(sum(m.investment for m in months), assets),
        savings_rate=_ratio(
            sum(m.net_profit for m in paid), sum(m.take_home or 0 for m in paid)
        ),
        valuation_gain=sum(m.valuation_gain for m in months),
        corporate_dc=sum(m.corporate_dc or 0 for m in months),
    )


def _ratio(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _round(value: Fraction) -> int:
    """1 円未満を四捨五入する。"""
    return floor(value + Fraction(1, 2))


def _summarize(
    yymm: str, rows: list[AccountRow], cumulative_gain: int,
    pay: tuple[int, int, int] | tuple[None, None, None],
) -> MonthSummary:
    """科目別の行から、月次の集計に出す項目を求める。"""

    def total(category: str) -> int:
        return sum(r.closing for r in rows if r.category == category)

    closing = {r.code: r.closing for r in rows}
    opening_net_assets = sum(
        r.opening if r.category == "asset" else -r.opening
        for r in rows if r.category in ("asset", "liability")
    )
    expense_total = total("expense")
    valuation_gain = closing[VALUATION]
    net_profit = total("income") - valuation_gain - expense_total
    asset_total = total("asset")
    liability_total = total("liability")
    total_assets = asset_total - liability_total
    investment = sum(closing[code] for code in INVESTMENT_CODES)
    gross_pay, corporate_dc, take_home = pay

    return MonthSummary(
        yymm=yymm,
        rows=tuple(rows),
        opening_net_assets=opening_net_assets,
        expense_total=expense_total,
        net_profit=net_profit,
        valuation_gain=valuation_gain,
        asset_total=asset_total,
        liability_total=liability_total,
        total_assets=total_assets,
        investment=investment,
        cash_monthly=asset_total - investment,
        cash_overview=total_assets - investment,
        total_assets_ex_gain=total_assets - cumulative_gain,
        expense_other=expense_total - closing[LIVING] - closing[BUSINESS],
        gross_pay=gross_pay,
        corporate_dc=corporate_dc,
        take_home=take_home,
        savings_rate=net_profit / take_home if take_home else None,
        check_difference=opening_net_assets + net_profit + valuation_gain - total_assets,
    )
