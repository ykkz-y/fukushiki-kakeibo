"""読み取った内容から DB を作り、Excel の集計表と突き合わせる。"""

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from excel_migration.baseline import Baseline
from excel_migration.grouping import Decision, group_rows
from excel_migration.workbook import ImportProblem, MonthSheet, Row, SheetPayslip
from kakeibo.accounts import list_accounts
from kakeibo.db import transaction
from kakeibo.months import create_first_month, list_months, next_yymm
from kakeibo.payslips import add_item, list_items, write_payslip
from kakeibo.slips import Line, create_slip
from kakeibo.summary import MonthSummary, summarize_months

# 画面で決めたもので、Excel にはない。取り込み直しても消えないよう、今の DB から引き継ぐ
KEPT_TABLES = ("account", "payslip_item")
RECENT_PAYSLIPS = 12  # 取り込みで増えた項目は、これより前にしか出てこなければ使用停止にする


@dataclass
class Loaded:
    slips: list[tuple[int, str, tuple[int, ...]]] = field(default_factory=list)  # id, シート, 行
    unresolved: list[Row] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # 残っていれば保存しない
    notices: list[str] = field(default_factory=list)  # 知らせるだけ
    payslips: int = 0
    drafts: list[tuple[int, str, int]] = field(default_factory=list)  # 仮の伝票の id, シート, 行
    masters: dict[str, int] = field(default_factory=dict)  # {定型仕訳など: 件数}


@dataclass(frozen=True)
class Difference:
    yymm: str
    item: str
    excel: int
    system: int


def account_codes(conn: sqlite3.Connection, baseline: Baseline) -> dict[str, int]:
    """{Excel のコード: 科目の番号}。

    DB の入力キーは画面で変えられるので、初期データと対応表のコードを使う。
    利用者があとから追加した科目だけは、入力キーで対応させる。
    """
    initial = baseline.account_codes()
    known = set(initial.values())
    added = {
        a.input_key: a.code for a in list_accounts(conn) if a.input_key and a.code not in known
    }
    return {**added, **initial}


def copy_masters(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    """科目の設定と給与明細の項目を写す。target は作ったばかりの DB。"""
    with transaction(target):
        # 入力キーを入れ替えている場合に、写す途中で重複しないようにする
        target.execute("UPDATE account SET input_key = NULL")
        # 画面で消した初期の項目が、写した後に復活しないようにする
        target.execute("DELETE FROM payslip_item")
        for table in KEPT_TABLES:
            rows = source.execute(f"SELECT * FROM {table}").fetchall()
            if not rows:
                continue
            columns = rows[0].keys()
            marks = ", ".join("?" for _ in columns)
            updates = ", ".join(f"{c} = excluded.{c}" for c in columns[1:])
            target.executemany(
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks}) "
                f"ON CONFLICT ({columns[0]}) DO UPDATE SET {updates}",
                [tuple(r) for r in rows],
            )


def load(
    conn: sqlite3.Connection, months: Sequence[MonthSheet], baseline: Baseline,
    decisions: Sequence[Decision] = (),
) -> Loaded:
    """全部の月を 1 つのトランザクションで入れる。"""
    codes = account_codes(conn, baseline)
    result = Loaded()
    check_keys(months, codes)
    if stray := {d.sheet for d in decisions} - {m.yymm for m in months}:
        raise ImportProblem(f"決めた組のシートが見つかりません {sorted(stray)}")
    with transaction(conn):
        items = _payslip_items(conn, months, baseline, result)
        for i, month in enumerate(months):
            if i == 0:
                create_first_month(
                    conn, month.yymm, {codes[k]: v for k, v in month.opening.items()}
                )
            else:
                _add_empty_month(conn, month.yymm)
            _load_month(
                conn, month, [d for d in decisions if d.sheet == month.yymm], codes, items, result
            )
    return result


def _add_empty_month(conn: sqlite3.Connection, yymm: str) -> None:
    """定型仕訳を入れずに翌月を作る。

    過去の月には、その月の定型仕訳が普通の仕訳としてすでにあり、
    create_next_month を使うと二重になる。
    """
    with transaction(conn):
        months = list_months(conn)
        if not months or yymm != next_yymm(months[-1]):
            raise ValueError(f"月 {yymm} は、最新月の翌月ではありません")
        conn.execute("INSERT INTO month (yymm) VALUES (?)", (yymm,))


def _payslip_items(
    conn: sqlite3.Connection, months: Sequence[MonthSheet], baseline: Baseline, result: Loaded
) -> dict[tuple[str, str], int]:
    """{(区分, 項目名): 項目の id}。Excel にあって DB にない項目は追加する。"""
    current = {i.id: i for i in list_items(conn)}
    found = {(i.section, i.name): i.id for i in current.values()}
    # 初期の項目は、画面で名前を変えていても同じものとして扱う
    found |= {key: item_id for key, item_id in baseline.item_ids().items() if item_id in current}

    payslips = [p for m in months for p in m.payslips]
    recent = {key for p in payslips[-RECENT_PAYSLIPS:] for key in p.items}
    added = 0
    for key in dict.fromkeys(key for p in payslips for key in p.items):
        if key not in found:
            found[key] = add_item(conn, *key, is_active=key in recent)
            added += 1
    if added:
        result.notices.append(
            f"給与明細の項目を {added} 個追加しました。名前はマスタの画面で確かめてください"
        )
    return found


