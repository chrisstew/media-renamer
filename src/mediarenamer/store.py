"""Local SQLite store: TMDB response cache and the matches you chose by hand.

Phase 3 adds the undo journal here too.
"""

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
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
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
