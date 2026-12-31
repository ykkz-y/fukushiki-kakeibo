"""口座の残高推移（元帳）と、摘要の候補。"""

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class LedgerRow:
    slip_date: str
    note: str
    increase: int
    decrease: int
    balance: int


# SUM(...) OVER (...) はウィンドウ関数。行をまとめずに「ここまでの合計」を各行に付ける。
# 摘要のない行（組の 2 行目など）には、同じ伝票で最初に見つかる摘要を使う。
_LEDGER = """
SELECT p.slip_date,
       coalesce(nullif(p.debit_note, ''), nullif(p.credit_note, ''),
                (SELECT coalesce(nullif(l.debit_note, ''), l.credit_note)
                 FROM slip_line l
                 WHERE l.slip_id = p.slip_id AND (l.debit_note <> '' OR l.credit_note <> '')
                 ORDER BY l.line_no LIMIT 1),
                '') AS note,
       p.debit, p.credit,
       sum(p.debit - p.credit) OVER (
           ORDER BY p.slip_date, p.slip_id, p.line_id, p.credit
           ROWS UNBOUNDED PRECEDING) AS running
FROM v_posting p
WHERE p.code = ? AND p.yymm = ? AND p.kind = 'normal'
ORDER BY p.slip_date, p.slip_id, p.line_id, p.credit
"""


def account_ledger(
    conn: sqlite3.Connection, code: int, category: str, yymm: str, opening: int
) -> list[LedgerRow]:
    """資産か負債の科目について、当月の動きと、そのつどの残高を返す。"""
    is_asset = category == "asset"
    return [
        LedgerRow(
            r["slip_date"],
            r["note"],
            r["debit"] if is_asset else r["credit"],
            r["credit"] if is_asset else r["debit"],
            opening + (r["running"] if is_asset else -r["running"]),
        )
        for r in conn.execute(_LEDGER, (code, yymm))
    ]


@dataclass(frozen=True)
class NoteSuggestion:
    side: str  # 'debit' なら借方摘要、'credit' なら貸方摘要の候補
    note: str
    debit_code: int | None
    credit_code: int | None


# 同じ摘要でも科目の組み合わせが違えば別の候補にし、新しく使った順に並べる。
_SUGGESTIONS = """
WITH used AS (
    SELECT 'debit' AS side, l.debit_note AS note, l.debit_code, l.credit_code,
           s.slip_date, s.id AS slip_id, l.line_no
    FROM slip_line l JOIN slip s ON s.id = l.slip_id
    WHERE s.kind = 'normal' AND s.payslip_id IS NULL AND l.debit_note <> ''
    UNION ALL
    SELECT 'credit', l.credit_note, l.debit_code, l.credit_code, s.slip_date, s.id, l.line_no
    FROM slip_line l JOIN slip s ON s.id = l.slip_id
    WHERE s.kind = 'normal' AND s.payslip_id IS NULL AND l.credit_note <> ''
), ranked AS (
    SELECT *, row_number() OVER (
        PARTITION BY side, note, debit_code, credit_code
        ORDER BY slip_date DESC, slip_id DESC, line_no) AS n
    FROM used
)
SELECT side, note, debit_code, credit_code FROM ranked
WHERE n = 1
ORDER BY slip_date DESC, slip_id DESC, line_no
"""


def note_suggestions(conn: sqlite3.Connection) -> list[NoteSuggestion]:
    return [NoteSuggestion(**dict(r)) for r in conn.execute(_SUGGESTIONS)]
