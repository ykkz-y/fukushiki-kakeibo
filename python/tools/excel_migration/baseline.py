"""利用者ごとの科目と給与明細の項目の対応表。中身は個人の情報なので、手元のファイルから読む。

アプリの初期データにあるもの（費用や収益など）は書かない。Excel のコードは、
画面で変えられる入力キーとは別に、ここに書いたものを使う。
"""

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from excel_migration.workbook import ImportProblem, normalize_key
from kakeibo.accounts import list_accounts
from kakeibo.db import connect, init_db, transaction
from kakeibo.payslips import list_items

BASELINE = "科目の対応.json"


@dataclass(frozen=True)
class Baseline:
    accounts: tuple[tuple[int, str, str, str, int], ...]  # 番号, Excel のコード, 名称, 区分, 表示順
    payslip_items: tuple[tuple[int, str, str, int, int], ...]  # 番号, 区分, 名称, 足し引き, 表示順
    ic_key: str  # 通勤の IC の支払元。Excel のコードで書く
    card_key: str

    def add_to(self, conn: sqlite3.Connection) -> None:
        """作ったばかりの DB に、科目と項目を足す。"""
        with transaction(conn):
            conn.executemany(
                "INSERT INTO account (code, input_key, name, category, sort_order) "
                "VALUES (?, ?, ?, ?, ?)", self.accounts,
            )
            conn.executemany(
                "INSERT INTO payslip_item (id, section, name, sign, sort_order) "
                "VALUES (?, ?, ?, ?, ?)", self.payslip_items,
            )

    def account_codes(self) -> dict[str, int]:
        """{Excel のコード: 科目の番号}。"""
        conn = self._new_db()
        try:
            return {a.input_key: a.code for a in list_accounts(conn) if a.input_key}
        finally:
            conn.close()

    def item_ids(self) -> dict[tuple[str, str], int]:
        """{(区分, 項目名): 項目の id}。"""
        conn = self._new_db()
        try:
            return {(i.section, i.name): i.id for i in list_items(conn)}
        finally:
            conn.close()

    def check_source(self, conn: sqlite3.Connection) -> None:
        """科目を引き継ぐ DB と、番号が合っているか確かめる。

        一部だけある DB では、同じ番号が別の口座を指しているおそれがある。
        その場合、残高の突き合わせでは気づけない。
        """
        expected = {code: category for code, _, _, category, _ in self.accounts}
        found = {a.code: a.category for a in list_accounts(conn) if a.code in expected}
        if found and found != expected:
            raise ImportProblem(f"今の DB の科目の番号が、{BASELINE} と合いません")

    def _new_db(self) -> sqlite3.Connection:
        conn = connect(":memory:")
        init_db(conn)
        self.add_to(conn)
        return conn


def read_baseline(path: Path) -> Baseline:
    if not path.exists():
        raise ImportProblem(f"{path} がありません。書き方は README.md を見てください")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        baseline = Baseline(
            tuple((a["code"], _key(a["key"]), a["name"], a["category"], a["sort_order"])
                  for a in data["accounts"]),
            tuple((i["id"], i["section"], i["name"], i["sign"], i["sort_order"])
                  for i in data["payslip_items"]),
            _key(data["commute"]["ic"]), _key(data["commute"]["card"]),
        )
        codes = baseline.account_codes()  # 番号やコードの重複は、ここで見つかる
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, sqlite3.Error) as e:
        raise ImportProblem(f"{path} の書き方が正しくありません") from e
    if not {baseline.ic_key, baseline.card_key} <= codes.keys():
        raise ImportProblem(f"{path} の commute に、accounts にないコードがあります")
    return baseline


def _key(value: Any) -> str:
    key = normalize_key(value)
    if key is None:
        raise ValueError("コードが空です")
    return key
