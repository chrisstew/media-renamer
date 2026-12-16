"""Local SQLite store: TMDB response cache, the matches you chose by hand, and the undo journal."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key        TEXT PRIMARY KEY,
    body       TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS choices (
    key        TEXT PRIMARY KEY,   -- e.g. "movie|dune|2021" or "tv|the expanse|"
    kind       TEXT NOT NULL,      -- "movie" | "tv"
    tmdb_id    INTEGER NOT NULL,
    chosen_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    item_id    TEXT PRIMARY KEY,   -- what to do with a duplicate: "replace" | "keep"
    choice     TEXT NOT NULL,
    decided_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS destinations (
    item_id    TEXT PRIMARY KEY,   -- the library folder you picked for an inbox item
    root       TEXT NOT NULL,
    chosen_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  REAL NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'apply',   -- apply | cleanup
    finished_at REAL,
    undone_at   REAL
);
CREATE TABLE IF NOT EXISTS moves (
    run_id  INTEGER NOT NULL REFERENCES runs(id),
    seq     INTEGER NOT NULL,
    source  TEXT NOT NULL,
    target  TEXT NOT NULL,
    kind    TEXT NOT NULL,
    size    INTEGER NOT NULL,
    state   TEXT NOT NULL,   -- pending | done | failed | undone | undo_failed
    error   TEXT,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS created_dirs (
    run_id  INTEGER NOT NULL REFERENCES runs(id),
    path    TEXT NOT NULL,
    PRIMARY KEY (run_id, path)
);
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            # Databases made before cleanup runs existed lack runs.kind.
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(runs)")}
            if "kind" not in cols:
                self._db.execute("ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'apply'")
            self._db.commit()

    # --- cache -------------------------------------------------------------
    def cache_get(self, key: str, max_age_s: float) -> object | None:
        with self._lock:
            row = self._db.execute(
                "SELECT body, fetched_at FROM http_cache WHERE key = ?", (key,)
            ).fetchone()
        if row and time.time() - row[1] <= max_age_s:
            return json.loads(row[0])
        return None

    def cache_put(self, key: str, value: object) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO http_cache (key, body, fetched_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), time.time()),
            )
            self._db.commit()

    # --- choices -----------------------------------------------------------
    def get_choice(self, key: str) -> int | None:
        with self._lock:
            row = self._db.execute("SELECT tmdb_id FROM choices WHERE key = ?", (key,)).fetchone()
        return int(row[0]) if row else None

    def set_choice(self, key: str, kind: str, tmdb_id: int) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO choices (key, kind, tmdb_id, chosen_at) VALUES (?, ?, ?, ?)",
                (key, kind, tmdb_id, time.time()),
            )
            self._db.commit()

    def forget_choice(self, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM choices WHERE key = ?", (key,))
            self._db.commit()

    # --- duplicate decisions -------------------------------------------------
    def get_decision(self, item_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT choice FROM decisions WHERE item_id = ?", (item_id,)).fetchone()
        return row[0] if row else None

    def set_decision(self, item_id: str, choice: str | None) -> None:
        if choice is None:
            self._exec("DELETE FROM decisions WHERE item_id = ?", (item_id,))
        else:
            self._exec(
                "INSERT OR REPLACE INTO decisions (item_id, choice, decided_at) VALUES (?, ?, ?)",
                (item_id, choice, time.time()),
            )

    # --- destination folders ---------------------------------------------------
    def get_destination(self, item_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT root FROM destinations WHERE item_id = ?", (item_id,)).fetchone()
        return row[0] if row else None

    def set_destination(self, item_id: str, root: str | None) -> None:
        if root is None:
            self._exec("DELETE FROM destinations WHERE item_id = ?", (item_id,))
        else:
            self._exec(
                "INSERT OR REPLACE INTO destinations (item_id, root, chosen_at) VALUES (?, ?, ?)",
                (item_id, root, time.time()),
            )

    # --- journal -----------------------------------------------------------
    def start_run(self, kind: str = "apply") -> int:
        with self._lock:
            cur = self._db.execute("INSERT INTO runs (started_at, kind) VALUES (?, ?)", (time.time(), kind))
            self._db.commit()
            return int(cur.lastrowid)

    def finish_run(self, run_id: int) -> None:
        self._exec("UPDATE runs SET finished_at = ? WHERE id = ?", (time.time(), run_id))

    def mark_run_undone(self, run_id: int) -> None:
        self._exec("UPDATE runs SET undone_at = ? WHERE id = ?", (time.time(), run_id))

    def add_move(self, run_id: int, seq: int, source: str, target: str, kind: str, size: int) -> None:
        self._exec(
            "INSERT INTO moves (run_id, seq, source, target, kind, size, state) VALUES (?, ?, ?, ?, ?, ?, 'pending')",
            (run_id, seq, source, target, kind, size),
        )

    def set_move_state(self, run_id: int, seq: int, state: str, error: str | None = None) -> None:
        self._exec(
            "UPDATE moves SET state = ?, error = ? WHERE run_id = ? AND seq = ?", (state, error, run_id, seq)
        )

    def add_created_dir(self, run_id: int, path: str) -> None:
        self._exec("INSERT OR IGNORE INTO created_dirs (run_id, path) VALUES (?, ?)", (run_id, path))

    def created_dirs(self, run_id: int) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT path FROM created_dirs WHERE run_id = ?", (run_id,)).fetchall()
        return [r[0] for r in rows]

    def run_moves(self, run_id: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, source, target, kind, size, state, error FROM moves WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
        keys = ("seq", "source", "target", "kind", "size", "state", "error")
        return [dict(zip(keys, r)) for r in rows]

    def runs(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """SELECT r.id, r.kind, r.started_at, r.finished_at, r.undone_at,
                          SUM(m.state = 'done'), SUM(m.state IN ('failed', 'undo_failed')),
                          SUM(m.state = 'undone'), SUM(m.kind = 'video'), COUNT(m.seq)
                   FROM runs r LEFT JOIN moves m ON m.run_id = r.id
                   GROUP BY r.id ORDER BY r.id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        keys = ("id", "kind", "started_at", "finished_at", "undone_at", "done", "failed", "undone", "videos", "files")
        return [
            {k: (v or 0) if k not in ("kind", "finished_at", "undone_at") else v for k, v in zip(keys, r)}
            for r in rows
        ]

    def _exec(self, sql: str, params: tuple) -> None:
        with self._lock:
            self._db.execute(sql, params)
            self._db.commit()
