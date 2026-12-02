"""Versioned catalogue; transactions are controlled by the vault."""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 2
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

# Additive migration: media and existing track identities remain unchanged.
OBSERVATORY_SCHEMA = """
CREATE TABLE inventory_snapshots (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    scope TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK(page_count > 0),
    item_count INTEGER NOT NULL CHECK(item_count >= 0),
    manifest TEXT NOT NULL
);
CREATE TABLE inventory_items (
    snapshot_id TEXT NOT NULL REFERENCES inventory_snapshots(id),
    song_id TEXT NOT NULL,
    title TEXT,
    PRIMARY KEY(snapshot_id, song_id)
);
CREATE TABLE provider_links (
    provider TEXT NOT NULL,
    song_id TEXT NOT NULL,
    track_id TEXT NOT NULL REFERENCES tracks(id),
    evidence_snapshot TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    PRIMARY KEY(provider, song_id),
    UNIQUE(provider, track_id),
    FOREIGN KEY(evidence_snapshot, song_id)
        REFERENCES inventory_items(snapshot_id, song_id)
);
PRAGMA user_version=2;
"""
SCHEMA += OBSERVATORY_SCHEMA

def connect(path: Path, *, create: bool = False) -> sqlite3.Connection:
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                           isolation_level=None, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if not create and conn.execute("PRAGMA user_version").fetchone()[0] not in (1, SCHEMA_VERSION):
            raise ValueError("unsupported catalogue schema")
        return conn
    except BaseException:
        conn.close()
        raise
