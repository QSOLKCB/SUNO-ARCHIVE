"""Versioned catalogue; transactions are controlled by the vault."""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE objects (
    digest TEXT PRIMARY KEY CHECK(length(digest)=64 AND digest NOT GLOB '*[^0-9a-f]*'),
    size INTEGER NOT NULL CHECK(size > 0),
    metadata TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE tracks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE imports (
    id TEXT PRIMARY KEY,
    track_id TEXT NOT NULL REFERENCES tracks(id),
    digest TEXT NOT NULL REFERENCES objects(digest),
    source_path TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    UNIQUE(track_id, digest, source_path)
);
CREATE INDEX imports_digest ON imports(digest);
CREATE INDEX imports_source ON imports(source_path, digest);
PRAGMA user_version=1;
"""

def connect(path: Path, *, create: bool = False) -> sqlite3.Connection:
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                           isolation_level=None, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if not create and conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise ValueError("unsupported catalogue schema")
        return conn
    except BaseException:
        conn.close()
        raise
