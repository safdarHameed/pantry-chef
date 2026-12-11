"""The Relate store.

Pantry Chef keeps everything (recipes, ingredients, what they're made with,
allergens, diets, swaps, your household and your kitchen) in ONE single-file
Relate store: `data/pantry.rl`. It's committed to the repo, so judges can open
the exact graph the app runs on.

A Relate connection belongs to the thread that opened it, and a single-file
store has one writer. The web server therefore funnels every graph call through
one dedicated thread (`run`) that owns the connection.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import relate

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIR = REPO_ROOT / "data" / "source"
DEFAULT_DB = REPO_ROOT / "data" / "pantry.rl"


def db_path() -> Path:
    return Path(os.environ.get("PANTRY_CHEF_DB", DEFAULT_DB))


def connect(path: Path | str | None = None, read_only: bool = False):
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    return relate.connect(str(p), read_only=read_only)


def rows(conn, query: str, params: dict | None = None) -> list[dict]:
    """Run Cypher and return plain dicts."""
    return [r.data() if hasattr(r, "data") else dict(r) for r in conn.execute(query, params or {})]


def one(conn, query: str, params: dict | None = None) -> dict | None:
    r = rows(conn, query, params)
    return r[0] if r else None


class Store:
    """Owns the single Relate connection on one worker thread."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else db_path()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate")
        self._local = threading.local()

    def _conn(self):
        if getattr(self._local, "conn", None) is None:
            self._local.conn = connect(self.path)
        return self._local.conn

    def run(self, fn: Callable[..., Any], *args, **kwargs) -> Any:
        """Run fn(conn, *args) on the graph thread and wait for the result."""
        return self._pool.submit(lambda: fn(self._conn(), *args, **kwargs)).result()

    def close(self) -> None:
        def _close():
            c = getattr(self._local, "conn", None)
            if c is not None:
                c.close()
                self._local.conn = None
        self._pool.submit(_close).result()
        self._pool.shutdown()
