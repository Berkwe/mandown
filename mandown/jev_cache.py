"""Persistent, credential-free Jev scores and portable seed snapshots.

Only successful scores are stored. SQLite provides atomic writes across processes;
striped locks coalesce identical concurrent requests within a Python process.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_TTL = 30 * 24 * 60 * 60
_LOCKS = [threading.RLock() for _ in range(64)]
_DEFAULT_CACHE_LOCK = threading.Lock()
_DEFAULT_CACHES: dict[Path, "JevCache"] = {}


def comparison_lock(key: str):
    return _LOCKS[int(key[:8], 16) % len(_LOCKS)]


def default_cache() -> "JevCache | None":
    """MANDOWN_JEV_CACHE=off disables caching; otherwise it is an SQLite path."""
    configured = os.environ.get("MANDOWN_JEV_CACHE")
    if configured == "off":
        return None
    root = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
    target = Path(configured) if configured else root / "mandown" / "jev.sqlite3"
    cached = _DEFAULT_CACHES.get(target)
    if cached is not None:
        return cached
    with _DEFAULT_CACHE_LOCK:
        cached = _DEFAULT_CACHES.get(target)
        if cached is None:
            cached = JevCache(target)
            _DEFAULT_CACHES[target] = cached
        return cached


class JevCache:
    def __init__(self, path: str | Path, *, ttl: float = DEFAULT_TTL):
        if not math.isfinite(ttl) or ttl <= 0:
            raise ValueError("Cache TTL must be positive and finite")
        self.path = Path(path)
        self.ttl = ttl
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self._finalizer = weakref.finalize(self, self._close_all, self._conns)

    @staticmethod
    def _close_all(conns: list[sqlite3.Connection]) -> None:
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        conns.clear()

    def _get_connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        inode: int | None = getattr(self._local, "inode", None)
        if conn is not None:
            try:
                cur_inode = self.path.stat().st_ino
                if cur_inode == inode:
                    return conn
            except OSError:
                pass
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS scores "
                "(key TEXT PRIMARY KEY, probability REAL, model TEXT, created REAL)"
            )
        self._local.conn = conn
        try:
            self._local.inode = self.path.stat().st_ino
        except OSError:
            self._local.inode = None
        with self._conns_lock:
            self._conns.append(conn)
        return conn

    @contextmanager
    def _connect(self):
        connection = self._get_connection()
        with connection:
            yield connection

    @staticmethod
    def _valid(row: dict[str, Any]) -> bool:
        return (
            isinstance(row, dict)
            and isinstance(row.get("key"), str)
            and len(row["key"]) == 64
            and all(c in "0123456789abcdef" for c in row["key"])
            and type(row.get("probability")) in (float, int)
            and math.isfinite(row["probability"])
            and 0 <= row["probability"] <= 1
            and isinstance(row.get("model"), str)
            and type(row.get("created")) in (float, int)
            and math.isfinite(row["created"])
            and 0 < row["created"] <= time.time()
        )

    def get(self, key: str) -> dict[str, Any] | None:
        connection = self._get_connection()
        record = connection.execute(
            "SELECT probability, model, created FROM scores WHERE key=?", (key,)
        ).fetchone()
        if record is None:
            return None
        row = dict(zip(("probability", "model", "created"), record))
        row["key"] = key
        if not self._valid(row) or time.time() - row["created"] >= self.ttl:
            return None
        return row

    def put(self, key: str, result: dict[str, Any]) -> None:
        if result.get("status") != "ok":
            return
        row = {
            "key": key,
            "probability": result.get("probability"),
            "model": result.get("model"),
            "created": time.time(),
        }
        self._store([row])

    def _store(self, rows: list[dict[str, Any]]) -> None:
        if not all(self._valid(row) for row in rows):
            raise ValueError("Invalid cache score")
        with self._connect() as connection:
            connection.executemany(
                "INSERT INTO scores VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "probability=excluded.probability, model=excluded.model, created=excluded.created "
                "WHERE excluded.created > scores.created",
                [(r["key"], r["probability"], r["model"], r["created"]) for r in rows],
            )

    def export_seed(self, destination: str | Path) -> int:
        """Export live scores only: no records, API responses, keys or usage data."""
        with self._connect() as connection:
            records = connection.execute(
                "SELECT key, probability, model, created FROM scores ORDER BY key"
            ).fetchall()
        rows = [dict(zip(("key", "probability", "model", "created"), r)) for r in records]
        rows = [r for r in rows if self._valid(r) and time.time() - r["created"] < self.ttl]
        Path(destination).write_text(
            json.dumps({"version": SCHEMA_VERSION, "scores": rows}, indent=2) + "\n",
            encoding="utf-8",
        )
        return len(rows)

    def import_seed(self, source: str | Path) -> int:
        """Import an explicitly chosen trusted snapshot, preserving score timestamps."""
        payload = json.loads(Path(source).read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or payload.get("version") != SCHEMA_VERSION
            or not isinstance(payload.get("scores"), list)
        ):
            raise ValueError("Unsupported cache seed")
        rows = payload["scores"]
        if not all(self._valid(row) for row in rows):
            raise ValueError("Invalid cache seed score")
        rows = [r for r in rows if time.time() - r["created"] < self.ttl]
        self._store(rows)
        return len(rows)
