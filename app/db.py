"""SQLite storage layer.

Every state change that gates a release (matrix correction, flip correction,
order release, destruction confirmation, replacement release) runs inside a
single ``BEGIN IMMEDIATE`` transaction.  SQLite grants the write lock to one
connection at a time, so concurrent mutations take effect strictly in the order
in which they obtain the lock (i.e. in commit order).  The ``events`` table
gives every mutation a monotonically increasing ``seq`` that is used for order
numbers and audit trails.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

DEFAULT_DB_PATH = "./data/cards.db"
_initialized_paths: set[str] = set()
_init_lock = threading.Lock()


def db_path() -> str:
    return os.environ.get("CARD_DB_PATH", DEFAULT_DB_PATH)


def _connect() -> sqlite3.Connection:
    path = db_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 60000")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_transaction() -> Iterator[sqlite3.Connection]:
    """Serialized read-modify-write transaction."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


@contextmanager
def read_transaction() -> Iterator[sqlite3.Connection]:
    """Consistent multi-statement snapshot for query endpoints."""
    conn = _connect()
    try:
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.execute("ROLLBACK")  # read-only
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    paper_no        TEXT PRIMARY KEY,
    front_matrix    TEXT NOT NULL,           -- JSON [[...]], front face up
    back_matrix     TEXT NOT NULL,           -- JSON [[...]], back face up
    flip            TEXT NOT NULL DEFAULT 'undecided',
                                             -- left_right | top_bottom | undecided
    updated_seq     INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- One row per physical card that has left the shop, keyed by its serial.
-- origin_* records what was released; the card's current recorded numbers are
-- always derived from the paper's latest matrix + flip, never frozen here.
CREATE TABLE IF NOT EXISTS issued_cards (
    serial          TEXT PRIMARY KEY,
    paper_no        TEXT NOT NULL REFERENCES papers(paper_no),
    cell            TEXT NOT NULL,           -- front-facing cell id, e.g. R1C2
    order_no        TEXT NOT NULL,
    origin_front    TEXT NOT NULL,
    origin_back     TEXT NOT NULL,
    origin_flip     TEXT NOT NULL,
    issued_seq      INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'out',  -- out | destroyed
    destroyed_seq   INTEGER,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS orders (
    order_no        TEXT PRIMARY KEY,
    paper_no        TEXT NOT NULL REFERENCES papers(paper_no),
    cells           TEXT NOT NULL,           -- JSON list of front cell ids
    numbers         TEXT NOT NULL,           -- JSON list of numbers (parallel)
    flip            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'released',  -- released | returned
    reason          TEXT,                    -- JSON for returned orders
    seq             INTEGER NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL,
    paper_no        TEXT,
    order_no        TEXT,
    detail          TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- A card that can no longer be proven to still carry its released numbers.
-- Outstanding retractions survive later corrections (even a reverted matrix);
-- they can only be closed by a destruction confirmation naming order + cell.
CREATE TABLE IF NOT EXISTS retractions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_no        TEXT NOT NULL,
    serial          TEXT NOT NULL UNIQUE,
    order_no        TEXT NOT NULL,
    cell            TEXT NOT NULL,
    origin_flip     TEXT NOT NULL,
    origin_numbers  TEXT NOT NULL,           -- JSON [front, back]
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'outstanding',
                                             -- outstanding | destroyed
    created_seq     INTEGER NOT NULL,
    destroyed_seq   INTEGER,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS destructions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_no        TEXT NOT NULL,
    serial          TEXT NOT NULL,
    order_no        TEXT NOT NULL,
    cell            TEXT NOT NULL,
    seq             INTEGER NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS replacements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_no        TEXT NOT NULL,
    destroyed_order TEXT NOT NULL,
    destroyed_cell  TEXT NOT NULL,
    original_serial TEXT NOT NULL,
    replacement_serial TEXT NOT NULL UNIQUE,
    new_order_no    TEXT NOT NULL,
    seq             INTEGER NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_issued_paper ON issued_cards(paper_no, status);
CREATE INDEX IF NOT EXISTS idx_retract_paper ON retractions(paper_no, status);
CREATE INDEX IF NOT EXISTS idx_orders_paper ON orders(paper_no);
"""


def init_db() -> None:
    path = db_path()
    with _init_lock:
        if path in _initialized_paths:
            return
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
        finally:
            conn.close()
        _initialized_paths.add(path)


def reset_initialization_cache() -> None:
    """Test helper: forget which DB paths have been initialized."""
    with _init_lock:
        _initialized_paths.clear()


def next_seq(
    conn: sqlite3.Connection,
    kind: str,
    paper_no: str | None = None,
    order_no: str | None = None,
    detail: dict[str, Any] | None = None,
) -> int:
    """Append one event and return its monotonic sequence number."""
    cur = conn.execute(
        "INSERT INTO events(kind, paper_no, order_no, detail) VALUES (?,?,?,?)",
        (kind, paper_no, order_no, json.dumps(detail or {}, ensure_ascii=False)),
    )
    return int(cur.lastrowid)


def row_to_paper(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "paper_no": row["paper_no"],
        "front_matrix": json.loads(row["front_matrix"]),
        "back_matrix": json.loads(row["back_matrix"]),
        "flip": row["flip"],
        "updated_seq": row["updated_seq"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def row_to_card(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "serial": row["serial"],
        "paper_no": row["paper_no"],
        "cell": row["cell"],
        "order_no": row["order_no"],
        "origin_front": row["origin_front"],
        "origin_back": row["origin_back"],
        "origin_flip": row["origin_flip"],
        "status": row["status"],
        "issued_seq": row["issued_seq"],
        "created_at": row["created_at"],
    }


def row_to_retraction(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "serial": row["serial"],
        "paper_no": row["paper_no"],
        "original_order_no": row["order_no"],
        "cell": row["cell"],
        "origin_flip": row["origin_flip"],
        "origin_numbers": json.loads(row["origin_numbers"]),
        "reason": row["reason"],
        "status": row["status"],
        "created_seq": row["created_seq"],
        "created_at": row["created_at"],
    }
