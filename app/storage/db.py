"""数据库连接、迁移与事务。

* 启用 WAL、外键约束、busy_timeout。
* 迁移前自动备份，迁移失败回滚。
* 提供 ``Database.transaction()`` 上下文，避免半写状态。
* 使用 ``check_same_thread=False`` 并让每个线程各自持有连接，
  因为后台任务线程需要写入 jobs 表。
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from .migrations import LATEST_VERSION, MIGRATIONS
from .paths import ensure_dir


def utc_now() -> str:
    """统一时间戳：UTC ISO8601，秒精度。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def utc_now_local() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


class Database:
    """轻量连接管理器（非 ORM）。"""

    def __init__(self, path: Path, *, backup_dir: Path | None = None) -> None:
        self.path = Path(path)
        self.backup_dir = Path(backup_dir) if backup_dir else self.path.parent / "backups"
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._migrated = False

    # ---------------------------------------------------------------- 连接
    def _new_connection(self) -> sqlite3.Connection:
        ensure_dir(self.path.parent)
        conn = sqlite3.connect(str(self.path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._new_connection()
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    # ---------------------------------------------------------------- 事务
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn
        with self._write_lock:
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                # 已经是事务状态，直接复用
                yield conn
                return
            try:
                yield conn
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self.transaction() as conn:
            return conn.execute(sql, params)

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        with self.transaction() as conn:
            conn.executemany(sql, rows)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    # ---------------------------------------------------------------- 迁移
    def migrate(self, *, force_backup: bool = True) -> int:
        """执行未应用的迁移，返回最终版本号。"""
        if self._migrated:
            return self.current_version()
        ensure_dir(self.path.parent)
        existed = self.path.exists() and self.path.stat().st_size > 0
        applied = set()
        if existed:
            try:
                rows = self.query("SELECT version FROM schema_migrations")
                applied = {int(r["version"]) for r in rows}
            except sqlite3.DatabaseError:
                applied = set()
        pending = [m for m in MIGRATIONS if m.version not in applied]
        if existed and pending and force_backup:
            self.backup(f"pre_migrate_v{pending[0].version}")
        for migration in pending:
            conn = self.conn
            try:
                conn.execute("BEGIN IMMEDIATE")
                for statement in migration.statements:
                    conn.execute(statement)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_migrations(version, name, applied_at) VALUES (?,?,?)",
                    (migration.version, migration.name, utc_now()),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        self._migrated = True
        return self.current_version()

    def current_version(self) -> int:
        try:
            row = self.query_one("SELECT MAX(version) AS v FROM schema_migrations")
        except sqlite3.DatabaseError:
            return 0
        if not row or row["v"] is None:
            return 0
        return int(row["v"])

    def needs_migration(self) -> bool:
        return self.current_version() < LATEST_VERSION

    def backup(self, tag: str = "manual") -> Path | None:
        """数据库热备份（WAL 下使用 sqlite 备份 API）。"""
        if not self.path.exists():
            return None
        ensure_dir(self.backup_dir)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.backup_dir / f"nadeassist-{stamp}-{tag}.db"
        try:
            with sqlite3.connect(str(target)) as dest:
                self.conn.backup(dest)
        except sqlite3.DatabaseError:
            try:
                shutil.copyfile(self.path, target)
            except OSError:
                return None
        return target

    def vacuum(self) -> None:
        self.conn.execute("VACUUM")

    def integrity_check(self) -> str:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"
