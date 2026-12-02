"""Owner-authorized MCP inventory handoff; no network or credential handling."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import uuid

from .database import OBSERVATORY_SCHEMA, PRESERVATION_SCHEMA, LEDGER_SCHEMA, PHOENIX_SCHEMA, WORKBENCH_SCHEMA, RECOVERY_SCHEMA, HANDOFF_SCHEMA
from .integrity import directory, regular, hash_file, object_path, open_regular
from .vault import canonical_json, now

MAX_BYTES = 32 * 1024 * 1024
MAX_PAGES = 1000
MAX_ITEMS = 100000
ALIAS = re.compile(r"p[1-9][0-9]{0,5}")
SCOPE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")

def require_keys(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError("unexpected inventory fields")

def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result

def reject_constant(value):
    raise ValueError("non-finite JSON value")

def canonical_id(value):
    if not isinstance(value, str):
        raise ValueError("song id must be a UUID")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise ValueError("song id must be a UUID") from exc
    if str(parsed) != value or parsed.int == 0:
        raise ValueError("song id must be a canonical lowercase nonzero UUID")
    return value

def load_inventory(path):
    with open_regular(Path(path).expanduser().absolute()) as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("inventory exceeds byte limit")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys,
                          parse_constant=reject_constant)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid inventory JSON") from exc

def normalize_inventory(value):
    """Validate the local bridge format, not a claimed wire-level Suno schema."""
    require_keys(value, ("schema", "provider", "scope", "observed_at", "pages"))
    if type(value["schema"]) is not int or value["schema"] != 1 or value["provider"] != "suno":
        raise ValueError("unsupported inventory schema or provider")
    scope = value["scope"]
    if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
        raise ValueError("invalid local scope label")
    stamp = value["observed_at"]
    if not isinstance(stamp, str) or len(stamp) > 40:
        raise ValueError("invalid observed_at")
    try:
        observed = datetime.fromisoformat(stamp)
        if observed.utcoffset() is None:
            raise ValueError("timezone required")
    except ValueError as exc:
        raise ValueError("observed_at must include a timezone") from exc
    pages = value["pages"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError("invalid page count")
    items = {}
    seen = set()
    expected = None
    for index, page in enumerate(pages):
        require_keys(page, ("request_cursor", "next_cursor", "items"))
        cursor, following = page["request_cursor"], page["next_cursor"]
        for token in (cursor, following):
            if token is not None and (not isinstance(token, str) or not ALIAS.fullmatch(token)):
                raise ValueError("cursor must be a local alias, not a provider token")
        if cursor != expected or cursor in seen:
            raise ValueError("broken or repeated pagination cursor")
        seen.add(cursor)
        if (following is None) != (index == len(pages) - 1) or following in seen and following is not None:
            raise ValueError("incomplete, trailing or cyclic pagination")
        expected = following
        entries = page["items"]
        if not isinstance(entries, list) or len(items) + len(entries) > MAX_ITEMS:
            raise ValueError("invalid item count")
        for entry in entries:
            require_keys(entry, ("id", "title"))
            song = canonical_id(entry["id"])
            title = entry["title"]
            if title is not None and (not isinstance(title, str) or len(title) > 4096
                                      or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in title)):
                raise ValueError("invalid song title")
            if song in items:
                raise ValueError("duplicate song id across inventory pages")
            items[song] = title
    return items

def migrate(vault):
    """Explicit, atomic v1-v7 -> v8 migration, idempotent on v8."""
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (1, 2, 3, 4, 5, 6, 7, 8):
                raise ValueError("unsupported catalogue schema")
            schemas = ([OBSERVATORY_SCHEMA] if version == 1 else []) + (
                [PRESERVATION_SCHEMA] if version < 3 else []) + (
                [LEDGER_SCHEMA] if version < 4 else []) + (
                [PHOENIX_SCHEMA] if version < 5 else []) + (
                [WORKBENCH_SCHEMA] if version < 6 else []) + (
                [RECOVERY_SCHEMA] if version < 7 else []) + (
                [HANDOFF_SCHEMA] if version < 8 else [])
            for schema in schemas:
                # executescript commits implicitly; run DDL inside this transaction.
                for statement in schema.split(";"):
                    if statement.strip():
                        conn.execute(statement)
            # Also upgrade early schema-3 release candidates without changing the version.
            conn.execute("CREATE INDEX IF NOT EXISTS acquisition_events_attempt_seq "
                         "ON acquisition_events(attempt_id, seq)")
            conn.commit()
            return {"schema_version": 8, "migrated": version < 8}
        finally:
            if conn.in_transaction:
                conn.rollback()

def require_v2(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, 3, 4, 5, 6, 7, 8):
        raise ValueError("run migrate before using the observatory")

def import_inventory(vault, path):
    value = load_inventory(path)
    items = normalize_inventory(value)
    manifest = canonical_json(value)
    digest = hashlib.sha256(manifest.encode("ascii")).hexdigest()
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v2(conn)
            existing = conn.execute("SELECT manifest FROM inventory_snapshots WHERE id=?",
                                    (digest,)).fetchone()
            if existing is not None:
                if existing[0] != manifest:
                    raise ValueError("inventory digest collision or catalogue corruption")
                verify_snapshot(conn, digest)
            else:
                conn.execute("INSERT INTO inventory_snapshots VALUES (?,?,?,?,?,?,?)",
                             (digest, "suno", value["scope"], value["observed_at"],
                              len(value["pages"]), len(items), manifest))
                conn.executemany("INSERT INTO inventory_items VALUES (?,?,?)",
                                 ((digest, song, title) for song, title in sorted(items.items())))
            conn.commit()
            return {"snapshot_id": digest, "provider": "suno", "scope": value["scope"],
                    "items": len(items), "pages": len(value["pages"]),
                    "already_imported": existing is not None,
                    "evidence": "owner_supplied_normalized_mcp_inventory"}
        finally:
            if conn.in_transaction:
                conn.rollback()

def verify_snapshot(conn, snapshot_id):
    row = conn.execute("SELECT * FROM inventory_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if row is None:
        raise ValueError("unknown snapshot")
    manifest = row["manifest"]
    if hashlib.sha256(manifest.encode("ascii")).hexdigest() != snapshot_id:
        raise ValueError("inventory manifest hash mismatch")
    value = json.loads(manifest, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    items = normalize_inventory(value)
    stored = dict(conn.execute("SELECT song_id,title FROM inventory_items WHERE snapshot_id=?",
                               (snapshot_id,)))
    if (stored != items or row["item_count"] != len(items)
            or row["page_count"] != len(value["pages"])
            or row["provider"] != value["provider"] or row["scope"] != value["scope"]
            or row["observed_at"] != value["observed_at"]):
        raise ValueError("inventory projection mismatch")
    return row, items

def snapshots(vault):
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN")
        try:
            require_v2(conn)
            return [dict(r) for r in conn.execute(
                "SELECT id AS snapshot_id,provider,scope,observed_at,page_count,item_count "
                "FROM inventory_snapshots ORDER BY observed_at,id")]
        finally:
            conn.rollback()

def link(vault, snapshot_id, song_id, track_id):
    canonical_id(song_id)
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v2(conn)
            row, items = verify_snapshot(conn, snapshot_id)
            if song_id not in items:
                raise ValueError("song not in selected snapshot")
            if conn.execute("SELECT 1 FROM tracks WHERE id=?", (track_id,)).fetchone() is None:
                raise ValueError("unknown local track")
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 8:
                conflict = conn.execute(
                    "SELECT 1 FROM imports i JOIN handoff_bindings b ON b.import_id=i.id "
                    "JOIN handoff_items h ON h.id=b.item_id WHERE i.track_id=? "
                    "AND json_extract(h.receipt,'$.resource_id') != ? LIMIT 1",
                    (track_id, song_id)).fetchone()
                if conflict:
                    raise ValueError("song conflicts with a declared handoff resource")
            old = conn.execute("SELECT track_id FROM provider_links WHERE provider=? AND song_id=?",
                               (row["provider"], song_id)).fetchone()
            if old is not None and old[0] != track_id:
                raise ValueError("song already linked to a different local track")
            if old is None:
                if conn.execute("SELECT 1 FROM provider_links WHERE provider=? AND track_id=?",
                                (row["provider"], track_id)).fetchone():
                    raise ValueError("local track already linked to another song from this provider")
                conn.execute("INSERT INTO provider_links VALUES (?,?,?,?,?)",
                             (row["provider"], song_id, track_id, snapshot_id, now()))
            conn.commit()
            return {"song_id": song_id, "track_id": track_id,
                    "already_linked": old is not None, "evidence": "owner_asserted"}
        finally:
            if conn.in_transaction:
                conn.rollback()

def reconcile(vault, snapshot_id):
    """Compute current local byte coverage, not rights, master fidelity or global completeness."""
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v2(conn)
            row, items = verify_snapshot(conn, snapshot_id)
            links = dict(conn.execute("SELECT song_id,track_id FROM provider_links WHERE provider=?",
                                      (row["provider"],)))
            titles = dict(conn.execute("SELECT id,title FROM tracks"))
            # Check each object at most once, even if many tracks reference it.
            checked = {}
            result = []
            counts = {"unlinked": 0, "linked_no_media": 0,
                      "linked_integrity_failed": 0, "linked_verified": 0}
            for song, title in sorted(items.items()):
                track = links.get(song)
                media = []
                if track is None:
                    status = "unlinked"
                else:
                    for obj in conn.execute(
                        "SELECT DISTINCT o.digest,o.size FROM imports i JOIN objects o "
                        "ON o.digest=i.digest WHERE i.track_id=? ORDER BY o.digest", (track,)):
                        digest, size = obj
                        if digest not in checked:
                            try:
                                path = object_path(vault.root, digest)
                                checked[digest] = (directory(path.parent) and regular(path)
                                                   and hash_file(path) == (digest, size))
                            except (ValueError, OSError):
                                checked[digest] = False
                        media.append({"sha256": digest, "verified": checked[digest]})
                    status = ("linked_no_media" if not media else "linked_verified"
                              if all(m["verified"] for m in media) else "linked_integrity_failed")
                counts[status] += 1
                result.append({"song_id": song, "title": title, "track_id": track,
                               "status": status, "objects": media})
            n = len(items)
            return {"snapshot_id": snapshot_id, "scope": row["scope"],
                    "observed_at": row["observed_at"], "inventory_items": n,
                    "counts": counts, "verified_coverage_percent":
                    round(100 * counts["linked_verified"] / n, 2) if n else None,
                    "checked_objects": len(checked), "songs": result,
                    "local_unlinked_tracks": sorted(set(titles) - set(links.values())),
                    "linked_songs_outside_snapshot": sorted(set(links) - set(items)),
                    "coverage_basis": "owner-asserted identity and verified local bytes; not rights or release readiness"}
        finally:
            conn.rollback()
