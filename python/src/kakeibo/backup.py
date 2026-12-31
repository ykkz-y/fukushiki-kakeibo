"""バックアップと復元。"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kakeibo.db import OLDEST_VERSION, SCHEMA_VERSION, connect, migrate, schema_version

KEEP_AUTO = 30  # 自動バックアップを残す数。手動と復元前のものは消さない


@dataclass(frozen=True)
class Backup:
    name: str
    modified: datetime
    size_kb: int


def backup_dir(db_path: Path) -> Path:
    return db_path.parent / "backup"


def list_backups(db_path: Path) -> list[Backup]:
    """新しい順に返す。フォルダに自分でコピーしたファイルも対象になる。"""
    found = []
    for path in backup_dir(db_path).glob("*.db"):
        stat = path.stat()
        found.append(
            Backup(path.name, datetime.fromtimestamp(stat.st_mtime), stat.st_size // 1024)
        )
    return sorted(found, key=lambda b: (b.modified, b.name), reverse=True)


def create_backup(db_path: Path, kind: str = "manual") -> Path:
    """今の DB の写しを作る。

    ファイルを直接コピーすると、書き込みの途中を写して壊れることがある。
    SQLite のバックアップ機能なら、使用中でも整合の取れた写しになる。
    """
    folder = backup_dir(db_path)
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{kind}-{datetime.now():%Y%m%d-%H%M%S}"
    target, n = folder / f"{base}.db", 2
    while target.exists():
        target, n = folder / f"{base}-{n}.db", n + 1
    # 途中で失敗した写しが一覧に出ないよう、できあがってから正しい名前にする
    partial = target.with_suffix(".tmp")
    partial.unlink(missing_ok=True)
    source, copy = connect(db_path), sqlite3.connect(partial)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    _verify(partial)
    partial.replace(target)
    return target


def auto_backup(db_path: Path) -> None:
    """起動時に呼ぶ。1 日 1 回だけ写しを作り、古い自動バックアップを消す。"""
    folder = backup_dir(db_path)
    if not any(folder.glob(f"auto-{datetime.now():%Y%m%d}-*.db")):
        create_backup(db_path, "auto")
    for old in sorted(folder.glob("auto-*.db"), reverse=True)[KEEP_AUTO:]:
        old.unlink()


def restore_backup(db_path: Path, name: str) -> None:
    """バックアップの内容に戻す。戻す前の状態も写しを残すので、やり直せる。"""
    if name not in {b.name for b in list_backups(db_path)}:
        raise ValueError("バックアップが見つかりません")
    chosen = backup_dir(db_path) / name
    _verify(chosen)
    create_backup(db_path, "before-restore")
    # 古い版の写しは、メモリの上で今の版に直してから戻す。写しのファイルは変えない
    source, staged, live = sqlite3.connect(chosen), connect(":memory:"), connect(db_path)
    try:
        source.backup(staged)
        migrate(staged)
        staged.backup(live)
    finally:
        live.close()
        staged.close()
        source.close()


def _verify(path: Path) -> None:
    """開けて、壊れておらず、今のアプリで使える（か、直せる）版であることを確かめる。"""
    conn = sqlite3.connect(path)
    try:
        ok = (
            conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            and conn.execute("PRAGMA foreign_key_check").fetchone() is None
        )
        version = schema_version(conn)
    except sqlite3.DatabaseError:
        ok, version = False, 0
    finally:
        conn.close()
    if not ok:
        raise ValueError(f"{path.name} は壊れているか、家計簿の DB ではありません")
    if not OLDEST_VERSION <= version <= SCHEMA_VERSION:
        raise ValueError(f"{path.name} は版が違うため使えません（{version}、使えるのは {OLDEST_VERSION}〜{SCHEMA_VERSION}）")
