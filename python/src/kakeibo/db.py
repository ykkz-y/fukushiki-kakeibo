"""DB への接続とトランザクション。接続は必ずここの connect() で作る。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# src/kakeibo/db.py から見たリポジトリのルート
SHARED_DB_DIR = Path(__file__).resolve().parents[3] / "shared" / "db"

# schema.sql の PRAGMA user_version と同じ値にする
SCHEMA_VERSION = 4
OLDEST_VERSION = 3  # これより前の DB は直せない


def connect(path: str | Path) -> sqlite3.Connection:
    """接続を作る。path に ":memory:" を渡すとメモリ上の DB になる。"""
    # isolation_level=None は、sqlite3 モジュールが裏でトランザクションを
    # 始めないようにする指定。開始と終了は transaction() で明示する。
    # check_same_thread=False は、Web の 1 リクエストの処理が複数のスレッドに
    # またがるため。接続はリクエストごとに作るので、同時に使われることはない。
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # SQLite の外部キーは接続ごとに有効にする必要がある。
    # 未対応の環境ではエラーにならず無視されるので、値を読み返して確かめる。
    conn.execute("PRAGMA foreign_keys = ON")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        conn.close()
        raise RuntimeError("外部キーを有効にできませんでした")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """空の DB にテーブルを作り、科目と給与明細の項目の初期データを入れる。"""
    _run_scripts(conn, ["schema.sql", "seed_accounts.sql", "seed_payslip_items.sql"])


def _run_scripts(conn: sqlite3.Connection, names: list[str]) -> None:
    """全部を 1 つのトランザクションで実行する。失敗したら、始める前の状態に戻す。"""
    scripts = [(SHARED_DB_DIR / name).read_text(encoding="utf-8") for name in names]
    try:
        conn.executescript("BEGIN;\n" + "\n".join(scripts) + "\nCOMMIT;")
    except sqlite3.Error:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def prepare_database(path: Path) -> None:
    """起動時に呼ぶ。DB がなければ作り、古い版なら写しを残してから今の版に直す。"""
    from kakeibo.backup import create_backup  # backup もこのファイルを使うので、ここで読み込む

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        if conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0] == 0:
            init_db(conn)
        if OLDEST_VERSION <= schema_version(conn) < SCHEMA_VERSION:
            create_backup(path, "before-migrate")
        migrate(conn)
    except RuntimeError as e:
        raise RuntimeError(f"{e}\n{path}") from e
    finally:
        conn.close()


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> None:
    """古い版の DB を、中身を残したまま 1 つずつ今の版に上げる。"""
    version = schema_version(conn)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"DB が、このアプリより新しい版です（DB: {version}、アプリ: {SCHEMA_VERSION}）。"
            "アプリを更新してください。"
        )
    if version < OLDEST_VERSION:
        raise RuntimeError(
            f"DB の版が違うため使えません（DB: {version}、直せるのは {OLDEST_VERSION} 以降）。"
        )
    for old in range(version, SCHEMA_VERSION):
        _run_scripts(conn, [f"migrate_{old}_to_{old + 1}.sql"])


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """中の処理を「全部成功」か「何もしなかった」のどちらかにする。

    すでにトランザクションの中なら外側に任せる。小さな処理を組み合わせて、
    1 つの大きなトランザクションにできるようにするため。
    """
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
