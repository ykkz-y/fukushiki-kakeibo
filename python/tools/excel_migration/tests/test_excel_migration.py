"""移行ツール。架空の .xlsx をその場で作って試す。"""

import json
import re
import subprocess
import sys
import zipfile
from datetime import date
from pathlib import Path

import pytest
from conftest import C, add_test_accounts, prepare_test_database
from openpyxl import Workbook

from excel_migration.baseline import BASELINE
from excel_migration.cli import main
from excel_migration.grouping import Decision, group_rows
from excel_migration.workbook import ImportProblem, Row, normalize_key, read_workbook
from kakeibo.accounts import add_account, list_accounts, update_account
from kakeibo.backup import list_backups
from kakeibo.commute import list_routes
from kakeibo.db import connect, init_db, prepare_database
from kakeibo.months import create_next_month, list_months
from kakeibo.payslips import delete_item, list_items, list_payslips, update_item
from kakeibo.recurring import list_recurring
from kakeibo.slips import list_slips
from kakeibo.subscriptions import list_subscriptions
from kakeibo.summary import summarize_months

NEW_PAY = [("課税支給", None), ("給料", 300_000), ("合計", 300_000), ("非課税支給", None),
           ("通勤手当", 10_000), ("合計", 10_000), ("当月支給計 ", 310_000), ("企業型DC", 5_000)]
OLD_PAY = [("課税支給", None), ("本給", 200_000), ("深夜", 1_000), ("テレワーク", 2_000),
           ("合計", 203_000), ("非課税支給", None), ("通勤交通費", 6_000), ("資格補助", 500)]


def taxes(net, *extra):
    return [("控除", None), ("その他", 0), ("税金等", None), ("健康保険", 10_000),
            ("当月控除計", 10_000), *extra, ("手取り", net)]


SUBSCRIPTIONS = [
    ["サービス", "状態", "分類", "周期\n（月数）", "金額", "月換算", "直近の支払日", "次回更新日", "支払カード", "備考"],
    ["架空の動画", "契約中", "娯楽", 12, 5_900, 492, date(2026, 1, 31), date(2027, 1, 31), "架空カード", ""],
    ["架空の音楽", "契約中", "娯楽", 1, 980, 980, date(2025, 1, 5), "要確認", "略称A", "年内に見直す"],
    ["架空の新聞", "終了", "", 1, 500, 500, None, None, "要確認", ""],
    [],
    ["合計", None, None, None, 7_380],
]
ROUTES = [
    [None, "行き", "帰り", "架空Suica", "交通Suica", "架空クレカ"],
    [None, "甲駅", "乙駅", 900, 400, 450],
    [None, "甲駅", "丙駅", 300, 300, None],
    [],
    [None, "別のメモ", None, 1],
]


