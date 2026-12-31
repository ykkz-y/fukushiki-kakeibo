"""通勤経路と、通勤の伝票。"""

from dataclasses import replace

import pytest
from conftest import C, L

from kakeibo.accounts import update_account
from kakeibo.commute import CommuteRoute, create_commute_slips, list_routes, save_route
from kakeibo.months import create_first_month
from kakeibo.slips import list_slips
from kakeibo.summary import summarize_month

ROUTE = CommuteRoute("自宅駅 ⇔ 会社駅", 400, 500, C["s"], C["f"])


@pytest.fixture(autouse=True)
def first_month(conn):
    create_first_month(conn, "2604", {})


def test_検算データの伝票4と5と同じ仕訳になる(conn, data):
    assert create_commute_slips(conn, "2604", save_route(conn, ROUTE), ["2026-04-06"]) == []
    expected = [s for s in data["slips"] if s["no"] in (4, 5)]
    assert [(s.slip_date, list(s.lines)) for s in list_slips(conn, "2604")] == [
        (s["date"], s["lines"]) for s in expected
    ]


def test_複数の日をまとめて作り交通費は残らない(conn):
    create_commute_slips(conn, "2604", save_route(conn, ROUTE), ["2026-04-06", "2026-04-07"])
    s = summarize_month(conn, "2604")
    assert (s.row(C["2"]).closing, s.row(C["3"]).closing) == (1_800, 0)
    assert (s.row(C["s"]).closing, s.row(C["f"]).closing) == (-800, 1_000)


def test_片方だけの運賃なら1行になる(conn):
    route_id = save_route(conn, replace(ROUTE, ic_fare=0))
    create_commute_slips(conn, "2604", route_id, ["2026-04-06"])
    assert list(list_slips(conn, "2604")[0].lines) == [L("3", "通勤", 500, 500, "", "f")]


def test_同じ日に通勤があれば知らせる(conn):
    route_id = save_route(conn, ROUTE)
    create_commute_slips(conn, "2604", route_id, ["2026-04-06"])
    assert create_commute_slips(conn, "2604", route_id, ["2026-04-06", "2026-04-07"]) == ["2026-04-06"]


@pytest.mark.parametrize(
    ("route", "message"),
    [
        (replace(ROUTE, name=" "), "経路名"),
        (replace(ROUTE, ic_fare=0, card_fare=0), "運賃"),
        (replace(ROUTE, name="別の経路", ic_code=C["4"]), "支払元"),
        (ROUTE, "すでにあります"),
    ],
)
def test_使えない経路は登録できない(conn, route, message):
    save_route(conn, ROUTE)
    with pytest.raises(ValueError, match=message):
        save_route(conn, route)
    assert len(list_routes(conn)) == 1


def test_停止した経路では記帳できない(conn):
    route_id = save_route(conn, replace(ROUTE, is_active=False))
    with pytest.raises(ValueError, match="経路を選んで"):
        create_commute_slips(conn, "2604", route_id, ["2026-04-06"])


def test_経路で使っている科目は停止できない(conn):
    save_route(conn, ROUTE)
    with pytest.raises(ValueError, match="通勤経路で使っています"):
        update_account(conn, C["s"], "交通系IC", "s", 320, False)
