"""定型仕訳・サブスク・通勤経路を Excel から読み、DB に入れる。

Excel が正なので、画面で登録した内容は引き継がず、毎回 Excel の内容で作る。
表が見つからないときは、0 件で置き換えてしまわないように止める。
"""

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from itertools import takewhile
from pathlib import Path
from typing import Any

from excel_migration.baseline import Baseline
from excel_migration.load import Loaded, account_codes, check_keys
from excel_migration.workbook import (
    Book,
    ImportProblem,
    MonthSheet,
    Row,
    normalize_key,
    normalize_label,
    read_amount,
    read_text,
)
from kakeibo.accounts import list_accounts
from kakeibo.commute import CommuteRoute, save_route
from kakeibo.dates import previous_month_end
from kakeibo.db import transaction
from kakeibo.recurring import RecurringEntry, save_recurring
from kakeibo.subscriptions import Subscription, save_subscription

CARDS = "支払カードの対応.json"
UNKNOWN = "要確認"

# {項目: 見出しの候補}。候補は normalize_label で整えた形で書く。
# Excel の見出しがどれとも違っていたら、ここに足す。
SUBSCRIPTION_HEADINGS = {
    "service": ("サービス", "サービス名", "名称", "契約"),
    "status": ("状態", "ステータス", "契約状態", "契約状況", "状況"),
    "cycle": ("周期", "周期月数", "周期月", "周期ヶ月", "周期か月", "支払周期", "更新周期", "契約周期"),
    "amount": ("金額", "料金", "支払額", "支払金額", "金額円", "料金円"),
    "last": ("直近支払日", "直近支払", "最終支払日", "前回支払日", "支払日"),
    "next": ("次回更新日", "次回更新", "次回支払日", "更新日"),
    "card": ("支払カード", "支払元", "支払方法", "カード", "支払"),
    "genre": ("分類", "ジャンル", "種別", "種類", "カテゴリ", "カテゴリー"),
    "note": ("備考", "メモ"),
}
OPTIONAL = ("genre", "note")
STATUSES = {
    "契約中": "active", "解約予定": "cancelling",
    "終了": "ended", "解約済": "ended", "解約済み": "ended", "解約": "ended",
}


@dataclass(frozen=True)
class SheetSubscription:
    no: int  # 行番号
    data: Subscription  # card_code は、まだ入っていない
    card: str  # Excel に書かれた支払カード
    next_date: date | None  # Excel の次回更新日。計算の確認に使う


def load_masters(
    conn: sqlite3.Connection, book: Book, cards: Mapping[str, str], baseline: Baseline,
    result: Loaded,
) -> None:
    """科目を引き継いだ後の DB に入れる。件数と、知らせることは result に加える。"""
    codes = account_codes(conn, baseline)
    templates = template_rows(book.latest)
    check_keys([book.latest], codes)
    subscriptions = read_subscriptions(book.values)
    routes = read_routes(book.values, codes[baseline.ic_key], codes[baseline.card_key])
    with transaction(conn):
        for row in templates:
            _save(f"{row.sheet}!{row.no}", lambda: save_recurring(conn, _recurring(row, codes)))
        payers = _payers(conn, cards, codes)
        unmatched, moved = [], []
        for s in subscriptions:
            code = payers.get(normalize_label(s.card))
            if s.card and code is None:
                unmatched.append(s.no)
            subscription = Subscription(**{**vars(s.data), "card_code": code})
            _save(f"サブスク!{s.no}", lambda: save_subscription(conn, subscription))
            if s.next_date and subscription.next_date and s.next_date != subscription.next_date:
                moved.append(s.no)
        for no, route in routes:
            _save(f"メモ!{no}", lambda: save_route(conn, route))
    if unmatched:
        result.notices.append(
            f"サブスクの支払カードを科目に対応付けられず、空にしました：{len(unmatched)} 件"
            f"（{_rows(unmatched)}）。対応は {CARDS} に書けます"
        )
    if moved:
        result.notices.append(
            f"サブスクの次回更新日が、支払日と周期からの計算と違います：{len(moved)} 件（{_rows(moved)}）"
        )
    result.masters = {
        f"定型仕訳（{book.latest.yymm} から）": len(templates),
        "サブスク": len(subscriptions), "通勤経路": len(routes),
    }
    if unknown := sum(s.data.renewal_unknown for s in subscriptions):
        result.masters["うち次回更新日が要確認のサブスク"] = unknown