class Book:
    """架空の家計簿。数式のセルは、Excel と同じように計算結果も持たせる。"""

    def __init__(self):
        self.wb, self.cached = Workbook(), {}
        self.wb.remove(self.wb.active)

    def month(self, name, opening, rows, totals, *, total_assets, slips=(), shift=0):
        """opening は {資産: 額}。負債 f の繰越は "f" で渡す。shift で集計表の行をずらす。"""
        ws = self.wb.create_sheet(name)
        assets = [(k, v) for k, v in opening.items() if k != "f"]
        ws.append([name, None, "借方項目"])
        ws.append([date(2026, 3, 31), 21, "繰越", None, opening.get("f", 0), "カード", "f"])
        for i, (key, value) in enumerate(assets):
            head = [sum(v for _, v in assets), "繰越", 21] if i == 0 else [None] * 3
            ws.append([date(2026, 3, 31), key, key, value, *head])
        for row in rows:
            ws.append(row)
        for i, (key, value) in enumerate(totals.items()):
            ws.cell(20 + shift + i, 11, key)
            ws.cell(20 + shift + i, 15, value)
        ws.cell(40 + shift, 14, "総資産")
        ws.cell(40 + shift, 15, total_assets)
        for column, pay, deduction, paid_row in slips:
            for offset, part in ((0, pay), (3, deduction)):
                for i, (label, value) in enumerate(part):
                    ws.cell(20 + shift + i, column + offset, label)
                    ws.cell(20 + shift + i, column + offset + 1, value)
                    if label == "手取り":
                        net = ws.cell(20 + shift + i, column + offset + 1).coordinate
            self.cached[(name, f"E{paid_row}")] = ws.cell(paid_row, 5).value
            ws.cell(paid_row, 5).value = f"=${net[:-2]}${net[-2:]}"

    def sheet(self, name, rows, *, top=1):
        ws = self.wb.create_sheet(name)
        for no, row in enumerate(rows, top):
            for column, value in enumerate(row, 1):
                ws.cell(no, column, value)

    def save(self, path):
        for name, rows, top in (("サブスク", SUBSCRIPTIONS, 4), ("メモ", ROUTES, 20)):
            if name not in self.wb.sheetnames:
                self.sheet(name, rows, top=top)
        raw = path.with_suffix(".raw")
        self.wb.save(raw)
        # openpyxl は計算結果を書けないので、ファイルの中の空欄に直接入れる
        with zipfile.ZipFile(raw) as source, zipfile.ZipFile(path, "w") as target:
            for item in source.namelist():
                text = source.read(item)
                for (name, cell), value in self.cached.items():
                    if item == f"xl/worksheets/sheet{self.wb.sheetnames.index(name) + 1}.xml":
                        text, n = re.subn(
                            rf'(<c r="{cell}"[^>]*><f>[^<]*</f>)<v\s*/?>(</v>)?'.encode(),
                            rb"\g<1><v>" + str(value).encode() + b"</v>", text,
                        )
                        assert n == 1
                target.writestr(item, text)
        return path


APRIL_ROWS = [
    [date(2026, 3, 31), 1, "生活費", 30_000, 30_000, None, "b"],  # 4: 前月末の日付
    [date(2026, 4, 3), 4.0, "スーパー", 2_000, 2_600, None, "Ｆ"],  # 5
    [date(2026, 4, 3), 4, "昼食", 500, 500, None, "b"],  # 6: 組の間に別の行が挟まる
    [date(2026, 4, 3), 5, "スーパー", 600, None, None, "f"],  # 7: 科目だけの貸方
    [date(2026, 4, 20), "u", "給与", 300_000, 300_000, None, 23],  # 8
    [None, None, None, None, 9_999],  # 9: 合計だけの行
]


def april(book, rows=APRIL_ROWS, *, total_assets=765_900, paid_row=8):
    book.month(
        "2604", {"f": 1_000, "b": 500_000}, rows,
        {1: 30_000, 4: 2_500, 5: 600, 23: 300_000, "b": 469_500, "u": 300_000, "f": 3_600},
        total_assets=total_assets, slips=[(17, NEW_PAY, taxes(300_000), paid_row)],
    )


def may(book):
    """集計表の行がずれ、1 か月に 2 つの会社の給与がある月。"""
    book.month(
        "2605", {"f": 3_600, "b": 469_500, "u": 300_000},
        [
            [date(2026, 4, 30), "b", "給料", 199_500 + 700, 199_500 + 700, None, 22],
            [date(2026, 5, 20), "u", "給与", 300_000, 300_000, None, 23],
        ],
        {22: 200_200, 23: 300_000, "b": 669_700, "u": 600_000, "f": 3_600},
        total_assets=1_266_100, shift=3,
        slips=[
            (17, OLD_PAY, taxes(200_200, ("年末調整", 700)), 5),
            (23, NEW_PAY, taxes(300_000), 6),
        ],
    )


@pytest.fixture
def excel(tmp_path):
    book = Book()
    may(book)  # Excel は新しい月が左にある
    april(book)
    book.wb.create_sheet("0000")
    return book.save(tmp_path / "book.xlsx")


