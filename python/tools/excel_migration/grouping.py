"""仕訳の行を、伝票（貸借が一致する組）にまとめる。

Excel には組を示す列がないので、貸借の差が打ち消し合う行を探す。
候補が 1 通りに決まるときだけ自動で決め、残りは利用者に任せる。
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from itertools import combinations

from excel_migration.workbook import ImportProblem, Row

MAX_GROUP = 5  # 1 組の行数の上限。増やすと、偶然打ち消し合う組が増える


@dataclass(frozen=True)
class Decision:
    """利用者が決めた組。日付が違う行をまとめるときは date_row の日付を使う。"""

    sheet: str
    rows: tuple[int, ...]
    date_row: int


@dataclass
class Grouping:
    groups: list[tuple[Row, ...]] = field(default_factory=list)
    unresolved: list[Row] = field(default_factory=list)
    drafts: list[Row] = field(default_factory=list)  # 金額が両方とも空の仮置き行


def group_rows(rows: Sequence[Row], decisions: Sequence[Decision] = ()) -> Grouping:
    """1 か月分の行を組に分ける。組は、先頭の行の順に並べて返す。"""
    result = Grouping()
    by_no = {row.no: row for row in rows}
    for d in decisions:
        if d.date_row not in d.rows or not set(d.rows) <= set(by_no):
            raise ImportProblem(f"{d.sheet}：決めた組の行が、今の Excel にありません {d.rows}")
        group = tuple(by_no.pop(no) for no in sorted(d.rows))
        if sum(r.difference for r in group):
            raise ImportProblem(f"{d.sheet}：決めた組の貸借が一致しません {d.rows}")
        day = next(r.date for r in group if r.no == d.date_row)
        result.groups.append(tuple(replace(r, date=day) for r in group))

    rest: dict[str, list[Row]] = defaultdict(list)
    for row in by_no.values():
        if row.debit_amount is None and row.credit_amount is None:
            result.drafts.append(row)  # 組の推定に混ぜると、同じ日の行まで決まらなくなる
        elif row.complete:
            result.groups.append((row,))
        else:
            rest[row.date].append(row)
    # 1 つの組の中で日付は同じ、という決まりを使い、同じ日付の中だけで探す
    for same_day in rest.values():
        groups = _only_partition(same_day)
        if groups is None:
            result.unresolved += same_day
        else:
            result.groups += groups
    tidied = sorted((_tidy(g) for g in result.groups), key=lambda g: g[0].no)
    result.groups = [g for g in tidied if all(map(_paired, g))]
    result.unresolved += [r for g in tidied if not all(map(_paired, g)) for r in g]
    return result


def _only_partition(rows: Sequence[Row]) -> list[tuple[Row, ...]] | None:
    """全部の行を貸借の合う組に分ける方法が 1 通りだけなら、それを返す。"""
    found: list[list[tuple[Row, ...]]] = []

    def search(left: tuple[Row, ...], chosen: list[tuple[Row, ...]]) -> None:
        if len(found) > 1:
            return
        if not left:
            found.append(list(chosen))
            return
        first, others = left[0], left[1:]
        for size in range(1, min(MAX_GROUP, len(left)) + 1):
            for more in combinations(others, size - 1):
                group = (first, *more)
                if _balanced(group):
                    search(tuple(r for r in others if r not in more), [*chosen, group])

    search(tuple(rows), [])
    return found[0] if len(found) == 1 else None


def _balanced(group: tuple[Row, ...]) -> bool:
    """貸借が一致し、それ以上小さい組に分けられない。"""
    # ここに来るのは 1 行で完結しない行だけなので、1 行の組は認めない
    if len(group) == 1 or sum(r.difference for r in group) != 0:
        return False
    return not any(
        sum(r.difference for r in part) == 0
        for size in range(1, len(group))
        for part in combinations(group, size)
    )


def _paired(row: Row) -> bool:
    """科目と金額が、借方も貸方も「両方ある」か「両方ない」。"""
    return (row.debit_key is None) == (row.debit_amount is None) and (
        (row.credit_key is None) == (row.credit_amount is None)
    )


def _tidy(group: tuple[Row, ...]) -> tuple[Row, ...]:
    """2 行目以降に、金額がなく科目だけ書かれた貸方があれば、科目を空ける。

    同じ支払元を繰り返し書いただけの行で、DB は科目と金額の片方だけの明細を受け付けない。
    組の中のほかの行と同じ科目のときに限る。違う科目なら書き漏れかもしれない。
    """
    paid = {r.credit_key for r in group if r.credit_amount is not None}
    return tuple(
        replace(r, credit_key=None)
        if r.credit_amount is None and r.credit_key in paid else r
        for r in group
    )
