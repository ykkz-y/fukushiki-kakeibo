"""日付の入力と表示。"""

import re
import unicodedata
from datetime import date, timedelta


def parse_date(text: str, yymm: str) -> str:
    """入力された日付を 'YYYY-MM-DD' にする。

    4/3、403、0403、2026/4/3 と、日だけの 3（所属月の 3 日）を受け付ける。
    年を省いたときは、所属月に最も近くなる年を選ぶ。
    2701 で 12/31 と打てば 2026 年になる。
    """
    s = re.sub(r"[-.]", "/", unicodedata.normalize("NFKC", text).strip())
    year, month = 2000 + int(yymm[:2]), int(yymm[2:])
    try:
        if m := re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", s):
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        if re.fullmatch(r"\d{1,2}", s):
            return date(year, month, int(s)).isoformat()
        if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})|(\d{1,2})(\d{2})", s):
            typed_month, day = int(m[1] or m[3]), int(m[2] or m[4])
            nearest = min(
                (year - 1, year, year + 1),
                key=lambda y: abs((y - year) * 12 + typed_month - month),
            )
            return date(nearest, typed_month, day).isoformat()
    except ValueError:
        pass  # 2/30 のような存在しない日付
    raise ValueError(f"日付「{text}」を読み取れません。4/3 のように入力してください")


def parse_dates(text: str, yymm: str) -> list[str]:
    """空白か読点で区切った複数の日付を読み取る。同じ日は 1 つにまとめる。"""
    parts = [p for p in re.split(r"[\s,、，]+", text) if p]
    if not parts:
        raise ValueError("日付を入力してください。6 7 9 のように続けて入力できます")
    return list(dict.fromkeys(parse_date(p, yymm) for p in parts))


def is_usual_date(iso: str, yymm: str) -> bool:
    """所属月の中か、その前月末（定型仕訳の日付）なら True。"""
    return f"{date.fromisoformat(iso):%y%m}" == yymm or iso == previous_month_end(yymm)


def previous_month_end(yymm: str) -> str:
    """前月末の日付。定型仕訳の日付に使う。"""
    first = date(2000 + int(yymm[:2]), int(yymm[2:]), 1)
    return (first - timedelta(days=1)).isoformat()


def short_date(iso: str) -> str:
    """'2026-04-03' を '4/3' にする。"""
    day = date.fromisoformat(iso)
    return f"{day.month}/{day.day}"