@pytest.fixture
def db(tmp_path):
    """DB の場所。隣の import には、架空の口座とカードの対応表を置いておく。"""
    path = tmp_path / "data" / "kakeibo.db"
    folder = path.parent / "import"
    folder.mkdir(parents=True)
    conn = connect(":memory:")
    init_db(conn)
    initial = {a.code for a in list_accounts(conn)}
    add_test_accounts(conn)
    accounts = [
        {"code": a.code, "key": a.input_key, "name": a.name, "category": a.category,
         "sort_order": a.sort_order}
        for a in list_accounts(conn) if a.code not in initial
    ]
    conn.close()
    items = [{"id": 111, "section": "taxable", "name": "架空手当", "sign": 1, "sort_order": 110}]
    (folder / BASELINE).write_text(json.dumps({
        "accounts": accounts, "payslip_items": items, "commute": {"ic": "s", "card": "f"},
    }), encoding="utf-8")
    return path


def edit_baseline(db, change):
    path = db.parent / "import" / BASELINE
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def run(excel, db, *options):
    return main([str(excel), "--db", str(db), "--until", "2612", *options])


def row(no, debit=None, credit=None, *, day="2026-04-03", dk="4", ck="f"):
    return Row("2604", no, day, dk if debit is not None else None, "", debit, credit, "",
               ck if credit is not None else None)


def numbers(grouping):
    return [tuple(r.no for r in g) for g in grouping.groups]


def test_取り込むと総資産も科目も一致する(excel, db, capsys):
    assert run(excel, db, "--apply") == 0
    out = capsys.readouterr().out
    assert "一致しました" in out and "2604!9" in out
    assert "スーパー" not in out and "765" not in out  # 中身は画面に出さない
    conn = connect(db)
    months = summarize_months(conn)
    assert [m.total_assets for m in months] == [765_900, 1_266_100]
    assert [m.check_difference for m in months] == [0, 0]
    slips = [s for s in list_slips(conn, "2604") if s.kind == "normal"]
    assert slips[0].slip_date == "2026-03-31"  # 日付が前月でも、所属はシートの月
    (pair,) = [s for s in slips if len(s.lines) == 2]
    assert [line.credit_code for line in pair.lines] == [C["f"], None]
    conn.close()


def test_給与明細は今ある仕訳とつなぎ二重に記帳しない(excel, db):
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    april_pay, old, new = list_payslips(conn)
    assert (april_pay.kind, april_pay.totals["net_pay"]) == ("salary", 300_000)
    names = {i.id: i.name for i in list_items(conn)}
    items = [{names[k]: v for k, v in p.items.items()} for p in (april_pay, old, new)]
    assert items[0]["企業型DC"] == 5_000
    # 1 か月に給与が 2 件なら、先に支給されたほうを賞与の枠に入れる
    assert (old.kind, old.pay_date, old.deposit_code) == ("bonus", "2026-04-30", C["b"])
    assert (new.kind, new.pay_date) == ("salary", "2026-05-20")
    # 旧様式だけの項目は、Excel の名前のまま残る。同じ意味の項目は 1 つにまとめる
    assert items[1] == {
        "給料": 200_000, "深夜": 1_000, "テレワーク": 2_000, "通勤手当": 6_000, "資格補助": 500,
        "健康保険": 10_000, "年末調整の還付": 700,
    }
    assert old.totals["taxable_total"] == 203_000 and old.totals["nontaxable_total"] == 6_500
    linked = [s for m in ("2604", "2605") for s in list_slips(conn, m) if s.payslip_id]
    assert len(linked) == 3 and all(len(s.lines) == 1 for s in linked)
    conn.close()


def test_給与明細の項目は取り込み直しても増えず設定も残る(excel, db, capsys):
    assert run(excel, db, "--apply") == 0
    assert "項目を 3 個追加" in capsys.readouterr().out
    conn = connect(db)
    by_name = {i.name: i for i in list_items(conn)}
    update_item(conn, by_name["給料"].id, "基本給", 10, True)  # 初期の項目は名前を変えてもよい
    update_item(conn, by_name["深夜"].id, "深夜", 5, False)
    delete_item(conn, by_name["休日"].id)
    before = list_items(conn)
    conn.close()
    assert run(excel, db, "--apply") == 0
    assert "追加しました" not in capsys.readouterr().out
    conn = connect(db)
    assert list_items(conn) == before
    conn.close()


