"""取り込む DB を、翌月のシートと「一覧」シートとも照合する。

ここで差が出ても、取り込んだ仕訳の誤りとは限らないので、入れ替えは止めずに知らせる。
"""

import json
import re
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

from excel_migration.baseline import Baseline
from excel_migration.load import Difference, account_codes, compare_month
from excel_migration.masters import template_rows
from excel_migration.workbook import ImportProblem, MonthSheet, normalize_label
from kakeibo.accounts import list_accounts
from kakeibo.db import connect, init_db
from kakeibo.months import create_next_month, list_months, next_yymm
from kakeibo.summary import OverviewRow, overview_rows, summarize_month, summarize_months

EXPENSE_KEYS = [str(n) for n in range(1, 10)]

# {項目: 「一覧」の見出しの候補}。normalize_label で整えた形で書く。費目別は別に扱う。
OVERVIEW_HEADINGS = {
    "総資産": ("総資産",),
    "前年同月比": ("前年同月比",),
    "含み益除く": ("総資産含み益除く", "含み益除く", "総資産含み益除"),
    "前年同月比（含み益除く）": ("前年同月比含み益除く", "含み益除く前年同月比"),
    "現金資産": ("現金資産", "現金"),
    "現金割合": ("現金割合", "現金比率", "現金資産割合"),
    "投信資産": ("投信資産", "投信"),
    "投信割合": ("投信割合", "投信比率", "投信資産割合"),
    "当月支給計": ("当月支給計", "支給計"),
    "手取り": ("手取り", "手取"),
    "費用": ("費用", "費用合計", "費用計"),
    "経費以外": ("経費以外", "費用経費以外"),
    "純利益": ("純利益",),
    "貯蓄率": ("貯蓄率",),
    "評価益": ("評価益", "有価証券評価益"),
    "企業型DC": ("企業型dc",),
}

KNOWN = "調査済みの差.json"


@dataclass
class OverviewCheck:
    differences: list[tuple[str, str, Any, Any]] = field(default_factory=list)  # 月, 項目, Excel, システム
    known: list[tuple[str, str, Any, Any]] = field(default_factory=list)
    missing_items: list[str] = field(default_factory=list)  # 見出しが見つからない列
    missing_months: list[str] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)  # 見つけた見出しの行。列を足すときの手がかり
    months: int = 0


def read_known(path: Path) -> set[tuple[str, str]]:
    """調べた結果、アプリの誤りではないと分かっている「一覧」の差。{(月, 項目)}"""
    if not path.exists():
        return set()
    try:
        return {(k["month"], k["item"]) for k in json.loads(path.read_text(encoding="utf-8-sig"))}
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ImportProblem(f"{path} の書き方が正しくありません") from e


def compare_next_month(
    conn: sqlite3.Connection, latest: MonthSheet, baseline: Baseline
) -> tuple[int, list[Difference]] | None:
    """写しの上で翌月を作り、Excel の翌月のシートと比べる。(除いた行数, 差) を返す。

    Excel の翌月に先に入れた仕訳は、定型仕訳ではないので、その分を引いて比べる。
    翌月のシートがなければ None。
    """
    if latest.yymm != next_yymm(list_months(conn)[-1]):
        return None
    copy = connect(":memory:")
    try:
        conn.backup(copy)
        create_next_month(copy)
        extra = latest.rows[len(template_rows(latest)):]
        names = {code: key for key, code in account_codes(copy, baseline).items()}
        category = {names[a.code]: a.category for a in list_accounts(copy) if a.code in names}
        totals, total_assets = dict(latest.totals), latest.total_assets
        for row in extra:
            for key, amount in (
                (row.debit_key, row.debit_amount or 0), (row.credit_key, -(row.credit_amount or 0)),
            ):
                if key is None:
                    continue
                sign = 1 if category[key] in ("expense", "asset") else -1
                totals[key] = totals.get(key, 0) - sign * amount
                if category[key] in ("asset", "liability"):
                    total_assets -= amount
        expected = replace(latest, totals=totals, total_assets=total_assets)
        return len(extra), compare_month(names, expected, summarize_month(copy, latest.yymm))
    finally:
        copy.close()


