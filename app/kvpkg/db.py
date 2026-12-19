"""SQLite catalog, FTS5 keyword index, chats, and optional embeddings."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .config import load, root_path

WRITE = threading.Lock()


def db_path() -> Path:
    path = root_path() / "indexes" / "vault.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(db_path(), timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=60000")
    return con


def _column(con: sqlite3.Connection, table: str, name: str, decl: str) -> None:
    cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
    if name not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db(con: sqlite3.Connection | None = None) -> sqlite3.Connection:
    own = con is None
    con = con or connect()
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
          id TEXT PRIMARY KEY,
          relpath TEXT UNIQUE NOT NULL,
          title TEXT,
          author TEXT,
          published TEXT,
          language TEXT,
          category TEXT,
          filetype TEXT,
          sha256 TEXT,
          source_url TEXT,
          rights TEXT,
          bytes INTEGER,
          pages INTEGER,
          extraction_quality TEXT,
          indexed_at TEXT,
          mtime_ns INTEGER,
          size_bytes INTEGER
        );

        CREATE TABLE IF NOT EXISTS chunks (
          id INTEGER PRIMARY KEY,
          doc_id TEXT NOT NULL,
          page INTEGER,
          heading TEXT,
          text TEXT NOT NULL,
          ordinal INTEGER
        );

        CREATE TABLE IF NOT EXISTS embeddings (
          chunk_id INTEGER PRIMARY KEY,
          model TEXT NOT NULL,
          dim INTEGER NOT NULL,
          vector BLOB NOT NULL
        );

        CREATE TABLE IF NOT EXISTS conversations (
          id TEXT PRIMARY KEY,
          title TEXT,
          mode TEXT,
          created_at TEXT,
          updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS messages (
          id INTEGER PRIMARY KEY,
          conversation_id TEXT NOT NULL,
          role TEXT NOT NULL,
          content TEXT NOT NULL,
          model TEXT,
          sources_json TEXT,
          created_at TEXT
        );

        CREATE TABLE IF NOT EXISTS index_state (
          key TEXT PRIMARY KEY,
          value TEXT
        );
        """
    )
    # FTS5 is required for keyword search. External content keeps one copy of the text.
    con.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
          text,
          content='chunks',
          content_rowid='id',
          tokenize='unicode61'
        )
        """
    )
    _column(con, "documents", "mtime_ns", "INTEGER")
    _column(con, "documents", "size_bytes", "INTEGER")
    con.commit()
    if own:
        return con
    return con


def init_once() -> None:
    con = init_db()
    con.close()