def template_rows(month: MonthSheet) -> list[Row]:
    """繰越のすぐ後に続く、前月末付の行。月の途中に入れた仕訳は含めない。"""
    day = previous_month_end(month.yymm)
    rows = list(takewhile(lambda r: r.date == day, month.rows))
    if not rows:
        raise ImportProblem(f"{month.yymm}：繰越の後に、前月末付の定型仕訳が見つかりません")
    return rows


def _recurring(row: Row, codes: Mapping[str, int]) -> RecurringEntry:
    if row.debit_key is None or row.credit_key is None or row.debit_amount != row.credit_amount:
        raise ValueError("定型仕訳は、借方と貸方の科目と金額が 1 行でそろっている必要があります")
    return RecurringEntry(
        codes[row.debit_key], codes[row.credit_key], row.debit_amount,
        row.debit_note, row.credit_note,
    )


def read_subscriptions(values: Any) -> list[SheetSubscription]:
    sheet = _sheet(values, "サブスク")
    header, columns = _find_header(sheet)
    found = []
    ended = False  # 表の下の空行を過ぎた
    for no in range(header + 1, sheet.max_row + 1):
        cells = {k: sheet.cell(no, c).value for k, c in columns.items()}
        where = f"サブスク!{no}"
        service, status = read_text(cells["service"]), normalize_label(cells["status"])
        if not service and not status:
            ended = True
            continue
        if ended and status not in STATUSES:
            continue  # 表の下の合計や注記
        if normalize_label(service) in ("合計", "計", "小計"):
            ended = True
            continue
        if not service or status not in STATUSES:
            raise ImportProblem(f"{where}：サービスか状態を読み取れません")
        amount = read_amount(cells["amount"], where)
        if amount is None:
            raise ImportProblem(f"{where}：金額がありません")
        found.append(SheetSubscription(
            no,
            Subscription(
                service, _months(cells["cycle"], where), amount, STATUSES[status],
                read_text(cells.get("genre")), _date(cells["last"], where),
                note=read_text(cells.get("note")),
                renewal_unknown=UNKNOWN in read_text(cells["next"]),
            ),
            read_text(cells["card"]),
            _date(cells["next"], where),
        ))
    if not found:
        raise ImportProblem("サブスク：表に契約がありません")
    return found


def _find_header(sheet: Any) -> tuple[int, dict[str, int]]:
    """見出しが一番多く並ぶ行を探し、(行番号, {項目: 列}) を返す。"""
    best: tuple[int, dict[str, int]] = (0, {})
    for no in range(1, min(sheet.max_row, 50) + 1):
        labels = [normalize_label(sheet.cell(no, c).value) for c in range(1, sheet.max_column + 1)]
        columns = {}
        for item, names in SUBSCRIPTION_HEADINGS.items():
            # 候補は、確かな順に並べてある
            if name := next((n for n in names if n in labels), None):
                columns[item] = labels.index(name) + 1
        if len(columns) > len(best[1]):
            best = no, columns
    missing = [names[0] for item, names in SUBSCRIPTION_HEADINGS.items()
               if item not in best[1] and item not in OPTIONAL]
    if missing:
        raise ImportProblem(
            f"サブスク：見出しが見つかりません（{'、'.join(missing)}）。"
            "Excel の見出しを、masters.py の SUBSCRIPTION_HEADINGS に足してください"
        )
    return best


