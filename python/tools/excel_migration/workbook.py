"""Excel を読み、月ごとの仕訳・開始残高・給与明細・集計表に直す。

行の位置は月によって違うので、番号では決めず、見出しの文字で探す。
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from kakeibo.payslips import SECTIONS

CARRY_KEY = "21"
LABEL_ROWS = range(1, 151)  # 集計表と給与明細を探す範囲


class ImportProblem(Exception):
    """取り込みを続けられない問題。金額や摘要はメッセージに入れない。"""


@dataclass(frozen=True)
class Row:
    """仕訳の 1 行。科目は Excel のコードを整えたもの。"""

    sheet: str
    no: int
    date: str
    debit_key: str | None
    debit_note: str
    debit_amount: int | None
    credit_amount: int | None
    credit_note: str
    credit_key: str | None

    @property
    def difference(self) -> int:
        return (self.debit_amount or 0) - (self.credit_amount or 0)

    @property
    def complete(self) -> bool:
        """この 1 行だけで貸借が一致し、両側の科目もそろっている。"""
        return (
            self.debit_key is not None and self.credit_key is not None
            and self.debit_amount is not None and self.debit_amount == self.credit_amount
        )


@dataclass(frozen=True)
class SheetPayslip:
    sheet: str
    kind: str  # salary / bonus
    items: dict[tuple[str, str], int]  # {(区分, 項目名): 金額}。0 円の項目は入れない
    net_pay: int  # Excel の手取り。計算の確認に使う
    row_no: int | None  # 手取りを参照している仕訳の行。1 つに決まらなければ None


@dataclass
class MonthSheet:
    yymm: str
    rows: list[Row] = field(default_factory=list)
    opening: dict[str, int] = field(default_factory=dict)  # 月初の繰越。負債もプラス
    payslips: list[SheetPayslip] = field(default_factory=list)
    totals: dict[str, int] = field(default_factory=dict)  # 集計表の差引（科目コード別）
    total_assets: int = 0
    ignored_rows: list[int] = field(default_factory=list)  # 科目コードも日付もない行


@dataclass
class Book:
    months: list[MonthSheet]  # 取り込む月。古い順
    latest: MonthSheet  # ファイルの中で一番新しい月。取り込む範囲より後のこともある
    values: Any  # 計算結果だけを持つブック


# 名前が違うだけで、初期の項目と同じ意味のもの。ほかの項目は Excel の名前のまま取り込む。
_ALIASES = {
    ("taxable", "本給"): "給料",
    ("taxable", "賞与"): "給料",
    ("taxable", "その他"): "その他支給",
    ("nontaxable", "通勤交通費"): "通勤手当",
    ("deduction", "その他"): "その他控除",
    ("tax", "厚生年金"): "厚生年金保険",
}
_HEADINGS = {label: section for section, label in SECTIONS.items() if section != "reference"}
_REFERENCE = "企業型DC"
_REFUNDS = ("年末調整", "年調過不足額")  # 手取りに足す還付
_TOTAL_LABELS = ("合計", "当月支給計", "当月控除計")


def read_workbook(content: bytes, until: str) -> Book:
    """月次シートを読む。until（YYMM）より後の月は、一番新しい 1 枚だけを latest に入れる。

    ファイルの中身を受け取るので、元の Excel に触れることはない。
    """
    # 数式の文字と、保存されている計算結果は、別々に開かないと読めない
    formulas = load_workbook(BytesIO(content))
    values = load_workbook(BytesIO(content), data_only=True)
    names = sorted(n for n in values.sheetnames if re.fullmatch(r"\d\d(0[1-9]|1[0-2])", n))
    months = [_read_month(n, formulas[n], values[n]) for n in names if n <= until]
    if not months:
        raise ImportProblem("月次シートが見つかりません")
    last = names[-1]
    latest = months[-1] if last <= until else _read_month(last, formulas[last], values[last])
    return Book(months, latest, values)


def normalize_key(value: Any) -> str | None:
    """科目コードを整える。数値の 4 や 4.0、全角、大文字、空白の違いを吸収する。"""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return unicodedata.normalize("NFKC", str(value)).strip().lower() or None


def normalize_label(value: Any) -> str:
    """見出しの文字を整える。全角、大文字、空白、改行、かっこ、「の」の違いを吸収する。"""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = unicodedata.normalize("NFKC", "" if value is None else str(value)).lower()
    return re.sub(r"[\s()\[\]「」・:.の]", "", text)


def read_amount(value: Any, where: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ImportProblem(f"{where}：金額が数値ではありません")
    # 計算結果には 1e-10 くらいの誤差が乗ることがある
    if abs(value - round(value)) > 1e-6:
        raise ImportProblem(f"{where}：金額が整数ではありません")
    return round(value)


def read_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _read_month(yymm: str, formulas: Any, values: Any) -> MonthSheet:
    month = MonthSheet(yymm)
    in_assets = False  # 資産の繰越が続いている間だけ True
    carry_date: Any = None  # 資産の繰越の先頭行の日付
    asset_total, assets = 0, 0
    for no in range(2, values.max_row + 1):
        cells = [values.cell(no, c).value for c in range(1, 8)]
        where = f"{yymm}!{no}"
        debit_key, credit_key = normalize_key(cells[1]), normalize_key(cells[6])
        debit = read_amount(cells[3], f"{where} 借方")
        credit = read_amount(cells[4], f"{where} 貸方")
        if debit_key is None and credit_key is None and debit is None and credit is None:
            continue
        if cells[0] is None and debit_key is None and credit_key is None:
            month.ignored_rows.append(no)
            continue

        # 繰越：負債は 1 行ずつ借方が 21。資産は先頭行だけ貸方が 21 で、
        # 貸方金額に全部の合計が入り、続く行は借方だけになる。
        if debit_key == CARRY_KEY:
            if credit_key is None:
                raise ImportProblem(f"{where}：繰越の行に科目がありません")
            month.opening[credit_key] = credit or 0
            continue
        if credit_key == CARRY_KEY:
            in_assets, asset_total, carry_date = True, credit or 0, cells[0]
        elif in_assets and (
            credit is not None or credit_key is not None
            # 繰越のすぐ後に、金額が空の仮置き行があるとき。続きと読むと、繰越が 0 になる。
            # 数字のコードは費用か収益なので、資産の繰越ではない
            or (debit is None and debit_key is not None and (
                cells[0] != carry_date or debit_key in month.opening or debit_key.isdigit()
            ))
        ):
            in_assets = False
        if in_assets:
            if debit_key is None:
                raise ImportProblem(f"{where}：繰越の行に科目がありません")
            month.opening[debit_key] = debit or 0
            assets += debit or 0
            continue

        if not isinstance(cells[0], (datetime, date)):
            raise ImportProblem(f"{where}：日付がありません")
        month.rows.append(Row(
            yymm, no, cells[0].strftime("%Y-%m-%d"),
            debit_key, read_text(cells[2]), debit, credit, read_text(cells[5]), credit_key,
        ))
    if assets != asset_total:
        # 普通の仕訳を繰越と取り違えたら、ここで気づける
        raise ImportProblem(f"{yymm}：資産の繰越の合計が、内訳と一致しません")
    _read_totals(month, values)
    _read_payslips(month, formulas, values)
    return month


def _read_totals(month: MonthSheet, values: Any) -> None:
    """集計表（K〜O 列）。取り込まず、突き合わせに使う。"""
    found = False
    for no in LABEL_ROWS:
        value = values.cell(no, 15).value
        if not isinstance(value, (int, float)):
            continue
        key = normalize_key(values.cell(no, 11).value)
        if key is not None and key != CARRY_KEY:
            month.totals[key] = round(value)
        if read_text(values.cell(no, 14).value) == "総資産":
            month.total_assets, found = round(value), True
    if not found or not month.totals:
        raise ImportProblem(f"{month.yymm}：集計表か総資産が見つかりません")


def _read_payslips(month: MonthSheet, formulas: Any, values: Any) -> None:
    """給与明細。「課税支給」の見出しを左上とする 5 列の表が、1 か月に 1 つか 2 つある。"""
    for column in range(16, 31):
        for no in LABEL_ROWS:
            if read_text(values.cell(no, column).value) == "課税支給":
                payslip = _read_payslip(month, formulas, values, column)
                if payslip is not None:
                    month.payslips.append(payslip)
                break


def _read_payslip(
    month: MonthSheet, formulas: Any, values: Any, left: int
) -> SheetPayslip | None:
    items: dict[tuple[str, str], int] = {}
    kind = "salary"
    net_pay: int | None = None
    net_cell = ""
    for column in (left, left + 3):  # 支給の列と、控除の列
        group: str | None = None
        for no in LABEL_ROWS:
            label = read_text(values.cell(no, column).value)
            if label in _HEADINGS:
                group = _HEADINGS[label]
                continue
            if not label or group is None or label in _TOTAL_LABELS:
                continue
            where = f"{month.yymm}!{get_column_letter(column)}{no}"
            amount = read_amount(values.cell(no, column + 1).value, where) or 0
            if label == "手取り":
                # 明細が 2 つある月は、下にもう一度、合算の手取りが出る。先のほうを使う
                if net_pay is None:
                    net_pay, net_cell = amount, f"{get_column_letter(column + 1)}{no}"
                continue
            if label == _REFERENCE:
                items.setdefault(("reference", label), amount)  # 同上
                continue
            if label in _REFUNDS:
                key = ("tax", "年末調整の還付")
            else:
                key = (group, _ALIASES.get((group, label), label))
                if label == "賞与":
                    kind = "bonus"
            items[key] = items.get(key, 0) + amount
    items = {key: amount for key, amount in items.items() if amount}
    if net_pay is None:
        raise ImportProblem(f"{month.yymm}：給与明細に手取りがありません")
    if net_pay == 0 and not items:
        return None  # 未記入の欄
    return SheetPayslip(month.yymm, kind, items, net_pay, _paid_row(month, formulas, net_cell))


def _paid_row(month: MonthSheet, formulas: Any, net_cell: str) -> int | None:
    """貸方金額が「=$U$41」のように手取りのセルを参照している仕訳の行。

    金額の一致で探すと、偶然同じ額の仕訳とつながるおそれがある。
    """
    found = [
        row.no for row in month.rows
        if str(formulas.cell(row.no, 5).value).replace("$", "") == f"={net_cell}"
    ]
    return found[0] if len(found) == 1 else None
