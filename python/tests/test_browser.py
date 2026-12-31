"""ブラウザを実際に動かし、キーボードだけで記帳できることを確かめる。

pip install -e ".[browser]" を入れていなければ飛ばす。
"""

import socket
import sys
import threading
import time

import pytest
import uvicorn
from conftest import C, I, prepare_test_database

from kakeibo.accounts import update_account
from kakeibo.db import connect, prepare_database
from kakeibo.slips import list_slips
from kakeibo.summary import summarize_month
from kakeibo.web.app import create_app

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        # Windows では、入っている Edge を使うので追加のダウンロードが要らない
        options = {"channel": "msedge"} if sys.platform == "win32" else {}
        b = p.chromium.launch(**options)
        yield b
        b.close()


@pytest.fixture
def app(browser, tmp_path):
    """(画面, DB 接続) を渡す。DB には架空の口座とカードが入っている。"""
    path = tmp_path / "test.db"
    prepare_test_database(path)
    yield from serve(browser, path)


@pytest.fixture
def new_app(browser, tmp_path):
    """初めて起動したときと同じ、口座のない DB を使う。"""
    path = tmp_path / "test.db"
    prepare_database(path)
    yield from serve(browser, path)


def serve(browser, path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(path), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    page = browser.new_page(base_url=f"http://127.0.0.1:{port}", locale="ja-JP")
    page.set_default_timeout(5_000)
    errors, requests = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("request", lambda r: requests.append(r.url))
    db = connect(path)
    yield page, db
    db.close()
    page.close()
    server.should_exit = True
    thread.join()
    assert [e for e in errors if "422" not in e] == []
    assert [u for u in requests if not u.startswith((f"http://127.0.0.1:{port}/", "data:"))] == []


def begin(page, opening):
    page.goto("/")
    page.fill("[name=yymm]", "2604")
    for code, amount in opening.items():
        page.fill(f"[name='{C[code]}']", str(amount))
    page.click("text=この内容で始める")
    ready(page)


def ready(page):
    playwright.expect(page.locator("#lines [name=date]")).to_be_focused()


def type_cells(page, *cells):
    """値を打って Enter、を繰り返す。None は何も打たずに Enter だけ押す。"""
    for cell in cells:
        if cell is not None:
            page.keyboard.type(str(cell))
        page.keyboard.press("Enter")


def expect_message(page, text):
    playwright.expect(page.locator("#message")).to_contain_text(text)


def test_検算データをキーボードだけで入力する(app, raw_data):
    data = raw_data
    page, db = app
    begin(page, data["opening"])
    for count, slip in enumerate(data["slips"], start=1):
        month, day = slip["date"][5:].split("-")
        type_cells(page, f"{int(month)}/{int(day)}")
        for code, note, debit, credit, credit_note, credit_code in slip["lines"]:
            type_cells(page, code, note or None, debit, credit, credit_note or None, credit_code)
        expect_message(page, "確定しました")
        ready(page)
        playwright.expect(page.locator("#slips [data-slip]")).to_have_count(count)
        page.evaluate("document.querySelector('#message').textContent = ''")
    s = summarize_month(db, "2604")
    for item in ("expense_total", "net_profit", "asset_total", "liability_total", "total_assets"):
        assert getattr(s, item) == data["expected"][item], item
    saved = {(x.slip_date, x.lines[0].debit_note, len(x.lines)) for x in list_slips(db, "2604")}
    assert ("2026-04-03", "スーパー", 2) in saved and ("2026-04-06", "通勤", 2) in saved


def test_貸方金額の自動入力と摘要の候補(app):
    page, db = app
    begin(page, {"b": 1000})
    type_cells(page, "4/3", "4", "スーパー", 500, None, None, "f")  # 貸方金額は打たない
    expect_message(page, "確定しました")
    ready(page)
    # コードを飛ばして摘要から選ぶと、前回の科目が入る
    type_cells(page, None, None)
    page.keyboard.type("スー")
    playwright.expect(page.locator(".suggestions li")).to_have_count(1)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    playwright.expect(page.locator("[name=debit_amount]")).to_be_focused()
    type_cells(page, 300, None, None, None)
    playwright.expect(page.locator("#slips [data-slip]")).to_have_count(2)
    lines = [s.lines[0] for s in list_slips(db, "2604") if s.kind == "normal"]
    assert [(x.debit_code, x.debit_amount, x.credit_amount, x.credit_code) for x in lines] == [
        (C["4"], 500, 500, C["f"]), (C["4"], 300, 300, C["f"]),
    ]


def test_入力キーでも科目名でも科目を選べる(app):
    page, db = app
    begin(page, {})
    debit, credit = page.locator("[name=debit_code]"), page.locator("[name=credit_code]")
    type_cells(page, "4/3")
    # 名前の一部を打つと候補が並び、↓ で選べる
    page.keyboard.type("カード")
    playwright.expect(page.locator(".suggestions li")).to_have_count(3)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    playwright.expect(debit).to_have_value("カード乙")
    page.keyboard.press("Shift+Enter")
    # 日本語入力がオンのまま ni と打ったとき
    page.keyboard.type("に")
    page.keyboard.press("Enter")
    playwright.expect(debit).to_have_value("投信含み益")
    type_cells(page, None, "１，０００", None, None)
    page.keyboard.type("s")  # sa もあるが、ちょうど一致する s が先頭になる
    playwright.expect(page.locator(".suggestions [aria-selected=true]")).to_contain_text("交通系IC")
    playwright.expect(credit).to_be_focused()
    page.keyboard.press("Enter")
    expect_message(page, "確定しました")
    line = list_slips(db, "2604")[0].lines[0]
    assert (line.debit_code, line.debit_amount, line.credit_code) == (C["ni"], 1000, C["s"])


def test_科目に決まらない文字では先に進まない(app):
    page, db = app
    begin(page, {})
    type_cells(page, "4/3", "zz")
    expect_message(page, "「zz」に合う科目はありません")
    playwright.expect(page.locator("[name=debit_code]")).to_be_focused()
    page.fill("[name=debit_code]", "カード")
    page.keyboard.press("Control+s")
    expect_message(page, "複数あります")
    assert list_slips(db, "2604") == []


def test_停止中の科目は候補に出ないが過去の伝票は直せる(app):
    page, db = app
    begin(page, {})
    type_cells(page, "4/3", "4", "店", 500, None, None, "w")
    expect_message(page, "確定しました")
    update_account(db, C["w"], "カード丙", "w", 412, False)
    page.reload()
    ready(page)
    type_cells(page, "4/3", "w")
    expect_message(page, "合う科目はありません")
    page.keyboard.press("Escape")
    ready(page)
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    playwright.expect(page.locator("[name=credit_code]")).to_have_value("カード丙")
    type_cells(page, None, None, None, 600)
    page.keyboard.press("Control+s")
    expect_message(page, "確定しました")
    assert list_slips(db, "2604")[0].lines[0].credit_amount == 600


def test_仮保存した伝票を矢印キーで選んで確定する(app):
    page, db = app
    begin(page, {})
    type_cells(page, "4/9", "4", "未着")
    page.keyboard.press("Control+Enter")
    expect_message(page, "仮で保存しました")
    ready(page)
    assert list_slips(db, "2604")[0].status == "draft"
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    playwright.expect(page.locator("#mode")).to_have_text("伝票を修正中")
    type_cells(page, None, None, None, 800, None, None, "f")
    expect_message(page, "確定しました")
    (slip,) = list_slips(db, "2604")
    assert (slip.status, slip.lines[0].credit_amount) == ("confirmed", 800)


def test_修正で借方を直すと同額だった貸方もそろう(app):
    page, db = app
    begin(page, {})
    type_cells(page, "4/3", "4", "店", 500, None, None, "f")
    ready(page)
    playwright.expect(page.locator("#slips [data-slip]")).to_have_count(1)
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    playwright.expect(page.locator("#mode")).to_have_text("伝票を修正中")
    type_cells(page, None, None, None, 700)
    page.keyboard.press("Control+s")
    expect_message(page, "確定しました")
    line = list_slips(db, "2604")[0].lines[0]
    assert (line.debit_amount, line.credit_amount) == (700, 700)


def test_保存できないときは入力を残して理由を示す(app):
    page, db = app
    begin(page, {})
    type_cells(page, "2/30", "4", "店", 500, None, None, "f")
    expect_message(page, "読み取れません")
    assert page.input_value("[name=debit_note]") == "店"
    assert list_slips(db, "2604") == []


def test_伝票を削除する(app):
    page, db = app
    begin(page, {})
    type_cells(page, "4/3", "4", "店", 500, None, None, "f")
    playwright.expect(page.locator("#slips [data-slip]")).to_have_count(1)
    ready(page)
    page.once("dialog", lambda d: d.accept())
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Delete")
    expect_message(page, "削除しました")
    assert list_slips(db, "2604") == []


def test_マスタで定型仕訳と科目を直して翌月を作る(app):
    page, db = app
    begin(page, {"b": 100_000})
    page.goto("/master")
    row = page.locator("#recurring .new-row")
    row.locator("[name=debit_code]").select_option(label="生活費")
    row.locator("[name=amount]").fill("３０，０００")
    row.locator("text=追加").click()
    expect_message(page, "貸方の科目を選んでください")
    row.locator("[name=credit_code]").select_option(label="銀行甲")
    row.locator("text=追加").click()
    expect_message(page, "定型仕訳を追加しました")
    # 科目名を直して Enter で保存する
    name = page.locator(f"[data-url='/api/accounts/{C['b']}'] [name=name]")
    name.fill("メイン銀行")
    name.press("Enter")
    expect_message(page, "「メイン銀行」を保存しました")
    page.goto("/months/2604")
    page.click("text=翌月を作成")
    playwright.expect(page.locator(".notice")).to_contain_text("定型仕訳が 1 件")
    assert summarize_month(db, "2605").row(C["b"]).closing == 70_000


def test_画面からバックアップに戻す(app):
    page, db = app
    begin(page, {})
    page.goto("/backup")
    page.click("text=今すぐバックアップ")
    expect_message(page, "作りました")
    page.goto("/months/2604/entry")
    ready(page)
    type_cells(page, "4/3", "4", "店", 500, None, None, "f")
    expect_message(page, "確定しました")
    page.goto("/backup")
    page.once("dialog", lambda d: d.accept())
    page.click("text=この状態に戻す")
    expect_message(page, "内容に戻しました")
    playwright.expect(page.locator("#backups tr")).to_have_count(2)
    assert list_slips(db, "2604") == []


def test_給与明細をEnterだけで入力する(app):
    page, db = app
    begin(page, {})
    page.goto("/months/2604/payslips")
    form = page.locator("#salary")
    form.locator("[name=deposit_code]").select_option(label="銀行乙")
    form.locator("[name=pay_date]").focus()
    type_cells(page, "4/20", None, 300_000)
    form.locator(f"[name='{I['給与控除']}']").fill("5000")
    form.locator(f"[name='{I['所得税']}']").fill("-3000")
    playwright.expect(form.locator("[data-total=net_pay]")).to_have_text("298,000")
    form.locator(f"[name='{I['企業型DC']}']").focus()
    page.keyboard.press("Enter")  # 最後の欄なので保存する
    expect_message(page, "給与明細を保存し")
    assert summarize_month(db, "2604").take_home == 298_000
    # 保存後に開き直した画面の合計も、DB の手取りと同じになる
    playwright.expect(form.locator("[data-total=net_pay]")).to_have_text("298,000")
    # 翌月は、前回の金額を写して始められる
    page.goto("/months/2604")
    page.click("text=翌月を作成")
    page.goto("/months/2605/payslips")
    form.locator(".copy").click()
    playwright.expect(form.locator("[data-total=net_pay]")).to_have_text("298,000")


def test_一覧のグラフに月ごとの値を表示する(app):
    page, db = app
    begin(page, {"b": 1_000_000, "n": 200_000})
    page.goto("/overview")  # 1 か月だけでも描ける
    playwright.expect(page.locator("#chart polyline")).to_have_count(4)
    page.goto("/months/2604")
    page.click("text=翌月を作成")
    page.goto("/overview")
    playwright.expect(page.locator("#chart .legend li")).to_have_count(4)
    page.locator("#chart svg").focus()
    page.keyboard.press("ArrowLeft")
    tooltip = page.locator("#chart .tooltip")
    playwright.expect(tooltip).to_contain_text("2026年4月")
    playwright.expect(tooltip).to_contain_text("1,200,000")


def test_通勤経路を登録してまとめて記帳する(app):
    page, db = app
    begin(page, {})
    page.goto("/master")
    row = page.locator("#routes .new-row")
    row.locator("[name=name]").fill("自宅 ⇔ 会社")
    row.locator("[name=ic_fare]").fill("400")
    row.locator("text=追加").click()
    expect_message(page, "支払元を選んでください")
    row.locator("[name=ic_code]").select_option(label="交通系IC")
    row.locator("text=追加").click()
    expect_message(page, "通勤経路を追加しました")
    page.goto("/months/2604/entry")
    ready(page)
    page.locator("#commute [name=dates]").fill("6 7 9")
    page.keyboard.press("Enter")
    expect_message(page, "3 日分")
    playwright.expect(page.locator("#slips [data-slip]")).to_have_count(6)
    assert summarize_month(db, "2604").row(C["2"]).closing == 1_200


def test_サブスクを追加して支払済みにする(app):
    page, db = app
    begin(page, {})
    page.goto("/subscriptions")
    form = page.locator(".subscription-form")
    form.locator("text=追加").click()
    expect_message(page, "サービスを入力してください")
    form.locator("[name=service]").fill("音楽")
    form.locator("[name=amount]").fill("９８０")
    form.locator("[name=last_paid_on]").fill("2020-01-31")
    form.locator("text=追加").click()
    expect_message(page, "「音楽」を追加しました")
    page.click("text=支払済みにする")
    expect_message(page, "2020/02/29 に進めました")
    page.click("a:text('音楽')")
    form.locator("[name=status]").select_option(label="終了")
    form.locator("text=保存").click()
    expect_message(page, "「音楽」を保存しました")
    playwright.expect(page.locator(".subscriptions .ended")).to_have_count(1)


def test_サブスクの要確認を付けて外す(app):
    page, db = app
    begin(page, {})
    page.goto("/subscriptions")
    form = page.locator(".subscription-form")
    form.locator("[name=service]").fill("音楽")
    form.locator("[name=amount]").fill("980")
    form.locator("[name=last_paid_on]").fill("2020-01-31")
    form.locator("[name=renewal_unknown]").check()
    form.locator("text=追加").click()
    expect_message(page, "「音楽」を追加しました")
    playwright.expect(page.locator(".subscriptions tbody")).to_contain_text("要確認")
    page.click("a:text('音楽')")
    form.locator("[name=renewal_unknown]").uncheck()
    form.locator("text=保存").click()
    expect_message(page, "「音楽」を保存しました")
    playwright.expect(page.locator(".subscriptions tbody")).to_contain_text("2020/02/29")


def test_一覧の費目別を開閉し横に動かしても月が見える(app):
    page, db = app
    begin(page, {"b": 1_200_000})
    page.set_viewport_size({"width": 800, "height": 700})
    page.goto("/overview")
    cell = page.locator("th.expense", has_text="日用品費")
    playwright.expect(cell).to_be_hidden()
    page.click("text=費目別を開く")
    playwright.expect(cell).to_be_visible()
    page.reload()  # 期間を切り替えても、開いたまま
    playwright.expect(cell).to_be_visible()
    left = page.locator("#months").evaluate(
        "t => { const s = t.parentElement; s.scrollLeft = 9999;"
        " return [s.scrollLeft, t.tBodies[0].rows[0].cells[0].getBoundingClientRect().left"
        " - s.getBoundingClientRect().left]; }"
    )
    assert left[0] > 0 and abs(left[1]) < 1
    page.click("text=費目別を閉じる")
    playwright.expect(cell).to_be_hidden()


def test_口座のない状態から画面だけで使い始める(new_app):
    page, db = new_app
    page.goto("/")
    page.fill("[name=yymm]", "2604")

    def add(category, name, key):
        page.locator("[data-field=category]").select_option(category)
        page.fill("[data-field=name]", name)
        page.fill("[data-field=input_key]", key)
        page.keyboard.press("Enter")  # 開始残高の保存ではなく、口座の追加になる
        expect_message(page, f"「{name}」を追加しました")

    add("asset", "架空銀行", "b")
    page.keyboard.type("1000")  # 追加した口座の残高の欄に移っている
    page.locator("[data-field=name]").fill("架空銀行")
    page.locator("#new-account button").click()
    expect_message(page, "すでにあります")
    add("asset", "架空IC", "s")
    add("liability", "架空カード", "f")
    page.keyboard.type("300")
    page.click("text=この内容で始める")  # 先に入れた残高も消えていない
    ready(page)
    assert summarize_month(db, "2604").total_assets == 700

    type_cells(page, "4/3", "4", "店", 500, None, None, "f")
    expect_message(page, "確定しました")

    page.goto("/months/2604/payslips")
    form = page.locator("#salary")
    form.locator("[name=pay_date]").fill("4/20")
    form.locator(f"[name='{I['給料']}']").fill("2000")
    form.locator("button:text('給与明細を保存')").click()
    expect_message(page, "入金先の口座を選んでください")
    form.locator("[name=deposit_code]").select_option(label="架空銀行")
    form.locator("button:text('給与明細を保存')").click()
    expect_message(page, "給与明細を保存し")

    page.goto("/master")
    row = page.locator("#routes .new-row")
    row.locator("[name=name]").fill("自宅 ⇔ 会社")
    row.locator("[name=ic_fare]").fill("400")
    row.locator("[name=ic_code]").select_option(label="架空IC")
    row.locator("text=追加").click()
    expect_message(page, "通勤経路を追加しました")
    page.goto("/months/2604/entry")
    ready(page)
    page.locator("#commute [name=dates]").fill("6")
    page.keyboard.press("Enter")
    expect_message(page, "1 日分")
    # 700 - 500 + 2,000 - 400
    assert summarize_month(db, "2604").total_assets == 1_800
    for path in ("/months/2604", "/balances", "/overview", "/subscriptions"):
        assert page.goto(path).status == 200