def compare_overview(
    conn: sqlite3.Connection, values: Any, baseline: Baseline,
    known: Collection[tuple[str, str]] = (),
) -> OverviewCheck | None:
    """「一覧」シートと、アプリの一覧を比べる。表が見つからなければ None。"""
    if "一覧" not in values.sheetnames:
        return None
    sheet = values["一覧"]
    codes = baseline.account_codes()
    header, columns = _find_columns(sheet, _headings(conn, codes))
    if "総資産" not in columns or len(columns) < 3:
        return None
    rows = overview_rows(summarize_months(conn))
    excel_rows = _month_rows(sheet, header, {r.month.yymm for r in rows})
    if not excel_rows:
        return None
    result = OverviewCheck(
        missing_items=[i for i in (*OVERVIEW_HEADINGS, *_expense_items()) if i not in columns],
        headings=[str(c.value) for c in sheet[header] if c.value is not None],
    )
    for r in rows:
        yymm = r.month.yymm
        if yymm not in excel_rows:
            result.missing_months.append(yymm)
            continue
        result.months += 1
        system = _values(r, codes)
        for item, column in columns.items():
            excel = sheet.cell(excel_rows[yymm], column).value
            # 空欄、#DIV/0! などの文字、0 は、どれも「値がない」とみなす
            number = excel if isinstance(excel, (int, float)) else 0
            if abs(number - (system[item] or 0)) > 1e-6:
                target = result.known if (yymm, item) in known else result.differences
                target.append((yymm, item, excel, system[item]))
    return result


def _expense_items() -> list[str]:
    return [f"費目 {key}" for key in EXPENSE_KEYS]


def _headings(conn: sqlite3.Connection, codes: dict[str, int]) -> dict[str, tuple[str, ...]]:
    """費目別の列は、コード、科目名、その両方のどれで書かれていてもよい。"""
    names = {a.code: normalize_label(a.name) for a in list_accounts(conn)}
    seed = connect(":memory:")
    try:
        init_db(seed)
        initial = {a.code: normalize_label(a.name) for a in list_accounts(seed)}
    finally:
        seed.close()
    found: dict[str, tuple[str, ...]] = dict(OVERVIEW_HEADINGS)
    for key in EXPENSE_KEYS:
        both = (names[codes[key]], initial[codes[key]])
        found[f"費目 {key}"] = (key, *both, *(key + name for name in both))
    return found


def _find_columns(sheet: Any, headings: dict[str, tuple[str, ...]]) -> tuple[int, dict[str, int]]:
    best: tuple[int, dict[str, int]] = (0, {})
    for no in range(1, min(sheet.max_row, 50) + 1):
        labels = [normalize_label(sheet.cell(no, c).value) for c in range(1, sheet.max_column + 1)]
        columns = {}
        for item, names in headings.items():
            if name := next((n for n in names if n in labels), None):
                columns[item] = labels.index(name) + 1
        # 「前年同月比」が 2 つ並んでいれば、後のほうを含み益を除いたものとみなす
        again = [c for c, label in enumerate(labels, 1) if label == "前年同月比"]
        if len(again) == 2:
            columns.setdefault("前年同月比（含み益除く）", again[1])
        if len(columns) > len(best[1]):
            best = no, columns
    return best


def _month_rows(sheet: Any, header: int, months: set[str]) -> dict[str, int]:
    """{YYMM: 行番号}。月の列を選び、取り込んだ月がどの行にあるかを返す。

    グラフ用に、1 か月ずれた日付の列が並んでいることがある。そのため、見出しが
    「シート名」の列、日付型でない列、日付型の列の順に選ぶ。
    """
    found: list[tuple[bool, bool, dict[str, int]]] = []  # シート名か, 日付型でないか, 行番号
    for column in range(1, sheet.max_column + 1):
        rows: dict[str, int] = {}
        for no in range(header + 1, sheet.max_row + 1):
            yymm = _yymm(sheet.cell(no, column).value)
            if yymm in months:
                rows.setdefault(yymm, no)
        named = normalize_label(sheet.cell(header, column).value) == "シート名"
        plain = any(not isinstance(sheet.cell(no, column).value, date) for no in rows.values())
        found.append((named, plain, rows))
    # 金額が偶然 YYMM と同じ数になった列を選ばないよう、月が半分も並ばない列は除く
    most = max(len(rows) for _, _, rows in found)
    likely = [f for f in found if len(f[2]) * 2 >= most]
    return max(likely, key=lambda f: (f[0], f[1], len(f[2])))[2]


def _yymm(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return f"{value:%y%m}"
    text = normalize_label(value)
    if m := re.fullmatch(r"(?:20)?(\d\d)[年/-](\d{1,2})月?", text):
        return f"{m[1]}{int(m[2]):02d}"
    return text


def _values(r: OverviewRow, codes: dict[str, int]) -> dict[str, float | None]:
    m = r.month
    return {
        "総資産": m.total_assets, "前年同月比": r.year_change,
        "含み益除く": m.total_assets_ex_gain, "前年同月比（含み益除く）": r.year_change_ex_gain,
        "現金資産": m.cash_overview, "現金割合": m.cash_ratio,
        "投信資産": m.investment, "投信割合": m.investment_ratio,
        "当月支給計": m.gross_pay, "手取り": m.take_home, "費用": m.expense_total,
        "経費以外": m.expense_other, "純利益": m.net_profit, "貯蓄率": m.savings_rate,
        "評価益": m.valuation_gain, "企業型DC": m.corporate_dc,
        **{f"費目 {key}": m.row(codes[key]).net for key in EXPENSE_KEYS},
    }
