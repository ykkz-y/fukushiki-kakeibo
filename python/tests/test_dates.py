import pytest

from kakeibo.dates import is_usual_date, parse_date, parse_dates


@pytest.mark.parametrize(
    ("text", "yymm", "expected"),
    [
        ("4/3", "2604", "2026-04-03"),
        ("4-3", "2604", "2026-04-03"),
        ("403", "2604", "2026-04-03"),
        ("0403", "2604", "2026-04-03"),
        ("3", "2604", "2026-04-03"),
        ("４／３", "2604", "2026-04-03"),
        ("3/31", "2604", "2026-03-31"),
        ("2026/4/3", "2604", "2026-04-03"),
        ("12/31", "2701", "2026-12-31"),  # 前の年になる
        ("1/1", "2612", "2027-01-01"),  # 次の年になる
    ],
)
def test_日付を読み取る(text, yymm, expected):
    assert parse_date(text, yymm) == expected


@pytest.mark.parametrize("text", ["", "abc", "2/30", "13/1", "0", "4/3/1"])
def test_読み取れない日付は理由を示す(text):
    with pytest.raises(ValueError, match="読み取れません"):
        parse_date(text, "2604")


def test_所属月の外の日付を見分ける():
    assert is_usual_date("2026-04-30", "2604")
    assert is_usual_date("2026-03-31", "2604")  # 定型仕訳
    assert not is_usual_date("2026-03-30", "2604")
    assert not is_usual_date("2026-05-01", "2604")


def test_複数の日付をまとめて読み取る():
    assert parse_dates("6 7、4/9,　7", "2604") == ["2026-04-06", "2026-04-07", "2026-04-09"]
    with pytest.raises(ValueError, match="日付を入力"):
        parse_dates("  ", "2604")
    with pytest.raises(ValueError, match="31"):
        parse_dates("6 31", "2604")
