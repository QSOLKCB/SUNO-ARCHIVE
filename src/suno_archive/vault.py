"""Offline vault. No provider integration or network client."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from .database import SCHEMA, connect
from .importers import inspect_media
from .integrity import CHUNK, DIGEST, directory, regular, open_regular, hash_file, fsync_dir, object_path

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False)

class Vault:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        if any((p / ".git").exists() or (p / ".git").is_symlink()
               for p in (self.root, *self.root.parents)):
            raise ValueError("vault must be outside Git working trees")
        self.db = self.root / "catalogue.sqlite3"
        self.store = self.root / "objects" / "sha256"
        self.staging = self.root / "staging"

    def initialize(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not directory(self.root) or any(self.root.iterdir()):
            raise ValueError("initialization requires an empty directory")
        # Exclusive creation prevents two initializers sharing a catalogue.
        fd = os.open(self.db, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        self.store.mkdir(mode=0o700, parents=True)
        self.staging.mkdir(mode=0o700)
        with closing(connect(self.db, create=True)) as conn:
            conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        fsync_dir(self.store.parent)
        fsync_dir(self.root)
        fsync_dir(self.root.parent)

    def _connect(self):
        if not regular(self.db) or not all(directory(p) for p in
                (self.root, self.store.parent, self.store, self.staging)):
            raise ValueError("not an initialized vault or unsafe vault layout")
        return connect(self.db)

    def import_file(self, source, *, track_id=None, title=None, expected_digest=None, expected_size=None):
        source = Path(source).expanduser().absolute()
        if source.resolve().is_relative_to(self.root):
            raise ValueError("source must be outside the vault")
        if title is not None and not title.strip():
            raise ValueError("title cannot be blank")
        if track_id is not None and title is not None:
            raise ValueError("title is only accepted for new tracks")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            stage = None
            try:
                if track_id is not None and conn.execute(
                    "SELECT 1 FROM tracks WHERE id=?", (track_id,)
                ).fetchone() is None:
                    raise ValueError("unknown track id")
                with open_regular(source) as original, tempfile.NamedTemporaryFile(
                        dir=self.staging, prefix="import-", delete=False) as output:
                    stage = Path(output.name)
                    before = os.fstat(original.fileno())
                    if expected_size is not None and before.st_size != expected_size:
                        raise ValueError("planned source size changed")
                    h = hashlib.sha256()
                    size = 0
                    while chunk := original.read(CHUNK):
                        if output.write(chunk) != len(chunk):
                            raise ValueError("short staging write")
                        h.update(chunk)
                        size += len(chunk)
                        if expected_size is not None and size > expected_size:
                            raise ValueError("planned source size changed")
                    after = os.fstat(original.fileno())
                    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                            after.st_size, after.st_mtime_ns, after.st_ctime_ns
                    ) or size != before.st_size:
                        raise ValueError("source changed while importing")
                    if not size:
                        raise ValueError("empty media")
                    output.flush()
                    os.fsync(output.fileno())
                digest = h.hexdigest()
                if ((expected_digest is not None and digest != expected_digest)
                        or (expected_size is not None and size != expected_size)):
                    raise ValueError("planned source bytes changed")
                dest = object_path(self.root, digest)
                row = conn.execute("SELECT * FROM objects WHERE digest=?", (digest,)).fetchone()
                if dest.parent.exists() or dest.parent.is_symlink():
                    if not directory(dest.parent):
                        raise ValueError("unsafe object shard")
                else:
                    dest.parent.mkdir(mode=0o700)
                    fsync_dir(self.store)
                if dest.exists() or dest.is_symlink():
                    if not regular(dest) or hash_file(dest) != (digest, size):
                        raise ValueError("existing object failed integrity; refusing overwrite")
                elif row is not None:
                    raise ValueError("catalogued object missing; refusing silent repair")
                if row is not None:
                    if row["size"] != size:
                        raise ValueError("catalogue object size mismatch")
                    metadata = json.loads(row["metadata"])
                else:
                    metadata = inspect_media(stage)
                    # Probe operates on staged bytes, never the source.
                    if hash_file(stage) != (digest, size):
                        raise ValueError("staged bytes changed")
                path_text = str(source)
                if track_id is None:
                    prior = conn.execute(
                        "SELECT DISTINCT track_id FROM imports WHERE source_path=? AND digest=?",
                        (path_text, digest)).fetchall()
                    if len(prior) > 1:
                        raise ValueError("ambiguous prior import; specify --track")
                    if prior:
                        if title is not None:
                            raise ValueError("source already imported; title changes are not supported")
                        track_id = prior[0][0]
                    else:
                        track_id = str(uuid.uuid4())
                        tags = metadata.get("format", {}).get("tags", {})
                        tagged = next((v for k, v in tags.items()
                                       if k.lower() == "title" and isinstance(v, str) and v.strip()), None)
                        conn.execute("INSERT INTO tracks VALUES (?, ?, ?)",
                                     (track_id, title or tagged or source.stem, now()))
                if not dest.exists():
                    # Same filesystem, atomic no-clobber publication.
                    os.link(stage, dest, follow_symlinks=False)
                # Also sync adopted orphan objects before recording them.
                with open_regular(dest) as published:
                    os.fsync(published.fileno())
                fsync_dir(dest.parent)
                if row is None:
                    conn.execute("INSERT INTO objects VALUES (?, ?, ?, ?)",
                                 (digest, size, canonical_json(metadata), now()))
                existing = conn.execute(
                    "SELECT id FROM imports WHERE track_id=? AND digest=? AND source_path=?",
                    (track_id, digest, path_text)).fetchone()
                import_id = existing[0] if existing else str(uuid.uuid4())
                if existing is None:
                    conn.execute("INSERT INTO imports VALUES (?, ?, ?, ?, ?)",
                                 (import_id, track_id, digest, path_text, now()))
                stage.unlink()
                stage = None
                fsync_dir(self.staging)
                conn.commit()
                return {"track_id": track_id, "import_id": import_id, "sha256": digest,
                        "size": size, "object_reused": row is not None,
                        "already_imported": existing is not None}
            finally:
                if stage is not None:
                    stage.unlink(missing_ok=True)
                if conn.in_transaction:
                    conn.rollback()

    def catalogue(self):
        with closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(
                "SELECT t.id AS track_id,t.title,i.id AS import_id,i.digest AS sha256,"
                "i.source_path,i.imported_at,o.size,o.metadata "
                "FROM tracks t JOIN imports i ON i.track_id=t.id "
                "JOIN objects o ON o.digest=i.digest ORDER BY t.id,i.id")]

    def verify(self):
        errors = []
        checked = 0
        with closing(self._connect()) as conn:
            # Serialize with imports: don't mistake in-flight objects for orphans.
            conn.execute("BEGIN IMMEDIATE")
            try:
                for row in conn.execute("PRAGMA integrity_check"):
                    if row[0] != "ok":
                        errors.append({"kind": "sqlite", "detail": row[0]})
                for row in conn.execute("PRAGMA foreign_key_check"):
                    errors.append({"kind": "foreign_key", "detail": list(row)})
                expected = {}
                for row in conn.execute("SELECT digest,size FROM objects ORDER BY digest"):
                    digest, size = row
                    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                        errors.append({"kind": "invalid_digest"})
                        continue
                    expected[digest] = size
                    p = object_path(self.root, digest)
                    if not directory(p.parent) or not regular(p):
                        errors.append({"kind": "missing_or_unsafe", "sha256": digest})
                        continue
                    try:
                        actual = hash_file(p)
                        checked += 1
                        if actual != (digest, size):
                            errors.append({"kind": "corrupt", "sha256": digest})
                    except (OSError, ValueError) as exc:
                        errors.append({"kind": "unreadable", "sha256": digest,
                                       "detail": str(exc)})
                for shard in sorted(self.store.iterdir()):
                    if not directory(shard) or len(shard.name) != 2 or any(
                            c not in "0123456789abcdef" for c in shard.name):
                        errors.append({"kind": "unexpected_entry", "path": shard.name})
                        continue
                    for p in sorted(shard.iterdir()):
                        if not regular(p) or not DIGEST.fullmatch(p.name) or p.name[:2] != shard.name:
                            errors.append({"kind": "unexpected_entry", "path": str(p.relative_to(self.root))})
                        elif p.name not in expected:
                            errors.append({"kind": "orphan", "sha256": p.name})
                for p in sorted(self.staging.iterdir()):
                    errors.append({"kind": "staging_residue", "path": p.name})
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                handoff_refs = (" AND NOT EXISTS (SELECT 1 FROM handoff_items h WHERE h.audio_digest=objects.digest)"
                                if version >= 8 else "")
                for row in conn.execute(
                    "SELECT digest FROM objects WHERE NOT EXISTS "
                    "(SELECT 1 FROM imports WHERE imports.digest=objects.digest)" + handoff_refs):
                    errors.append({"kind": "unreferenced_object", "sha256": row[0]})
                for row in conn.execute(
                    "SELECT id FROM tracks WHERE NOT EXISTS "
                    "(SELECT 1 FROM imports WHERE imports.track_id=tracks.id)"):
                    errors.append({"kind": "empty_track", "track_id": row[0]})
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    from .observatory import verify_snapshot
                    for snapshot in conn.execute("SELECT id FROM inventory_snapshots"):
                        try:
                            verify_snapshot(conn, snapshot[0])
                        except (ValueError, UnicodeError, TypeError, RecursionError) as exc:
                            errors.append({"kind": "inventory_integrity",
                                           "snapshot_id": snapshot[0], "detail": str(exc)})
                    for row in conn.execute(
                        "SELECT l.song_id FROM provider_links l JOIN inventory_snapshots s "
                        "ON l.evidence_snapshot=s.id WHERE l.provider != s.provider"):
                        errors.append({"kind": "provider_link_mismatch", "song_id": row[0]})
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 3:
                    from .preservation import verify_ledger
                    errors.extend(verify_ledger(conn))
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 4:
                    from .ledger import verify_ledger as verify_provenance
                    errors.extend(verify_provenance(self, conn))
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 5:
                    import re
                    identities = list(conn.execute("SELECT singleton,id FROM vault_identity"))
                    if (len(identities) != 1 or identities[0][0] != 1
                            or not isinstance(identities[0][1], str)
                            or not re.fullmatch("[0-9a-f]{32}", identities[0][1])):
                        errors.append({"kind": "vault_identity_integrity"})
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 6:
                    from .workbench import verify_batches
                    errors.extend(verify_batches(conn))
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 7:
                    from .recovery import verify_notes
                    errors.extend(verify_notes(conn))
                if version >= 8:
                    from .handoff import verify_receipts
                    errors.extend(verify_receipts(conn))
                counts = {table: conn.execute("SELECT count(*) FROM " + table).fetchone()[0]
                          for table in ("tracks", "objects", "imports")}
            finally:
                conn.rollback()
        return {"ok": not errors, "checked_objects": checked, **counts, "errors": errors}
