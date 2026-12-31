"""科目。"""

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

# 集計の規則に出てくる科目の番号（seed_accounts.sql で振ったもの）。
# 名称と入力キーは利用者が変えるので、規則は必ず番号で判断する。
LIVING = 101  # 生活費
BUSINESS = 102  # 経費含定期
TRANSPORT = 103  # 交通費
VALUATION = 203  # 有価証券評価益
INVESTMENT_CODES = (306, 307)  # 証券投信（元本）と投信含み益
CARRYOVER = 501  # 繰越
SALARY_INCOME = 202  # その他利益。給与の伝票の貸方に使う

# 区分に科目が 1 つもないときの、最初の（番号, 表示順）
FIRST_NUMBERS = {
    "expense": (101, 10), "income": (201, 110), "asset": (301, 210), "liability": (401, 410),
}


@dataclass(frozen=True)
class Account:
    code: int
    input_key: str | None
    name: str
    category: str
    sort_order: int
    is_active: bool


def list_accounts(conn: sqlite3.Connection, active_only: bool = False) -> list[Account]:
    rows = conn.execute(
        """
        SELECT code, input_key, name, category, sort_order, is_active
        FROM account
        WHERE is_active = 1 OR NOT :active_only
        ORDER BY sort_order, code
        """,
        {"active_only": active_only},
    )
    return [Account(**{**dict(r), "is_active": bool(r["is_active"])}) for r in rows]


def add_account(
    conn: sqlite3.Connection, name: str, category: str, input_key: str | None = None
) -> int:
    """科目を区分の最後に追加し、振った番号を返す。"""
    name, input_key = _check(conn, None, name, input_key)
    first_code, first_order = FIRST_NUMBERS[category]
    # 番号は区分の最大 + 1。別の区分とぶつかるなら全体の最大 + 1 にする。
    # 1 つの SQL で行うので、番号を調べてから追加するまでの間に割り込まれない。
    row = conn.execute(
        """
        INSERT INTO account (code, input_key, name, category, sort_order)
        SELECT CASE WHEN EXISTS (SELECT 1 FROM account WHERE code = t.next_code)
                    THEN (SELECT max(code) + 1 FROM account)
                    ELSE t.next_code END,
               :input_key, :name, :category, t.next_order
        FROM (SELECT coalesce(max(code) + 1, :first_code) AS next_code,
                     coalesce(max(sort_order) + 1, :first_order) AS next_order
              FROM account WHERE category = :category) t
        RETURNING code
        """,
        {
            "input_key": input_key, "name": name, "category": category,
            "first_code": first_code, "first_order": first_order,
        },
    ).fetchone()
    return int(row["code"])


def update_account(
    conn: sqlite3.Connection,
    code: int,
    name: str,
    input_key: str | None,
    sort_order: int,
    is_active: bool,
) -> None:
    """名称などを変える。番号と区分は、過去の集計が変わってしまうので変えられない。

    使用を停止しても、過去の仕訳と残高は残る。
    """
    name, input_key = _check(conn, code, name, input_key)
    if not is_active:
        # 停止した科目が、ひな形などから使われ続けるのを防ぐ
        used = conn.execute(
            """
            SELECT '定型仕訳' AS place FROM recurring_entry
            WHERE is_active = 1 AND :code IN (debit_code, credit_code)
            UNION ALL
            SELECT '通勤経路' FROM commute_route
            WHERE is_active = 1 AND :code IN (ic_code, card_code)
            UNION ALL
            SELECT 'サブスク' FROM subscription WHERE status <> 'ended' AND card_code = :code
            """,
            {"code": code},
        ).fetchone()
        if used:
            raise ValueError(
                f"「{name}」は{used['place']}で使っています。先に{used['place']}を直してください"
            )
    cur = conn.execute(
        """
        UPDATE account SET name = ?, input_key = ?, sort_order = ?, is_active = ?
        WHERE code = ?
        """,
        (name, input_key, sort_order, int(is_active), code),
    )
    if cur.rowcount == 0:
        raise ValueError("科目が見つかりません")


def _check(
    conn: sqlite3.Connection, code: int | None, name: str, input_key: str | None
) -> tuple[str, str | None]:
    """名称と入力キーを整え、使えないものなら理由を示す。"""
    name = name.strip()
    key = unicodedata.normalize("NFKC", input_key or "").strip().lower() or None
    if not name:
        raise ValueError("科目名を入力してください")
    if key is not None and not re.fullmatch(r"[a-z0-9]{1,8}", key):
        raise ValueError("入力キーは、半角の英数字 8 文字までにしてください")
    for other in list_accounts(conn):
        if other.code == code:
            continue
        if other.name == name:
            raise ValueError(f"「{name}」という科目はすでにあります")
        if key is not None and other.input_key == key:
            raise ValueError(f"入力キー「{key}」は「{other.name}」で使っています")
    return name, key
