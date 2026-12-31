"""画面と API。HTTP でのやりとりを確かめる。"""

import re
from dataclasses import asdict

import pytest
from conftest import C, I, UNKNOWN, prepare_test_database
from fastapi.testclient import TestClient

from kakeibo.commute import list_routes
from kakeibo.db import connect, prepare_database
from kakeibo.months import list_months
from kakeibo.payslips import list_items
from kakeibo.slips import list_slips
from kakeibo.summary import summarize_month
from kakeibo.web.app import create_app


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "data" / "test.db"
    prepare_test_database(path)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(create_app(db_path), base_url="http://127.0.0.1") as c:
        c.db_path = db_path
        yield c


@pytest.fixture
def db(db_path):
    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture
def started(client, data):
    """検算データを API だけで入れる。"""
    r = client.put("/api/opening", json={"yymm": "2604", "balances": data["opening"]})
    assert r.status_code == 200
    for s in data["slips"]:
        lines = [asdict(line) for line in s["lines"]]
        r = client.post("/api/months/2604/slips", json={"date": s["date"], "lines": lines})
        assert r.status_code == 200, r.text


def one(debit="4", amount=100, credit="f", **extra):
    line = {"debit_code": C.get(debit, UNKNOWN), "debit_amount": amount,
            "credit_amount": amount, "credit_code": C.get(credit, UNKNOWN)}
    return {"date": "4/3", "lines": [line], **extra}


def test_最初は開始残高の画面へ案内する(client):
    r = client.get("/")
    assert r.url.path == "/opening"
    assert "最初の月" in r.text


def test_検算データをAPIで入れて月次に表示する(client, db, started, data):
    assert summarize_month(db, "2604").total_assets == data["expected"]["total_assets"]
    html = client.get("/months/2604").text
    for text in ("994,580", "216,580", "882,680", "125,000", "989,580", "2,600"):
        assert text in html
    assert "検算が合いません" not in html
    assert client.get("/").url.path == "/months/2604/entry"


def test_指定した口座の残高推移を表示する(client, started):
    html = client.get(f"/months/2604?account={C['f']}").text
    assert "53,100" in html
    # 知らないコードでもエラーにせず、いずれかの口座を表示する
    assert client.get("/months/2604?account=zz").status_code == 200


def test_仮保存した伝票を直して確定する(client, db, started):
    draft = {"date": "4/9", "confirm": False,
             "lines": [{"debit_code": C["4"], "debit_note": "未着", "credit_code": C["f"]}]}
    slip_id = client.post("/api/months/2604/slips", json=draft).json()["id"]
    assert "仮の伝票が 1 件" in client.get("/months/2604").text
    assert client.put(f"/api/slips/{slip_id}", json=one()).status_code == 200
    assert next(s for s in list_slips(db, "2604") if s.id == slip_id).status == "confirmed"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (one(credit="zz"), "科目が見つかりません"),
        ({**one(), "date": "2/30"}, "読み取れません"),
        ({"date": "4/3", "lines": [{"debit_code": C["4"], "debit_amount": 5}]}, "一致しません"),
        (one(amount=-1), "形式"),
        (one(amount=10**20), "形式"),
        (one(debit="21"), "繰越"),
    ],
)
def test_保存できない理由を返し何も残さない(client, db, started, body, message):
    before = list_slips(db, "2604")
    r = client.post("/api/months/2604/slips", json=body)
    assert r.status_code == 422
    assert message in r.json()["message"]
    assert list_slips(db, "2604") == before


def test_所属月の外の日付は保存した上で知らせる(client, started):
    assert client.post("/api/months/2604/slips", json=one()).json()["notice"] == ""
    r = client.post("/api/months/2604/slips", json={**one(), "date": "5/3"})
    assert r.status_code == 200 and "外です" in r.json()["notice"]


def test_伝票を削除する(client, db, started):
    slip_id = client.post("/api/months/2604/slips", json=one()).json()["id"]
    count = len(list_slips(db, "2604"))
    assert client.delete(f"/api/slips/{slip_id}").status_code == 200
    assert len(list_slips(db, "2604")) == count - 1
    assert client.put(f"/api/slips/{slip_id}", json=one()).status_code == 422


