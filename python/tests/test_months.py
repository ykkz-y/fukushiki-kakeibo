"""月次と開始残高。"""

import sqlite3

import pytest
from conftest import C, prepare_test_database

from kakeibo.db import connect
from kakeibo.months import create_first_month, create_next_month, list_months, next_yymm
from kakeibo.summary import summarize_month


@pytest.mark.parametrize(("yymm", "expected"), [("2604", "2605"), ("2612", "2701")])
def test_翌月(yymm, expected):
    assert next_yymm(yymm) == expected


def test_年をまたいで月を作れる(conn):
    create_first_month(conn, "2612", {C["b"]: 100})
    assert create_next_month(conn) == "2701"
    assert list_months(conn) == ["2612", "2701"]
    assert summarize_month(conn, "2701").row(C["b"]).opening == 100


def test_最初の月は一度しか作れない(conn):
    create_first_month(conn, "2604", {})
    with pytest.raises(ValueError, match="すでに"):
        create_first_month(conn, "2603", {})


def test_負債が多い開始残高も貸借が合う(conn):
    create_first_month(conn, "2604", {C["b"]: 100, C["f"]: 300})
    s = summarize_month(conn, "2604")
    assert s.total_assets == -200
    assert s.row(C["21"]).closing == -200
    assert s.check_difference == 0


def test_費用に開始残高は入れられない(conn):
    with pytest.raises(ValueError, match="資産と負債だけ"):
        create_first_month(conn, "2604", {C["4"]: 100})
    assert list_months(conn) == []  # 月の行も残らない


@pytest.mark.parametrize("yymm", ["2613", "2600", "26-4", "202604"])
def test_不正な月は作れない(conn, yymm):
    with pytest.raises(sqlite3.IntegrityError, match="yymm"):
        create_first_month(conn, yymm, {})


def test_ファイルに保存して開き直せる(tmp_path):
    path = tmp_path / "test.db"
    prepare_test_database(path)
    first = connect(path)
    create_first_month(first, "2604", {C["b"]: 100})
    first.close()
    second = connect(path)
    assert summarize_month(second, "2604").row(C["b"]).closing == 100
    second.close()
