"""コマンドの処理。使い方は README.md にある。

付けなければ確認だけ、--apply を付けると今の DB と入れ替える。
Excel が正なので、差分を足すのではなく、毎回最初から作り直す。
画面には件数と位置だけを出し、金額や摘要を含む一覧はファイルに書く。
"""

import argparse
import csv
import hashlib
import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from excel_migration.baseline import BASELINE, Baseline, read_baseline
from excel_migration.check import (
    KNOWN,
    OverviewCheck,
    compare_next_month,
    compare_overview,
    read_known,
)
from excel_migration.grouping import Decision
from excel_migration.load import Difference, Loaded, compare, copy_masters, load
from excel_migration.masters import CARDS, load_masters, read_cards
from excel_migration.workbook import Book, ImportProblem, MonthSheet, read_workbook
from kakeibo.__main__ import default_db_path
from kakeibo.backup import backup_dir, restore_backup
from kakeibo.db import connect, init_db, migrate, prepare_database

DECISIONS = "組の決定.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="excel_migration", description="Excel の家計簿からアプリの DB を作る")
    parser.add_argument("excel", type=Path, help="家計簿の .xlsm")
    parser.add_argument("--db", type=Path, default=default_db_path(), help="入れ替える DB")
    parser.add_argument(
        "--until", default=f"{datetime.now():%y%m}", help="取り込む最後の月（初期値は今月）"
    )
    parser.add_argument("--apply", action="store_true", help="確認だけでなく、DB を入れ替える")
    parser.add_argument(
        "--fresh", action="store_true",
        help="今の DB の科目名と給与明細の項目を引き継がない",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.excel, args.db, args.until, apply=args.apply, fresh=args.fresh)
    except (ImportProblem, ValueError, OSError, RuntimeError, sqlite3.Error) as e:
        print(f"取り込めませんでした：{e}")
        return 1


def run(excel: Path, db: Path, until: str, *, apply: bool, fresh: bool) -> int:
    folder = db.parent / "import"
    base = stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    n = 2
    while (folder / stamp).exists():
        stamp, n = f"{base}-{n}", n + 1
    report = folder / stamp
    content = excel.read_bytes()
    source = {
        "file": excel.name,
        "modified": datetime.fromtimestamp(excel.stat().st_mtime).isoformat(" ", "seconds"),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    baseline = read_baseline(folder / BASELINE)
    book = read_workbook(content, until)
    months = book.months
    cards = read_cards(folder / CARDS)
    known = read_known(folder / KNOWN)
    decisions = _read_decisions(folder / DECISIONS, until)

    conn = connect(":memory:")
    try:
        init_db(conn)
        baseline.add_to(conn)
        if not fresh and db.exists():
            _copy_masters_from(db, conn, baseline)
        loaded = load(conn, months, baseline, decisions)
        load_masters(conn, book, cards, baseline, loaded)
        # 組が決まらない行は入っていないので、差が出るのが当然。先に組を決めてもらう
        differences = [] if loaded.unresolved else compare(conn, months, baseline)
        report.mkdir(parents=True)
        _write_reports(report, source, months, loaded, differences)
        _print_result(source, months, loaded, differences)
        if loaded.unresolved or loaded.problems or differences:
            print(f"一覧の保存先：{report}\n問題が残っているので、DB は入れ替えていません。")
            return 1
        _cross_check(conn, book, baseline, known, report)
        print(f"一覧の保存先：{report}")
        if not apply:
            print("確認だけです。入れ替えるには --apply を付けてください。")
            return 0
        _replace_db(conn, db, stamp)
    finally:
        conn.close()
    print(f"入れ替えました：{db}\n元の DB は、バックアップ画面の before-restore から戻せます。")
    return 0


def _replace_db(conn: sqlite3.Connection, db: Path, stamp: str) -> None:
    """新しい DB をバックアップの 1 つとして置き、復元と同じ手順で入れ替える。

    壊れていないかの確認と、今の DB の写しの作成を、復元の処理に任せられる。
    """
    prepare_database(db)
    name = f"import-{stamp}.db"
    backup_dir(db).mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(backup_dir(db) / name)
    try:
        conn.backup(target)
    finally:
        target.close()
    restore_backup(db, name)


def _copy_masters_from(db: Path, conn: sqlite3.Connection, baseline: Baseline) -> None:
    """確認だけのときに手元の DB を変えないよう、メモリに写し、写しを今の版に直してから読む。"""
    source, copy = connect(db), connect(":memory:")
    try:
        source.backup(copy)
        migrate(copy)
        baseline.check_source(copy)
        copy_masters(copy, conn)
    finally:
        copy.close()
        source.close()


def _cross_check(
    conn: sqlite3.Connection, book: Book, baseline: Baseline,
    known: set[tuple[str, str]], report: Path,
) -> None:
    """翌月のシートと「一覧」との照合。差があっても知らせるだけで、入れ替えは止めない。"""
    latest = book.latest.yymm
    result = compare_next_month(conn, book.latest, baseline)
    if result is None:
        print("翌月の照合：取り込んだ月の翌月のシートがないので、していません")
    else:
        extra, differences = result
        note = f"（先に入れてある {extra} 行を除く）" if extra else ""
        if differences:
            places = "、".join(d.item for d in differences[:20])
            print(f"翌月の照合：{latest} を作ると、Excel と {len(differences)} 件違います{note}（{places}）")
            _write_csv(report / "翌月の差.csv", ("月", "項目", "Excel", "システム"), (
                (d.yymm, d.item, d.excel, d.system) for d in differences
            ))
        else:
            print(f"翌月の照合：{latest} を作ると、総資産、科目ごとの差引、繰越が Excel と一致します{note}")
    overview = compare_overview(conn, book.values, baseline, known)
    if overview is None:
        print("「一覧」の照合：表の見出しか月の列が見つからないので、していません")
    else:
        _print_overview(overview, report)


def _print_overview(check: OverviewCheck, report: Path) -> None:
    if check.differences:
        places = "、".join(f"{yymm} {item}" for yymm, item, _, _ in check.differences[:20])
        print(f"「一覧」の照合：{check.months} か月のうち {len(check.differences)} 件違います（{places}）")
    else:
        print(f"「一覧」の照合：{check.months} か月で一致しました（調査済みの差 {len(check.known)} 件を除く）")
    if check.missing_items:
        print(f"「一覧」に見出しが見つからず、照合していない列：{'、'.join(check.missing_items)}")
    if check.missing_months:
        print(f"「一覧」に見つからない月：{'、'.join(check.missing_months)}")
    _write_csv(report / "一覧の差.csv", ("月", "項目", "Excel", "システム", "調査済み"), (
        (*row, mark)
        for rows, mark in ((check.differences, ""), (check.known, "はい")) for row in rows
    ))
    (report / "一覧の見出し.txt").write_text("\n".join(check.headings), encoding="utf-8")


def _read_decisions(path: Path, until: str) -> list[Decision]:
    """利用者が決めた組。例：[{"sheet": "2604", "rows": [30, 32], "date_row": 30}]"""
    if not path.exists():
        return []
    try:
        return [
            Decision(d["sheet"], tuple(d["rows"]), d["date_row"])
            for d in json.loads(path.read_text(encoding="utf-8-sig"))
            if d["sheet"] <= until
        ]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ImportProblem(f"{path} の書き方が正しくありません") from e


def _write_reports(
    folder: Path, source: dict[str, str], months: Sequence[MonthSheet],
    loaded: Loaded, differences: Sequence[Difference],
) -> None:
    record = {
        **source, "months": [months[0].yymm, months[-1].yymm], "slips": len(loaded.slips),
        "drafts": len(loaded.drafts), "masters": loaded.masters,
        "payslips": loaded.payslips, "problems": loaded.problems, "notices": loaded.notices,
    }
    (folder / "記録.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _write_csv(folder / "伝票とExcelの対応.csv", ("伝票id", "シート", "行"), (
        (i, sheet, " ".join(map(str, rows)))
        for i, sheet, rows in [*loaded.slips, *((i, s, (no,)) for i, s, no in loaded.drafts)]
    ))
    if loaded.unresolved:
        _write_csv(
            folder / "組が決まらない行.csv",
            ("シート", "行", "日付", "借方", "摘要", "借方金額", "貸方金額", "貸方摘要", "貸方"),
            (
                (r.sheet, r.no, r.date, r.debit_key, r.debit_note, r.debit_amount,
                 r.credit_amount, r.credit_note, r.credit_key)
                for r in loaded.unresolved
            ),
        )
    if differences:
        _write_csv(folder / "突き合わせの差.csv", ("月", "項目", "Excel", "システム"), (
            (d.yymm, d.item, d.excel, d.system) for d in differences
        ))