def check_keys(months: Sequence[MonthSheet], codes: Mapping[str, int]) -> None:
    unknown: dict[str, list[str]] = {}
    for month in months:
        used = [(k, f"{month.yymm} 繰越") for k in month.opening]
        for row in month.rows:
            used += [
                (k, f"{row.sheet}!{row.no}") for k in (row.debit_key, row.credit_key) if k
            ]
        for key, where in used:
            if key not in codes:
                unknown.setdefault(key, []).append(where)
    if unknown:
        raise ImportProblem("知らない科目コードがあります：" + "、".join(
            f"「{k}」{len(v)} か所（{v[0]} など）" for k, v in sorted(unknown.items())
        ))


def _load_month(
    conn: sqlite3.Connection, month: MonthSheet, decisions: Sequence[Decision],
    codes: Mapping[str, int], items: Mapping[tuple[str, str], int], result: Loaded,
) -> None:
    grouping = group_rows(month.rows, decisions)
    result.unresolved += grouping.unresolved
    group_of = {r.no: g for g in grouping.groups for r in g}

    linked: dict[int, int] = {}  # {仕訳の行: 給与明細の id}
    for payslip, kind in _payslip_kinds(month, result):
        group = group_of.get(payslip.row_no or 0)
        if group is None or len(group) > 1 or group[0].debit_amount != payslip.net_pay:
            result.problems.append(f"{month.yymm}：給与明細と、金額の合う 1 行の仕訳を対応付けられません")
            continue
        payslip_id, net_pay = write_payslip(
            conn, month.yymm, kind, group[0].date,
            {items[key]: amount for key, amount in payslip.items.items()},
        )
        if net_pay != payslip.net_pay:
            result.problems.append(f"{month.yymm}：給与の各項目から計算した手取りが、Excel と違います")
        linked[group[0].no] = payslip_id
        result.payslips += 1

    def line(r: Row) -> Line:
        return Line(
            codes[r.debit_key] if r.debit_key else None, r.debit_note, r.debit_amount,
            r.credit_amount, r.credit_note, codes[r.credit_key] if r.credit_key else None,
        )

    for row in grouping.drafts:
        slip_id = create_slip(conn, month.yymm, row.date, [line(row)], confirm=False)
        result.drafts.append((slip_id, month.yymm, row.no))
    for group in grouping.groups:
        lines = [line(r) for r in group]
        slip_id = create_slip(
            conn, month.yymm, group[0].date, lines, payslip_id=linked.get(group[0].no)
        )
        result.slips.append((slip_id, month.yymm, tuple(r.no for r in group)))


def _payslip_kinds(month: MonthSheet, result: Loaded) -> list[tuple[SheetPayslip, str]]:
    """DB の種別を決める。1 か月に給与が 2 件あれば、先に支給されたほうを賞与の枠に入れる。

    DB は 1 か月に給与と賞与を 1 件ずつしか持てない。勤務先が変わった月などは、2 つの会社の給与がある。
    合算すると、1 件の明細が 2 つの伝票に対応してしまい、手取りとの照合ができなくなる。
    """
    pairs = [(p, p.kind) for p in sorted(month.payslips, key=lambda p: p.row_no or 0)]
    if [k for _, k in pairs] == ["salary", "salary"]:
        result.notices.append(f"{month.yymm}：給与明細が 2 件あるので、先の 1 件を賞与の枠に入れました")
        return [(pairs[0][0], "bonus"), pairs[1]]
    if len({k for _, k in pairs}) < len(pairs):
        raise ImportProblem(f"{month.yymm}：同じ種別の給与明細が重なっています")
    return pairs


def compare(
    conn: sqlite3.Connection, months: Sequence[MonthSheet], baseline: Baseline
) -> list[Difference]:
    """総資産、科目ごとの差引、開始残高、毎月の検算を Excel と比べる。

    総資産だけでは、口座を取り違えても合計が同じになり、気づけない。
    """
    names = {code: key for key, code in account_codes(conn, baseline).items()}
    return [
        difference
        for sheet, summary in zip(months, summarize_months(conn), strict=True)
        for difference in compare_month(names, sheet, summary)
    ]


def compare_month(
    names: Mapping[int, str], sheet: MonthSheet, summary: MonthSummary
) -> list[Difference]:
    """names は {科目の番号: Excel のコード}。"""
    pairs = [("総資産", sheet.total_assets, summary.total_assets)]
    for row in summary.rows:
        if row.category == "carryover":
            continue
        key = names.get(row.code, str(row.code))  # Excel にない科目は 0 のはず
        # 集計表に科目がない時期は、残高も動きも 0 のはず
        pairs.append((f"科目 {key}", sheet.totals.get(key, 0), row.closing))
        if row.category in ("asset", "liability"):
            pairs.append((f"繰越 {key}", sheet.opening.get(key, 0), row.opening))
    pairs.append(("検算の差", 0, summary.check_difference))
    return [Difference(sheet.yymm, item, e, s) for item, e, s in pairs if e != s]