def test_古い明細にしかない項目は使用停止で追加する(tmp_path, db, monkeypatch):
    monkeypatch.setattr("excel_migration.load.RECENT_PAYSLIPS", 1)
    book = Book()
    april(book)
    may(book)
    assert run(book.save(tmp_path / "x.xlsx"), db, "--apply") == 0
    conn = connect(db)
    active = {i.name: i.is_active for i in list_items(conn)}
    assert not active["深夜"] and active["給料"]
    conn.close()


def test_付けなければ確認だけで元のDBを変えない(excel, db):
    prepare_database(db)
    assert run(excel, db) == 0
    conn = connect(db)
    assert list_months(conn) == [] and list_backups(db) == []
    conn.close()


def test_やり直しても増えず画面で変えた設定は残る(excel, db):
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    before = conn.execute("SELECT count(*) FROM slip").fetchone()[0]
    # 入力キーを入れ替えても、Excel のコードの意味は変わらない
    for key, new in (("b", "tmp"), ("u", "b"), ("tmp", "u")):
        (a,) = [a for a in list_accounts(conn) if a.input_key == key]
        update_account(conn, a.code, a.name + "改", new, a.sort_order, True)
    conn.close()
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    assert conn.execute("SELECT count(*) FROM slip").fetchone()[0] == before
    assert summarize_months(conn)[0].row(C["b"]).closing == 469_500
    assert {a.code: a.input_key for a in list_accounts(conn)}[C["b"]] == "u"
    conn.close()
    assert run(excel, db, "--apply", "--fresh") == 0
    conn = connect(db)
    assert {a.code: a.input_key for a in list_accounts(conn)}[C["b"]] == "b"
    conn.close()


def test_集計表と違えば入れ替えない(tmp_path, db, capsys):
    book = Book()
    april(book, total_assets=1)
    assert run(book.save(tmp_path / "x.xlsx"), db, "--apply") == 1
    assert "2604 総資産" in capsys.readouterr().out
    assert not db.exists()


def test_組が決まらなければ止まり決めた結果を読み戻す(tmp_path, db, capsys):
    book = Book()
    rows = [list(r) for r in APRIL_ROWS]
    rows[3][0] = date(2026, 4, 4)  # 2 行目だけ日付が違う
    april(book, rows)
    excel = book.save(tmp_path / "x.xlsx")
    assert run(excel, db, "--apply") == 1
    assert "2604!5、2604!7" in capsys.readouterr().out
    (db.parent / "import" / "組の決定.json").write_text(
        json.dumps([{"sheet": "2604", "rows": [5, 7], "date_row": 5}]), encoding="utf-8"
    )
    assert run(excel, db, "--apply") == 0


def test_知らない科目コードは場所を示して止まる(tmp_path, db, capsys):
    book = Book()
    april(book, [*APRIL_ROWS, [date(2026, 4, 30), 4, "", 1, 1, None, "qq"]])
    assert run(book.save(tmp_path / "x.xlsx"), db) == 1
    assert "「qq」1 か所（2604!10" in capsys.readouterr().out


def test_小数の金額は丸めずに止まる(tmp_path):
    book = Book()
    april(book, [*APRIL_ROWS, [date(2026, 4, 30), 4, "", 1.5, 1.5, None, "b"]])
    with pytest.raises(ImportProblem, match="2604!10.*整数"):
        read_workbook(book.save(tmp_path / "x.xlsx").read_bytes(), "2612")


def test_指定した月より後とひな形は読まない(excel):
    assert [m.yymm for m in read_workbook(excel.read_bytes(), "2604").months] == ["2604"]
    assert [m.yymm for m in read_workbook(excel.read_bytes(), "2612").months] == ["2604", "2605"]