def _write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    # utf-8-sig は、Excel で開いても文字化けしない形式
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def _print_result(
    source: dict[str, str], months: Sequence[MonthSheet], loaded: Loaded,
    differences: Sequence[Difference],
) -> None:
    several = sum(len(rows) > 1 for _, _, rows in loaded.slips)
    print(f"Excel の保存日時：{source['modified']}")
    print(f"月：{months[0].yymm}〜{months[-1].yymm}（{len(months)} か月）")
    print(f"伝票：{len(loaded.slips)} 件（うち複数行 {several} 件）、給与明細：{loaded.payslips} 件")
    if loaded.drafts:
        places = "、".join(f"{sheet}!{no}" for _, sheet, no in loaded.drafts)
        print(f"仮の伝票（金額が空の行）：{len(loaded.drafts)} 件（{places}）")
    print("、".join(f"{name}：{count} 件" for name, count in loaded.masters.items()))
    print("  ※ 画面で登録・変更した定型仕訳、サブスク、通勤経路は、Excel の内容に置き換わります")
    ignored = [f"{m.yymm}!{no}" for m in months for no in m.ignored_rows]
    if ignored:
        print(f"無視した行（科目も日付もない）：{'、'.join(ignored)}")
    for notice in loaded.notices:
        print(f"お知らせ：{notice}")
    for problem in loaded.problems:
        print(f"問題：{problem}")
    if loaded.unresolved:
        places = "、".join(f"{r.sheet}!{r.no}" for r in loaded.unresolved)
        print(f"組が決まらない行：{len(loaded.unresolved)} 行（{places}）")
    elif differences:
        places = "、".join(f"{d.yymm} {d.item}" for d in differences[:20])
        print(f"突き合わせの差：{len(differences)} 件（{places}）")
    else:
        print("突き合わせ：総資産、科目ごとの差引、繰越が、全部の月で Excel と一致しました")

