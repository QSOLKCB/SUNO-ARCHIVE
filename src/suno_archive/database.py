"""Versioned catalogue; transactions are controlled by the vault."""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 8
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
PRESERVATION_SCHEMA = """
CREATE TABLE acquisition_attempts (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL,
    song_id TEXT NOT NULL,
    format TEXT NOT NULL CHECK(format IN ('mp3','wav')),
    mode TEXT NOT NULL CHECK(mode IN ('owner_handoff','synthetic')),
    plan_id TEXT NOT NULL,
    plan TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'local_in_flight','initial_in_flight','requires_credit','confirm_in_flight',
        'processing','permission_denied','unknown_entitlement','ambiguous',
        'invalid_response','transfer_in_flight','transfer_failed',
        'integrity_failed','preserved')),
    credit_quote INTEGER CHECK(credit_quote > 0),
    confirmed INTEGER NOT NULL DEFAULT 0 CHECK(confirmed IN (0,1)),
    created_at TEXT NOT NULL,
    UNIQUE(song_id, format, mode),
    FOREIGN KEY(snapshot_id, song_id) REFERENCES inventory_items(snapshot_id, song_id)
);
CREATE TABLE acquisition_events (
    seq INTEGER PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES acquisition_attempts(id),
    state TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX acquisition_events_attempt_seq ON acquisition_events(attempt_id, seq);
CREATE TABLE acquisition_receipts (
    attempt_id TEXT PRIMARY KEY REFERENCES acquisition_attempts(id),
    import_id TEXT NOT NULL UNIQUE REFERENCES imports(id),
    digest TEXT NOT NULL REFERENCES objects(digest),
    receipt_sha256 TEXT NOT NULL,
    receipt TEXT NOT NULL
);
PRAGMA user_version=3;
"""
LEDGER_SCHEMA = """
CREATE TABLE releases (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, edition TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('single','ep','album')),
 artist TEXT NOT NULL, label TEXT, publication_date TEXT,
 parent_id TEXT REFERENCES releases(id), created_at TEXT NOT NULL
);
CREATE TABLE release_tracks (
 release_id TEXT NOT NULL REFERENCES releases(id),
 disc INTEGER NOT NULL CHECK(disc>0), position INTEGER NOT NULL CHECK(position>0),
 import_id TEXT NOT NULL REFERENCES imports(id),
 PRIMARY KEY(release_id,disc,position)
);
CREATE TABLE identifiers (
 scheme TEXT NOT NULL CHECK(scheme IN ('ISRC','GTIN')),
 value TEXT NOT NULL, track_id TEXT REFERENCES tracks(id),
 release_id TEXT REFERENCES releases(id),
 CHECK((scheme='ISRC' AND track_id IS NOT NULL AND release_id IS NULL)
 OR (scheme='GTIN' AND release_id IS NOT NULL AND track_id IS NULL)),
 PRIMARY KEY(scheme,value), UNIQUE(scheme,track_id), UNIQUE(scheme,release_id)
);
CREATE TABLE evidence_objects (
 digest TEXT PRIMARY KEY, size INTEGER NOT NULL CHECK(size>0)
);
CREATE TABLE evidence_links (
 id TEXT PRIMARY KEY, digest TEXT NOT NULL REFERENCES evidence_objects(digest),
 track_id TEXT REFERENCES tracks(id), release_id TEXT REFERENCES releases(id),
 role TEXT NOT NULL, acquired_at TEXT NOT NULL, sensitive INTEGER NOT NULL CHECK(sensitive IN (0,1)),
 CHECK((track_id IS NULL)!=(release_id IS NULL))
);
CREATE INDEX evidence_track ON evidence_links(track_id);
CREATE INDEX evidence_release ON evidence_links(release_id);
CREATE TABLE assertions (
 seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, track_id TEXT REFERENCES tracks(id),
 release_id TEXT REFERENCES releases(id), field TEXT NOT NULL, classification TEXT NOT NULL,
 value TEXT NOT NULL, supersedes TEXT REFERENCES assertions(id), recorded_at TEXT NOT NULL,
 evidence_id TEXT REFERENCES evidence_links(id), source TEXT, observed_at TEXT,
 checksum TEXT NOT NULL, CHECK((track_id IS NULL)!=(release_id IS NULL))
);
CREATE INDEX assertions_track ON assertions(track_id,seq);
CREATE INDEX assertions_release ON assertions(release_id,seq);
CREATE TABLE distribution_events (
 seq INTEGER PRIMARY KEY, release_id TEXT NOT NULL REFERENCES releases(id),
 event TEXT NOT NULL, distributor TEXT NOT NULL, occurred_at TEXT, details TEXT NOT NULL
);
CREATE INDEX distribution_release ON distribution_events(release_id,seq);
PRAGMA user_version=4;
"""
PHOENIX_SCHEMA = """
CREATE TABLE vault_identity (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 id TEXT NOT NULL UNIQUE CHECK(length(id)=32 AND id NOT GLOB '*[^0-9a-f]*')
);
INSERT INTO vault_identity VALUES (1,lower(hex(randomblob(16))));
PRAGMA user_version=5;
"""
WORKBENCH_SCHEMA = """
CREATE TABLE batch_runs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, decisions TEXT NOT NULL,
 decision_sha256 TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE batch_items (
 batch_id TEXT NOT NULL REFERENCES batch_runs(id), name TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','in_flight','completed','failed')),
 result TEXT, PRIMARY KEY(batch_id,name)
);
PRAGMA user_version=6;
"""
SCHEMA_V5 = SCHEMA + OBSERVATORY_SCHEMA + PRESERVATION_SCHEMA + LEDGER_SCHEMA + PHOENIX_SCHEMA
RECOVERY_SCHEMA = """
CREATE TABLE recovery_notes (
 attempt_id TEXT PRIMARY KEY REFERENCES acquisition_attempts(id),
 disposition TEXT NOT NULL CHECK(disposition='LOCAL_ABANDONED'),
 reason TEXT NOT NULL, recorded_at TEXT NOT NULL, checksum TEXT NOT NULL
);
CREATE INDEX assertions_supersedes ON assertions(supersedes);
PRAGMA user_version=7;
"""
SCHEMA_V6 = SCHEMA_V5 + WORKBENCH_SCHEMA
HANDOFF_SCHEMA = """
CREATE TABLE handoff_runs (
 id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan TEXT NOT NULL,
 declaration TEXT NOT NULL, checksum TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('in_flight','failed','preserved')),
 created_at TEXT NOT NULL
);
CREATE TABLE handoff_items (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES handoff_runs(id),
 ordinal INTEGER NOT NULL, audio_digest TEXT REFERENCES objects(digest),
 evidence_digest TEXT REFERENCES evidence_objects(digest),
 receipt TEXT NOT NULL, checksum TEXT NOT NULL,
 CHECK((audio_digest IS NULL)!=(evidence_digest IS NULL)),
 UNIQUE(run_id,ordinal)
);
CREATE INDEX handoff_audio ON handoff_items(audio_digest);
CREATE INDEX handoff_evidence ON handoff_items(evidence_digest);
CREATE TABLE handoff_bindings (
 item_id TEXT PRIMARY KEY REFERENCES handoff_items(id),
 import_id TEXT UNIQUE REFERENCES imports(id),
 evidence_id TEXT UNIQUE REFERENCES evidence_links(id),
 binding TEXT NOT NULL, checksum TEXT NOT NULL,
 CHECK((import_id IS NULL)!=(evidence_id IS NULL))
);
PRAGMA user_version=8;
"""
SCHEMA_V7 = SCHEMA_V6 + RECOVERY_SCHEMA
SCHEMA = SCHEMA_V7 + HANDOFF_SCHEMA

def connect(path: Path, *, create: bool = False) -> sqlite3.Connection:
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                           isolation_level=None, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if not create and conn.execute("PRAGMA user_version").fetchone()[0] not in (1, 2, 3, 4, 5, 6, 7, SCHEMA_VERSION):
            raise ValueError("unsupported catalogue schema")
        return conn
    except BaseException:
        conn.close()
        raise