def test_コードの書き方の違いを吸収する():
    assert [normalize_key(v) for v in (4, 4.0, "４", " B ", "", None)] == [
        "4", "4", "4", "b", None, None]


def test_組は貸借と日付で決める():
    assert numbers(group_rows([row(1, 900, 400), row(2, 5, 5), row(3, None, 500)])) == [(1, 3), (2,)]


def test_候補が2通りあれば決めない():
    result = group_rows([row(1, 100, 300), row(2, 200), row(3, 200), row(4, 100, 300)])
    assert result.groups == [] and len(result.unresolved) == 4


def test_違う支払元のコードが残っていれば決めない():
    second = Row("2604", 2, "2026-04-03", "5", "", 600, None, "", "b")
    assert len(group_rows([row(1, 2_000, 2_600), second]).unresolved) == 2


def test_片側の科目がない行は1行でも決めない():
    assert len(group_rows([Row("2604", 1, "2026-04-03", None, "", 5, 5, "", "f")]).unresolved) == 1


def test_決めた組が今のExcelと合わなければ止まる():
    rows = [row(1, 100, 300), row(2, 200, day="2026-04-04")]
    (group,) = group_rows(rows, [Decision("2604", (1, 2), 2)]).groups
    assert {r.date for r in group} == {"2026-04-04"}
    for wrong in (Decision("2604", (1, 9), 1), Decision("2604", (1,), 1)):
        with pytest.raises(ImportProblem):
            group_rows(rows, [wrong])


def test_定型仕訳とサブスクと通勤経路をExcelの内容に置き換える(excel, db, capsys):
    prepare_test_database(db)
    conn = connect(db)
    update_account(conn, C["f"], "架空カード", "f", 410, True)
    conn.execute("INSERT INTO recurring_entry (debit_code, credit_code) VALUES (101, 312)")
    conn.execute("INSERT INTO subscription (service, cycle_months, amount) VALUES ('画面で登録', 1, 1)")
    conn.close()
    assert run(excel, db, "--apply") == 0
    out = capsys.readouterr().out
    assert "定型仕訳（2605 から）：1 件、サブスク：3 件、通勤経路：2 件" in out
    assert "要確認のサブスク：1 件" in out
    # 略称と「要確認」の 2 件。見出しは 4 行目なので、データは 5 行目から
    assert "空にしました：2 件（6 行目、7 行目）" in out
    for secret in ("架空の", "甲駅", "略称A", "5900", "5,900"):
        assert secret not in out
    conn = connect(db)
    (entry,) = list_recurring(conn)
    assert (entry.debit_code, entry.credit_code, entry.amount) == (C["b"], C["22"], 200_200)
    movie, music, news = list_subscriptions(conn)
    assert (movie.cycle_months, movie.amount, movie.card_code) == (12, 5_900, C["f"])
    assert movie.next_date == date(2027, 1, 31)
    assert music.renewal_unknown and music.next_date is None and music.note == "年内に見直す"
    assert news.status == "ended" and news.card_code is None
    # 会社名の付く Suica の列は、全部を IC で払うときの運賃なので使わない
    assert [(r.name, r.ic_fare, r.card_fare) for r in list_routes(conn)] == [
        ("甲駅 ⇔ 乙駅", 400, 450), ("甲駅 ⇔ 丙駅", 300, 0),
    ]
    assert {(r.ic_code, r.card_code) for r in list_routes(conn)} == {(C["s"], C["f"])}
    conn.close()


def test_支払カードの略称は対応表で科目にする(excel, db, capsys):
    folder = db.parent / "import"
    (folder / "支払カードの対応.json").write_text('{"略称Ａ": "K"}', encoding="utf-8")
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    (music,) = [s for s in list_subscriptions(conn) if s.renewal_unknown]
    assert music.card_code == C["k"]
    conn.close()
    (folder / "支払カードの対応.json").write_text('{"略称A": "4"}', encoding="utf-8")
    assert run(excel, db) == 1
    assert "口座でもカードでもない" in capsys.readouterr().out


