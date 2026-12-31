"""給与明細。手取りから、給与の伝票も作る。"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from kakeibo.accounts import SALARY_INCOME
from kakeibo.db import transaction
from kakeibo.slips import Line, create_slip, rewrite_slip


SECTIONS = {
    "taxable": "課税支給", "nontaxable": "非課税支給", "deduction": "控除", "tax": "税金等",
    "reference": "参考",  # どの合計にも入れない
}
BASE_PAY = 101  # 給料。賞与の明細では「賞与」と表示する（seed_payslip_items.sql の番号）
CORPORATE_DC = 501  # 企業型DC。一覧に出す（同上）
TOTALS = (
    "taxable_total", "nontaxable_total", "gross_total", "deduction_total", "tax_total", "net_pay",
)
KIND_NAMES = {"salary": "給与", "bonus": "賞与"}


@dataclass(frozen=True)
class PayslipItem:
    id: int
    section: str
    name: str
    sign: int  # 区分の合計に足すなら 1、引くなら -1
    sort_order: int
    is_active: bool


@dataclass(frozen=True)
class Payslip:
    id: int
    yymm: str
    kind: str
    pay_date: str
    deposit_code: int | None  # 入金先。給与の伝票が持っている。伝票がなければ None
    items: dict[int, int]  # {項目の id: 金額}。0 円の項目は入らない
    totals: dict[str, int]


def list_items(conn: sqlite3.Connection) -> list[PayslipItem]:
    """明細に並べる順に返す。"""
    rows = conn.execute(
        "SELECT id, section, name, sign, sort_order, is_active FROM payslip_item "
        "ORDER BY sort_order, id"
    )
    items = [PayslipItem(**{**dict(r), "is_active": bool(r["is_active"])}) for r in rows]
    order = list(SECTIONS)
    return sorted(items, key=lambda i: order.index(i.section))


def add_item(
    conn: sqlite3.Connection, section: str, name: str, sign: int = 1, is_active: bool = True
) -> int:
    """項目を区分の最後に追加し、id を返す。"""
    if section not in SECTIONS:
        raise ValueError("区分を選んでください")
    name = _check_item_name(conn, None, section, name)
    row = conn.execute(
        """
        INSERT INTO payslip_item (section, name, sign, sort_order, is_active)
        SELECT :section, :name, :sign, coalesce(max(sort_order), 0) + 10, :is_active
        FROM payslip_item WHERE section = :section
        RETURNING id
        """,
        {"section": section, "name": name, "sign": sign, "is_active": int(is_active)},
    ).fetchone()
    return int(row["id"])


def update_item(
    conn: sqlite3.Connection, item_id: int, name: str, sort_order: int, is_active: bool
) -> None:
    """名称などを変える。区分と足し引きは、過去の手取りが変わってしまうので変えられない。"""
    item = next((i for i in list_items(conn) if i.id == item_id), None)
    if item is None:
        raise ValueError("この項目はすでに削除されています")
    name = _check_item_name(conn, item_id, item.section, name)
    conn.execute(
        "UPDATE payslip_item SET name = ?, sort_order = ?, is_active = ? WHERE id = ?",
        (name, sort_order, int(is_active), item_id),
    )


def delete_item(conn: sqlite3.Connection, item_id: int) -> None:
    """登録を間違えた項目を消す。明細で使った項目は消せない。"""
    if item_id == BASE_PAY:
        raise ValueError("この項目は賞与の明細でも使うため、削除できません")
    if item_id == CORPORATE_DC:
        raise ValueError("この項目は一覧でも使うため、削除できません")
    if conn.execute(
        "SELECT 1 FROM payslip_amount WHERE item_id = ?", (item_id,)
    ).fetchone():
        raise ValueError("明細で使っている項目は削除できません。「使用中」を外してください")
    conn.execute("DELETE FROM payslip_item WHERE id = ?", (item_id,))


def _check_item_name(
    conn: sqlite3.Connection, item_id: int | None, section: str, name: str
) -> str:
    name = name.strip()
    if not name:
        raise ValueError("項目名を入力してください")
    if any(i.name == name and i.section == section and i.id != item_id for i in list_items(conn)):
        raise ValueError(f"「{name}」という項目は、{SECTIONS[section]}にすでにあります")
    return name


def list_payslips(conn: sqlite3.Connection, yymm: str | None = None) -> list[Payslip]:
    """古い順に返す。yymm を省くと全部の月を返す。"""
    rows = conn.execute(
        """
        SELECT p.*, max(CASE WHEN a.category = 'asset' THEN a.code END) AS deposit
        FROM v_payslip p
        LEFT JOIN slip s ON s.payslip_id = p.id
        LEFT JOIN slip_line l ON l.slip_id = s.id
        LEFT JOIN account a ON a.code IN (l.debit_code, l.credit_code)
        WHERE :yymm IS NULL OR p.yymm = :yymm
        GROUP BY p.id
        ORDER BY p.yymm, p.pay_date, p.id
        """,
        {"yymm": yymm},
    )
    items: dict[int, dict[int, int]] = {}
    for a in conn.execute("SELECT payslip_id, item_id, amount FROM payslip_amount"):
        items.setdefault(a["payslip_id"], {})[a["item_id"]] = a["amount"]
    return [
        Payslip(
            r["id"], r["yymm"], r["kind"], r["pay_date"], r["deposit"],
            items.get(r["id"], {}), {c: r[c] for c in TOTALS},
        )
        for r in rows
    ]


def save_payslip(
    conn: sqlite3.Connection,
    yymm: str,
    kind: str,
    pay_date: str,
    items: Mapping[int, int],
    deposit_code: int,
) -> int:
    """その月の給与か賞与の明細を保存し、伝票の金額と日付も合わせる。id を返す。

    1 つの月に、給与と賞与は 1 件ずつ。すでにあれば置き換える。
    """
    account = conn.execute(
        "SELECT category FROM account WHERE code = ?", (deposit_code,)
    ).fetchone()
    if account is None or account["category"] != "asset":
        raise ValueError("入金先の口座を選んでください")

    with transaction(conn):
        payslip_id, net_pay = write_payslip(conn, yymm, kind, pay_date, items)
        _sync_slip(conn, payslip_id, yymm, kind, pay_date, net_pay, deposit_code)
    return payslip_id


def write_payslip(
    conn: sqlite3.Connection, yymm: str, kind: str, pay_date: str, items: Mapping[int, int]
) -> tuple[int, int]:
    """明細だけを保存し、(id, 手取り) を返す。伝票は呼び出し側で用意する。

    画面からの保存は save_payslip を使う。これを直接使うのは、給与の仕訳が
    すでにあるデータを取り込むときだけ。
    """
    if unknown := set(items) - {i.id for i in list_items(conn)}:
        raise ValueError(f"知らない項目があります: {sorted(unknown)}")
    with transaction(conn):
        # ON CONFLICT … DO UPDATE は、同じ月・種別の行があれば更新に切り替える書き方。
        # REPLACE と違って行を消さないので、伝票とのつながりが切れない。
        payslip_id = conn.execute(
            """
            INSERT INTO payslip (yymm, kind, pay_date) VALUES (?, ?, ?)
            ON CONFLICT (yymm, kind) DO UPDATE SET pay_date = excluded.pay_date
            RETURNING id
            """,
            (yymm, kind, pay_date),
        ).fetchone()["id"]
        conn.execute("DELETE FROM payslip_amount WHERE payslip_id = ?", (payslip_id,))
        conn.executemany(
            "INSERT INTO payslip_amount (payslip_id, item_id, amount) VALUES (?, ?, ?)",
            [(payslip_id, item_id, amount) for item_id, amount in items.items() if amount],
        )
        net_pay = conn.execute(
            "SELECT net_pay FROM v_payslip WHERE id = ?", (payslip_id,)
        ).fetchone()["net_pay"]
    return int(payslip_id), int(net_pay)


def delete_payslip(conn: sqlite3.Connection, payslip_id: int) -> None:
    """明細と、そこから作った伝票を消す。"""
    with transaction(conn):
        conn.execute("DELETE FROM slip WHERE payslip_id = ?", (payslip_id,))
        cur = conn.execute("DELETE FROM payslip WHERE id = ?", (payslip_id,))
        if cur.rowcount == 0:
            raise ValueError("この明細はすでに削除されています")


def has_duplicate_slip(conn: sqlite3.Connection, payslip_id: int) -> bool:
    """同じ月に、手取りと同額の入金が手入力でも記帳されていれば True。"""
    return conn.execute(
        """
        SELECT 1 FROM v_payslip p
        JOIN slip s ON s.yymm = p.yymm AND s.payslip_id IS NULL AND s.kind = 'normal'
        JOIN slip_line l ON l.slip_id = s.id
        WHERE p.id = ? AND p.net_pay <> 0 AND l.debit_amount = p.net_pay
          AND l.credit_code IN (SELECT code FROM account WHERE category = 'income')
        """,
        (payslip_id,),
    ).fetchone() is not None


def _sync_slip(
    conn: sqlite3.Connection, payslip_id: int, yymm: str, kind: str, pay_date: str,
    net_pay: int, deposit_code: int,
) -> None:
    note = KIND_NAMES[kind]
    if net_pay >= 0:
        line = Line(deposit_code, note, net_pay, net_pay, "", SALARY_INCOME)
    else:  # 戻入などで手取りがマイナスなら、逆仕訳にする
        line = Line(SALARY_INCOME, note, -net_pay, -net_pay, "", deposit_code)
    slip = conn.execute("SELECT id FROM slip WHERE payslip_id = ?", (payslip_id,)).fetchone()
    if slip is None:
        create_slip(conn, yymm, pay_date, [line], payslip_id=payslip_id)
    else:
        rewrite_slip(conn, slip["id"], pay_date, [line])