def test_開始残高は専用の画面だけで直せる(client, db, started, data):
    opening = next(s for s in list_slips(db, "2604") if s.kind == "opening")
    for r in (client.delete(f"/api/slips/{opening.id}"),
              client.put(f"/api/slips/{opening.id}", json=one())):
        assert r.status_code == 422 and "開始残高" in r.json()["message"]
    balances = {**data["opening"], C["b"]: 500_001}
    client.put("/api/opening", json={"yymm": "2604", "balances": balances})
    assert summarize_month(db, "2604").total_assets == 994_581
    assert 'value="500,001"' in client.get("/opening").text


def test_翌月を作ると最新月の画面に移る(client, db, started):
    r = client.post("/months/next")
    assert r.url.path == "/months/2605"
    assert list_months(db) == ["2604", "2605"]
    assert "994,580" in r.text


def test_定型仕訳を登録すると翌月に入る(client, started):
    r = client.post("/api/recurring", json={
        "debit_code": C["1"], "debit_note": "生活費", "amount": 30000, "credit_code": C["b"]})
    assert r.status_code == 200
    html = client.post("/months/next").text
    assert "定型仕訳が 1 件" in html and "4/30" in html
    # 仕訳のある月には、削除のボタンを出さない
    assert "この月を削除" not in html
    assert client.delete("/api/months/2605").status_code == 422


def test_間違えて作った空の月を削除できる(client, db, started):
    assert "この月を削除" in client.post("/months/next").text
    assert client.delete("/api/months/2605").status_code == 200
    assert list_months(db) == ["2604"]


def test_科目を直すと画面の名称が変わる(client, started):
    body = {"name": "メイン銀行", "input_key": "x", "sort_order": 220, "is_active": True}
    assert client.put(f"/api/accounts/{C['b']}", json=body).status_code == 200
    assert "メイン銀行" in client.get("/months/2604").text
    r = client.post("/api/accounts", json={"name": "銀行X", "category": "asset", "input_key": "x"})
    assert r.status_code == 422 and "メイン銀行" in r.json()["message"]
    assert client.post("/api/accounts", json={"name": "繰越2", "category": "carryover"}).status_code == 422


def test_画面からバックアップして復元する(client, db, started):
    client.post("/api/backups")
    (name,) = [p.name for p in (client.db_path.parent / "backup").iterdir()]
    assert name in client.get("/backup").text
    count = len(list_slips(db, "2604"))
    client.post("/api/months/2604/slips", json=one())
    assert client.post(f"/api/backups/{name}/restore").status_code == 200
    assert len(list_slips(db, "2604")) == count
    assert client.post("/api/backups/nothing.db/restore").status_code == 422


def test_最初の月がなくてもマスタとバックアップを開ける(client):
    assert client.get("/master").status_code == 200
    assert client.get("/backup").status_code == 200


def test_開始残高は前月末の仕訳より先に並ぶ(db, started):
    assert [s.kind for s in list_slips(db, "2604")][:2] == ["opening", "normal"]


def test_ない月は404になる(client, started):
    assert client.get("/months/2699").status_code == 404
    assert client.get("/months/2605/entry").status_code == 404
    assert client.post("/api/months/2605/slips", json=one()).status_code == 404


def test_摘要に書いたHTMLは文字として表示する(client, started):
    body = one()
    body["lines"][0]["debit_note"] = "<script>alert('x')</script>\"'"
    client.post("/api/months/2604/slips", json=body)
    for path in ("/months/2604", "/months/2604/entry", "/months/2604/slips"):
        assert "<script>alert" not in client.get(path).text


def test_ほかのサイトからは操作できない(client, db, started):
    before = list_months(db)
    r = client.post("/months/next", headers={"Origin": "https://example.com"})
    assert r.status_code == 403
    assert list_months(db) == before
    assert client.get("/", headers={"Host": "example.com"}).status_code == 400


