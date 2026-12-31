from conftest import C, L, simple

from kakeibo.ledger import account_ledger, note_suggestions
from kakeibo.slips import create_slip


def test_残高推移の最後は月末の残高になる(conn, slip_ids):
    rows = account_ledger(conn, C["b"], "asset", "2604", 500_000)
    assert [r.balance for r in rows] == [600_000, 570_000, 530_000, 530_100, 530_085, 530_080]
    assert (rows[0].note, rows[0].increase, rows[0].decrease) == ("振替", 100_000, 0)
    assert rows[2].note == "カード引落し"


def test_負債は利用で増え引落しで減る(conn, slip_ids):
    rows = account_ledger(conn, C["f"], "liability", "2604", 40_000)
    assert [(r.increase, r.decrease, r.balance) for r in rows] == [
        (2_600, 0, 42_600), (500, 0, 43_100), (10_000, 0, 53_100), (0, 40_000, 13_100),
    ]
    assert rows[1].note == "通勤"  # 摘要のない 2 行目は、同じ伝票の摘要を使う


def test_摘要の候補は新しい順で科目の組ごとに分かれる(conn, slip_ids):
    create_slip(conn, "2604", "2026-04-28", [L("6", "スーパー", 500, 500, "", "c")])
    found = [
        (n.debit_code, n.credit_code) for n in note_suggestions(conn)
        if n.side == "debit" and n.note == "スーパー"
    ]
    assert found == [(C["6"], C["c"]), (C["4"], C["f"]), (C["5"], None)]


def test_同じ組み合わせの候補は1つにまとめる(conn, slip_ids):
    for _ in range(3):
        create_slip(conn, "2604", "2026-04-28", [L("4", "スーパー", 1, 1, "", "f")])
    create_slip(conn, "2604", "2026-04-29", simple("4", 1, "f"))  # 摘要なしは候補にしない
    notes = [n for n in note_suggestions(conn) if n.side == "debit"]
    assert sum(n.debit_code == C["4"] for n in notes) == 1