@pytest.mark.parametrize(("name", "rows", "message"), [
    ("サブスク", [["サービス", "状態"]], "見出しが見つかりません（周期"),
    ("サブスク", [SUBSCRIPTIONS[0], ["架空の動画", "不明"]], "サブスク!2：サービスか状態"),
    ("サブスク", [SUBSCRIPTIONS[0], ["架空の動画", "契約中", "", "たまに", 1]], "サブスク!2：周期"),
    ("メモ", [["ない"]], "1 か所に決められません"),
    ("メモ", [ROUTES[0], [None, "甲駅", None, 1, 1, 1]], "メモ!2：駅の組"),
])
def test_表を読み取れなければ0件にせず止まる(tmp_path, db, capsys, name, rows, message):
    book = Book()
    april(book)
    book.sheet(name, rows)
    assert run(book.save(tmp_path / "x.xlsx"), db, "--apply") == 1
    out = capsys.readouterr().out
    assert message in out and "架空" not in out
    assert not db.exists()


def test_定型仕訳がなければ止まる(tmp_path, db, capsys):
    book = Book()
    book.month("2604", {"f": 0, "b": 10}, [], {"b": 10}, total_assets=10)
    assert run(book.save(tmp_path / "x.xlsx"), db) == 1
    assert "定型仕訳が見つかりません" in capsys.readouterr().out


def test_確認だけなら版3のDBを変えず入れ替えると今の版になる(excel, db):
    prepare_test_database(db)
    conn = connect(db)
    update_account(conn, C["b"], "架空銀行", "b", 220, True)
    conn.executescript(
        "ALTER TABLE subscription DROP COLUMN renewal_unknown; PRAGMA user_version = 3;"
    )
    conn.close()
    before = db.read_bytes()
    assert run(excel, db) == 0
    assert db.read_bytes() == before and list_backups(db) == []
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    assert {a.code: a.name for a in list_accounts(conn)}[C["b"]] == "架空銀行"
    conn.close()
    assert any(b.name.startswith("before-migrate") for b in list_backups(db))


def test_金額が空の行は仮の伝票にし同じ日の組を巻き込まない(tmp_path, db, capsys):
    book = Book()
    april(book, [
        *APRIL_ROWS,
        [date(2026, 4, 3), 4, "明細待ち", None, None, None, "f"],  # 10: 2 行の組と同じ日
        [date(2026, 4, 4), 5, None, None, None, None, None],  # 11: 借方の科目だけ
    ])
    assert run(book.save(tmp_path / "x.xlsx"), db, "--apply") == 0
    out = capsys.readouterr().out
    assert "仮の伝票（金額が空の行）：2 件（2604!10、2604!11）" in out and "明細待ち" not in out
    conn = connect(db)
    drafts = [s for s in list_slips(conn, "2604") if s.status == "draft"]
    assert [(s.slip_date, s.lines[0].debit_code, s.lines[0].credit_code) for s in drafts] == [
        ("2026-04-03", C["4"], C["f"]), ("2026-04-04", C["5"], None),
    ]
    conn.close()


@pytest.mark.parametrize(("day", "key"), [
    (date(2026, 3, 31), "b"), (date(2026, 3, 31), 4), (date(2026, 4, 2), "u"),
])
def test_繰越の直後の仮置き行で繰越を消さない(tmp_path, day, key):
    book = Book()
    april(book, [[day, key, "仮置き", None, None, None, None], *APRIL_ROWS], paid_row=9)
    (month,) = read_workbook(book.save(tmp_path / "x.xlsx").read_bytes(), "2612").months
    assert month.opening == {"f": 1_000, "b": 500_000}
    assert month.rows[0].no == 4 and month.rows[0].debit_amount is None


def test_片方だけ金額がある行は今までどおり止める():
    result = group_rows([row(1, 100), row(2)])
    assert [r.no for r in result.unresolved] == [1] and [r.no for r in result.drafts] == [2]