def test_外部への通信を禁じる指定を付ける(client, started):
    r = client.get("/months/2604/entry")
    assert r.headers["content-security-policy"].startswith("default-src 'self'")
    assert "https://" not in r.text
    assert client.get("/static/entry.js").headers["content-type"].startswith("text/javascript")


def test_版の違うDBでは起動しない(db_path, db):
    db.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="新しい版"):
        prepare_database(db_path)


PAY = {"kind": "salary", "pay_date": "4/20", "deposit_code": C["u"],
       "items": {I["給料"]: 300_000, I["所得税"]: 50_000}}


def test_給与明細を保存すると貯蓄率が出て二重の記帳を知らせる(client, db, started):
    # 検算データには、手入力の給与 250,000 円がすでにある
    r = client.put("/api/months/2604/payslips", json=PAY)
    assert r.status_code == 200 and "二重" in r.json()["message"]
    manual = next(s for s in list_slips(db, "2604") if s.lines[0].debit_note == "給与"
                  and s.payslip_id is None)
    client.delete(f"/api/slips/{manual.id}")
    assert "二重" not in client.put("/api/months/2604/payslips", json=PAY).json()["message"]
    s = summarize_month(db, "2604")
    assert s.total_assets == 994_580
    for path in ("/months/2604", "/overview"):
        assert "86.6%" in client.get(path).text


@pytest.mark.parametrize("change", [
    {"pay_date": ""}, {"items": {}}, {"items": {"x": 1}}, {"items": {999: 1}}, {"deposit_code": C["f"]}, {"kind": "x"},
])
def test_不完全な給与明細は保存しない(client, db, started, change):
    assert client.put("/api/months/2604/payslips", json={**PAY, **change}).status_code == 422
    assert summarize_month(db, "2604").take_home is None


def test_給与明細の項目を画面から足して使う(client, db, started):
    r = client.post("/api/payslip-items", json={"section": "taxable", "name": "在宅手当"})
    assert r.status_code == 200
    (item,) = [i for i in list_items(db) if i.name == "在宅手当"]
    assert "在宅手当" in client.get("/master").text
    assert client.get("/months/2604/payslips").text.count("在宅手当") == 2  # 給与と賞与
    pay = {**PAY, "items": {**PAY["items"], item.id: 1_234}}
    assert client.put("/api/months/2604/payslips", json=pay).status_code == 200
    url = f"/api/payslip-items/{item.id}"
    change = {"name": "在宅手当", "sort_order": 5, "is_active": False}
    assert client.put(url, json=change).status_code == 200
    # 使用停止にしても、金額のある明細には残る。残さないと、次の保存で消えてしまう
    html = client.get("/months/2604/payslips").text
    assert html.count("在宅手当") == 1 and "1,234" in html
    assert client.delete(url).status_code == 422


def test_一覧の前年同月比と期間の絞り込み(client, db, started):
    for _ in range(12):
        client.post("/months/next")
    line = {"debit_code": C["b"], "debit_amount": 1_234, "credit_amount": 1_234,
            "credit_code": C["23"]}
    client.post("/api/months/2704/slips", json={"date": "4/1", "lines": [line]})
    html = client.get("/overview").text
    assert "+1,234" in html and "2026年4月" in html
    recent = client.get("/overview?range=12").text
    # 表示を絞っても、前年同月比は隠れた月と比べる
    assert "+1,234" in recent and "2026年4月" not in recent
    assert client.get("/overview?range=abc").status_code == 200


def test_口座残高は最新月を表示する(client, started):
    client.post("/months/next")
    html = client.get("/balances").text
    assert "2026年5月の口座残高" in html
    for text in ("530,080", "350,000", "13,100", "994,580"):
        assert text in html


def test_最初の月がなくても一覧と口座残高を開ける(client):
    for path in ("/overview", "/balances"):
        assert "開始残高を入力する" in client.get(path).text


