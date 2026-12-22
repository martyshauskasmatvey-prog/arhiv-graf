"""SQLite schema and connection helpers for Архив-Граф, stage 1.

Only the Python standard library is used.  Importing this module has no side
effects: call :func:`init_db` explicitly to create or migrate the database.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Optional, Union


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "arhiv_graf.db"
PathLike = Union[str, os.PathLike]


_TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    era TEXT,
    category TEXT,
    content_hash TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    normalized TEXT
);

CREATE TABLE IF NOT EXISTS links (
    doc1 TEXT NOT NULL,
    entity_id INTEGER,
    link_type TEXT NOT NULL,
    doc2 TEXT,
    FOREIGN KEY (doc1) REFERENCES documents(path),
    FOREIGN KEY (entity_id) REFERENCES entities(id)
);

CREATE TABLE IF NOT EXISTS quiz_stats (
    entity TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    correct INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (entity, entity_type)
);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE documents_fts USING fts5(
    path UNINDEXED,
    title,
    content,
    tokenize = 'unicode61'
);
"""

_INDEX_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(content_hash);
CREATE INDEX IF NOT EXISTS idx_links_doc1 ON links(doc1);
CREATE INDEX IF NOT EXISTS idx_links_entity ON links(entity_id);
"""


def get_db_path(db_path: Optional[PathLike] = None) -> Path:
    """Return the explicit, environment, or project database path."""

    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    environment_path = os.environ.get("ARHIV_GRAF_DB")
    if environment_path:
        return Path(environment_path).expanduser().resolve()
    return DEFAULT_DB_PATH


def connect(db_path: Optional[PathLike] = None) -> sqlite3.Connection:
    """Open a connection with foreign-key enforcement enabled."""

    connection = sqlite3.connect(str(get_db_path(db_path)))
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _columns(connection: sqlite3.Connection, table: str) -> set:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _ensure_column(
    connection: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    if column not in _columns(connection, table):
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _rebuild_fts(connection: sqlite3.Connection) -> None:
    """Recreate only the derived FTS index, never the source documents."""

    connection.execute("DROP TABLE IF EXISTS documents_fts")
    connection.execute(_FTS_SCHEMA)
    connection.execute(
        """
        INSERT INTO documents_fts(path, title, content)
        SELECT path, title, content
        FROM documents
        WHERE content IS NOT NULL AND content <> ''
        """
    )


def init_db(db_path: Optional[PathLike] = None) -> Path:
    """Create the stage-1 schema and non-destructively migrate old schemas."""

    path = get_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(_TABLE_SCHEMA)

        # These ALTERs keep databases made by the first prototype usable.
        _ensure_column(connection, "documents", "era", "era TEXT")
        _ensure_column(connection, "documents", "category", "category TEXT")
        _ensure_column(connection, "documents", "content_hash", "content_hash TEXT")
        _ensure_column(
            connection, "documents", "content", "content TEXT NOT NULL DEFAULT ''"
        )
        _ensure_column(connection, "entities", "normalized", "normalized TEXT")

        fts_columns = _columns(connection, "documents_fts")
        if not {"path", "title", "content"}.issubset(fts_columns):
            _rebuild_fts(connection)

        connection.executescript(_INDEX_SCHEMA)
        connection.commit()
    finally:
        connection.close()
    return path