def _months(value: Any, where: str) -> int:
    """周期を月数にする。「1か月」「1年」のような書き方も読む。"""
    text = normalize_label(value)
    if m := re.fullmatch(r"(\d+)(か月|ヶ月|ヵ月|カ月|ケ月|月|年)?", text):
        return int(m[1]) * (12 if m[2] == "年" else 1)
    known = {"毎月": 1, "月額": 1, "月払い": 1, "毎年": 12, "年額": 12, "年払い": 12}
    if text in known:
        return known[text]
    raise ImportProblem(f"{where}：周期を読み取れません")


def _date(value: Any, where: str) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = normalize_label(value)
    if text in ("", "-", "―", "—", "ー", "なし") or UNKNOWN in text:
        return None
    raise ImportProblem(f"{where}：日付を読み取れません")


def read_routes(values: Any, ic_code: int, card_code: int) -> list[tuple[int, CommuteRoute]]:
    """「メモ」の運賃表。B・C 列が駅の組、右に支払方法ごとの運賃が並ぶ。

    「○○Suica」のうち、カードと同じ会社名が付く列は、全部を IC で払うときの運賃なので使わない。
    """
    sheet = _sheet(values, "メモ")
    tables = []
    for no in range(1, sheet.max_row + 1):
        labels = {c: normalize_label(sheet.cell(no, c).value) for c in range(4, sheet.max_column + 1)}
        card = [(c, t.removesuffix("クレカ")) for c, t in labels.items() if t.endswith("クレカ")]
        if len(card) == 1:
            company = card[0][1]
            ic = [c for c, t in labels.items()
                  if t.endswith("suica") and not (company and t.startswith(company))]
            if len(ic) == 1:
                tables.append((no, ic[0], card[0][0]))
    if len(tables) != 1:
        raise ImportProblem("メモ：通勤経路の運賃の見出しを 1 か所に決められません")
    header, ic_column, card_column = tables[0]
    found = []
    for no in range(header + 1, sheet.max_row + 1):
        stations = [read_text(sheet.cell(no, c).value) for c in (2, 3)]
        if not any(stations):
            break
        if not all(stations):
            raise ImportProblem(f"メモ!{no}：駅の組がそろっていません")
        ic_fare, card_fare = (
            read_amount(sheet.cell(no, c).value, f"メモ!{no}") or 0
            for c in (ic_column, card_column)
        )
        found.append((no, CommuteRoute(
            " ⇔ ".join(stations), ic_fare, card_fare, ic_code, card_code
        )))
    if not found:
        raise ImportProblem("メモ：通勤経路の表に経路がありません")
    return found


def read_cards(path: Path) -> dict[str, str]:
    """支払カードの書き方と、Excel の科目コードの対応。例：{"カードA": "f"}"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return {normalize_label(k): normalize_key(v) or "" for k, v in data.items()}
    except (json.JSONDecodeError, AttributeError) as e:
        raise ImportProblem(f"{path} の書き方が正しくありません") from e


def _payers(
    conn: sqlite3.Connection, cards: Mapping[str, str], codes: Mapping[str, int]
) -> dict[str, int]:
    """{支払カードの書き方: 科目の番号}。対応表を、科目名の一致より優先する。"""
    payable = [a for a in list_accounts(conn) if a.category in ("asset", "liability")]
    allowed = {a.code for a in payable}
    if wrong := [v for v in cards.values() if codes.get(v) not in allowed]:
        raise ImportProblem(f"{CARDS} に、口座でもカードでもないコードがあります：{len(wrong)} 件")
    return {normalize_label(a.name): a.code for a in payable} | {
        label: codes[key] for label, key in cards.items()
    }


def _sheet(values: Any, name: str) -> Any:
    if name not in values.sheetnames:
        raise ImportProblem(f"「{name}」シートが見つかりません")
    return values[name]


def _save(where: str, save: Any) -> None:
    try:
        save()
    except ValueError as e:
        # 元のメッセージには名称が入ることがあるので、位置だけを示す
        raise ImportProblem(f"{where}：登録できませんでした。科目が使用中か、重複や空欄がないか確かめてください") from e


def _rows(numbers: list[int]) -> str:
    return "、".join(f"{n} 行目" for n in numbers)