def june(book, rows=(), *, b=639_700, total_assets=1_236_100, living=30_000):
    """5 月の続き。定型仕訳は、生活費 30,000 円の 1 行。"""
    book.month(
        "2606", {"f": 3_600, "b": 669_700, "u": 600_000},
        [[date(2026, 5, 31), 1, "生活費", 30_000, 30_000, None, "b"], *rows],
        {1: living, "b": b, "u": 600_000, "f": 3_600}, total_assets=total_assets,
    )


def test_翌月のシートは取り込まずひな形と照合に使う(tmp_path, db, capsys):
    book = Book()
    june(book)
    may(book)
    april(book)
    excel = book.save(tmp_path / "x.xlsx")
    assert main([str(excel), "--db", str(db), "--until", "2605", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "定型仕訳（2606 から）：1 件" in out
    assert "2606 を作ると、総資産、科目ごとの差引、繰越が Excel と一致します\n" in out
    conn = connect(db)
    assert list_months(conn) == ["2604", "2605"]
    create_next_month(conn)
    assert summarize_months(conn)[-1].total_assets == 1_236_100
    conn.close()


def test_翌月に先に入れた仕訳は除いて照合する(tmp_path, db, capsys):
    book = Book()
    june(book, [[date(2026, 6, 1), 1, "", 500, 800, None, "b"], [date(2026, 6, 1), 1, "", 300]],
         living=30_800, b=638_900, total_assets=1_235_300)
    may(book)
    april(book)
    excel = book.save(tmp_path / "x.xlsx")
    assert main([str(excel), "--db", str(db), "--until", "2605"]) == 0
    assert "一致します（先に入れてある 2 行を除く）" in capsys.readouterr().out


def test_翌月が違えば知らせるが入れ替えは止めない(tmp_path, db, capsys):
    book = Book()
    june(book, b=1)
    may(book)
    april(book)
    excel = book.save(tmp_path / "x.xlsx")
    assert main([str(excel), "--db", str(db), "--until", "2605", "--apply"]) == 0
    assert "Excel と 1 件違います（科目 b）" in capsys.readouterr().out


OVERVIEW = [
    ["月", "総資産", "前年同月比", "総資産\n（含み益除く）", "前年同月比", "現金資産", "現金割合", "投信資産",
     "投信割合", "当月支給計", "手取り", "費用", *range(1, 10), "経費以外", "純利益", "貯蓄率", "評価益", "企業型DC"],
    [2604, 765_900, 0, 765_900, 0, 765_900, 1, 0, 0, 310_000, 300_000, 33_100,
     30_000, 0, 0, 2_500, 600, 0, 0, 0, 0, 3_100, 266_900, 266_900 / 300_000, 0, 5_000],
    [date(2026, 5, 1), 1_266_100, "―", 1_266_100, None, 1_266_100, 1, 0, 0, 519_500, 500_200, 0,
     *[0] * 9, 0, 500_200, 1, 0, 5_000],
]


def overview_book(tmp_path, rows):
    book = Book()
    april(book)
    may(book)
    book.sheet("一覧", [["架空の家計簿"], *rows])
    return book.save(tmp_path / "x.xlsx")


def test_一覧シートの全部の列と照合する(tmp_path, db, capsys):
    assert run(overview_book(tmp_path, OVERVIEW), db) == 0
    out = capsys.readouterr().out
    assert "「一覧」の照合：2 か月で一致しました（調査済みの差 0 件を除く）" in out
    assert "照合していない列" not in out


@pytest.mark.parametrize("heading", ["シート名", "月"])
def test_一覧に1か月ずれた日付の列があっても月を取り違えない(tmp_path, db, capsys, heading):
    head, first, second = OVERVIEW
    rows = [
        ["グラフ用日付", heading, *head[1:]],
        [date(2026, 4, 1), "平均", *[1] * (len(head) - 1)],  # 平均の行にも日付がある
        [date(2026, 5, 1), 2604, *first[1:]],
        [date(2026, 6, 1), 2605, *second[1:]],
    ]
    assert run(overview_book(tmp_path, rows), db) == 0
    out = capsys.readouterr().out
    assert "「一覧」の照合：2 か月で一致しました" in out and "見つからない月" not in out


def test_一覧の違いと照合できない列を知らせる(tmp_path, db, capsys):
    known = db.parent / "import" / "調査済みの差.json"
    known.write_text('[{"month": "2605", "item": "企業型DC"}]', encoding="utf-8")
    rows = [list(r) for r in OVERVIEW]
    rows[0][9] = "知らない見出し"
    rows[1][11], rows[2][-1] = 33_101, 1
    assert run(overview_book(tmp_path, rows[:3]), db) == 0
    out = capsys.readouterr().out
    assert "2 か月のうち 1 件違います（2604 費用）" in out and "33" not in out.split("「一覧」")[1]
    assert "照合していない列：当月支給計" in out
    (report,) = [p for p in (db.parent / "import").iterdir() if p.is_dir()]
    assert "はい" in (report / "一覧の差.csv").read_text(encoding="utf-8-sig")
    assert "知らない見出し" in (report / "一覧の見出し.txt").read_text(encoding="utf-8")


def test_調査済みの差の書き方が違えば止まる(excel, db, capsys):
    (db.parent / "import" / "調査済みの差.json").write_text('[{"month": "2605"}]', encoding="utf-8")
    assert run(excel, db, "--apply") == 1
    assert "書き方" in capsys.readouterr().out and not db.exists()


def test_一覧がなくても取り込める(excel, db, capsys):
    assert run(excel, db) == 0
    assert "「一覧」の照合：表の見出しか月の列が見つからない" in capsys.readouterr().out


def test_対応表の項目は画面で名前を変えても増えない(tmp_path, db):
    book = Book()
    pay = [*NEW_PAY[:2], ("架空手当", 0), *NEW_PAY[2:]]
    pay[1], pay[2] = ("給料", 290_000), ("架空手当", 10_000)
    book.month(
        "2604", {"f": 1_000, "b": 500_000}, APRIL_ROWS,
        {1: 30_000, 4: 2_500, 5: 600, 23: 300_000, "b": 469_500, "u": 300_000, "f": 3_600},
        total_assets=765_900, slips=[(17, pay, taxes(300_000), 8)],
    )
    excel = book.save(tmp_path / "x.xlsx")
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    update_item(conn, 111, "別の名前", 110, True)
    before = list_items(conn)
    conn.close()
    assert run(excel, db, "--apply") == 0
    conn = connect(db)
    assert list_items(conn) == before
    assert list_payslips(conn)[0].items[111] == 10_000
    conn.close()


def test_対応表がなければ作り方を示して止まる(excel, db, capsys):
    (db.parent / "import" / BASELINE).unlink()
    assert run(excel, db, "--apply") == 1
    assert "README.md" in capsys.readouterr().out and not db.exists()


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d["accounts"].append(d["accounts"][0]), "書き方"),  # 重複
    (lambda d: d["accounts"][0].pop("code"), "書き方"),
    (lambda d: d["commute"].update(ic="zz"), "commute"),
])
def test_対応表の誤りを見つける(excel, db, capsys, change, message):
    edit_baseline(db, change)
    assert run(excel, db, "--apply") == 1
    assert message in capsys.readouterr().out and not db.exists()


def test_同じ番号が別の口座を指すDBからは引き継がない(excel, db, capsys):
    prepare_database(db)
    conn = connect(db)
    assert add_account(conn, "別の銀行", "asset") == C["b"]
    conn.close()
    before = db.read_bytes()
    assert run(excel, db, "--apply") == 1
    assert "番号" in capsys.readouterr().out and db.read_bytes() == before


def test_コマンドとして起動できる(excel, db):
    tool = Path(__file__).resolve().parents[1]
    done = subprocess.run(
        [sys.executable, str(tool), str(excel), "--db", str(db), "--until", "2612"],
        capture_output=True, encoding="utf-8",
    )
    assert done.returncode == 0 and "一致しました" in done.stdout, done.stderr