def test_サブスクの登録から支払いまで(client):
    body = {"service": "動画", "status": "active", "cycle_months": 12, "amount": 5_900,
            "last_paid_on": "2020-01-31", "card_code": C["f"]}
    assert client.post("/api/subscriptions", json=body).status_code == 200
    html = client.get("/subscriptions").text
    for text in ("動画", "492", "5,900", "2021/01/31", "日過ぎ", "overdue", "カード甲"):
        assert text in html
    assert "2021/01/31" in client.post("/api/subscriptions/1/paid").json()["message"]
    assert client.get("/subscriptions?edit=1").text.count("「動画」を直す") == 1
    client.put("/api/subscriptions/1", json={**body, "status": "ended"})
    html = client.get("/subscriptions").text
    assert "終了" in html and "overdue" not in html
    for bad in ({"cycle_months": 0}, {"service": " "}, {"last_paid_on": "2026-02-30"}):
        assert client.post("/api/subscriptions", json={**body, **bad}).status_code == 422


def test_通勤経路を登録して記帳する(client, db, started):
    route = {"name": "自宅 ⇔ 会社", "ic_fare": 400, "card_fare": 500,
             "ic_code": C["s"], "card_code": C["f"]}
    assert "通勤を記帳" not in client.get("/months/2604/entry").text
    assert client.post("/api/routes", json=route).status_code == 200
    assert "通勤を記帳" in client.get("/months/2604/entry").text
    count = len(list_slips(db, "2604"))
    url = "/api/months/2604/commutes"
    message = client.post(url, json={"route_id": 1, "dates": "6 7"}).json()["message"]
    # 4/6 の通勤は検算データにある
    assert "2 日分" in message and "4/6 には通勤がすでに" in message
    assert len(list_slips(db, "2604")) == count + 4
    # 1 つでも読み取れない日があれば、何も作らない
    assert client.post(url, json={"route_id": 1, "dates": "8 31"}).status_code == 422
    assert len(list_slips(db, "2604")) == count + 4


def test_通勤と入金先は前回と同じ科目を初期値にする(client, started):
    def selected(path):
        return re.findall(r'<option value="(\d+)" selected>', client.get(path).text)

    assert selected("/months/2604/payslips") == [] and selected("/master") == []
    client.put("/api/months/2604/payslips", json={**PAY, "deposit_code": C["b"]})
    assert selected("/months/2604/payslips") == [str(C["b"])] * 2  # 給与と賞与
    route = {"name": "甲 ⇔ 乙", "ic_fare": 400, "card_fare": 500,
             "ic_code": C["s"], "card_code": C["f"]}
    client.post("/api/routes", json=route)
    assert selected("/master") == [str(C["s"]), str(C["f"])] * 2  # 登録した行と、新しい行


def test_運賃のある側の支払元だけを選べばよい(client, db):
    card_only = {"name": "甲 ⇔ 乙", "card_fare": 500, "card_code": C["f"]}
    assert client.post("/api/routes", json=card_only).status_code == 200
    (route,) = list_routes(db)
    assert (route.ic_fare, route.card_fare, route.card_code) == (0, 500, C["f"])
    r = client.post("/api/routes", json={**card_only, "name": "甲 ⇔ 丙", "ic_fare": 400})
    assert r.status_code == 422 and "支払元" in r.json()["message"]


def test_一覧に足した列と最下行(client, started):
    html = client.get("/overview").text
    for text in ("当月支給計", "現金割合", "投信割合", "87.4%", "12.6%", "日用品費", "平均", "<span>合計</span> 5,000"):
        assert text in html, text


def test_要確認のサブスクは日付も警告も出さない(client):
    body = {"service": "動画", "status": "active", "cycle_months": 12, "amount": 5_900,
            "last_paid_on": "2020-01-31", "renewal_unknown": True}
    assert client.post("/api/subscriptions", json=body).status_code == 200
    html = client.get("/subscriptions").text
    assert "<td>要確認</td>" in html
    for text in ("2021/01/31", "日過ぎ", "overdue", "支払済みにする"):
        assert text not in html
    assert client.post("/api/subscriptions/1/paid").status_code == 422
    client.put("/api/subscriptions/1", json={**body, "renewal_unknown": False})
    assert "2021/01/31" in client.get("/subscriptions").text
