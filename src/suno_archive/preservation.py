"""Offline planning, durable transaction state and atomic archival publication."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from . import delivery
from .integrity import CHUNK, DIGEST, directory, fsync_dir, hash_file, object_path, open_regular, regular
from .media import validate_media
from .observatory import canonical_id, verify_snapshot
from .vault import canonical_json, now

FORMATS = delivery.FORMATS
ENTITLEMENTS = ("unknown", "previously_downloaded", "repeat_eligible",
                "requires_new_credit", "permission_denied")
STATES = {
    "local_in_flight": {"preserved", "integrity_failed"},
    "initial_in_flight": {"requires_credit", "processing", "permission_denied",
                          "unknown_entitlement", "ambiguous", "invalid_response", "transfer_in_flight"},
    "requires_credit": {"confirm_in_flight"},
    "confirm_in_flight": {"processing", "permission_denied", "unknown_entitlement",
                          "ambiguous", "invalid_response", "transfer_in_flight"},
    "transfer_in_flight": {"transfer_failed", "integrity_failed", "preserved"},
}
TERMINAL = {"preserved", "integrity_failed", "transfer_failed", "processing",
            "permission_denied", "unknown_entitlement", "ambiguous", "invalid_response"}

def digest_json(value):
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()

def require_v3(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0] not in (3, 4, 5, 6, 7, 8):
        raise ValueError("run migrate before using preservation")

def valid_format(format_):
    if format_ not in FORMATS:
        raise ValueError("only native MP3 and WAV are supported")

def entry(conn, vault, snapshot, song, format_, entitlement, mode, items, cache):
    if song not in items:
        raise ValueError("song not in selected inventory")
    if entitlement not in ENTITLEMENTS or mode not in ("owner_handoff", "synthetic"):
        raise ValueError("invalid planning evidence")
    linked = conn.execute("SELECT track_id FROM provider_links WHERE provider='suno' AND song_id=?",
                          (song,)).fetchone()
    track = linked[0] if linked else None
    objects = []
    if track:
        for row in conn.execute(
                "SELECT DISTINCT o.digest,o.size,o.metadata FROM imports i JOIN objects o "
                "ON o.digest=i.digest WHERE i.track_id=? ORDER BY o.digest", (track,)):
            digest, size, meta = row
            if digest not in cache:
                try:
                    path = object_path(vault.root, digest)
                    cache[digest] = (directory(path.parent) and regular(path)
                                     and hash_file(path) == (digest, size))
                except (OSError, ValueError):
                    cache[digest] = False
            fmt = json.loads(meta).get("format", {}).get("format_name")
            objects.append({"sha256": digest, "verified": cache[digest], "container": fmt})
    prior = conn.execute("SELECT id,state FROM acquisition_attempts "
                         "WHERE song_id=? AND format=? AND mode=?", (song, format_, mode)).fetchone()
    if any(not obj["verified"] for obj in objects):
        action = "integrity_failed"
    elif any(obj["container"] == format_ for obj in objects):
        action = "already_archived"
    elif prior:
        action = "attempt_exists"
    elif entitlement == "permission_denied" and mode == "synthetic":
        action = "permission_denied"
    else:
        action = "owner_handoff" if mode == "owner_handoff" else "requires_initial_approval"
    plan = {"schema": 1, "snapshot_id": snapshot, "song_id": song, "format": format_,
            "mode": mode, "entitlement": entitlement, "entitlement_evidence": "owner_asserted_or_unknown",
            "track_id": track, "objects": objects, "action": action,
            "prior_attempt": dict(prior) if prior else None}
    return {**plan, "plan_id": digest_json(plan)}

def plan(vault, snapshot, format_, *, entitlements=None, mode="owner_handoff"):
    valid_format(format_)
    if mode not in ("owner_handoff", "synthetic"):
        raise ValueError("invalid planning mode")
    hints = {} if entitlements is None else entitlements
    if not isinstance(hints, dict):
        raise ValueError("invalid entitlement evidence")
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v3(conn)
            _, items = verify_snapshot(conn, snapshot)
            if set(hints) - set(items) or any(v not in ENTITLEMENTS for v in hints.values()):
                raise ValueError("invalid entitlement evidence")
            cache = {}
            rows = [entry(conn, vault, snapshot, song, format_, hints.get(song, "unknown"),
                          mode, items, cache) for song in sorted(items)]
            return {"snapshot_id": snapshot, "format": format_, "mode": mode,
                    "network_operations": 0, "credits_spent": 0, "entries": rows}
        finally:
            conn.rollback()

def plan_one(vault, snapshot, song, format_, *, entitlement="unknown", mode="owner_handoff"):
    """Recompute one entry with the same evidence and digest as a full plan.

    The inventory manifest is still verified; only selected-track media are hashed.
    claim() independently revalidates the entry before recording an attempt.
    """
    canonical_id(song)
    valid_format(format_)
    if entitlement not in ENTITLEMENTS or mode not in ("owner_handoff", "synthetic"):
        raise ValueError("invalid planning evidence")
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v3(conn)
            _, items = verify_snapshot(conn, snapshot)
            return entry(conn, vault, snapshot, song, format_, entitlement, mode, items, {})
        finally:
            conn.rollback()

def get_attempt(conn, attempt):
    row = conn.execute("SELECT * FROM acquisition_attempts WHERE id=?", (attempt,)).fetchone()
    if row is None:
        raise ValueError("unknown acquisition attempt")
    return row

def event(conn, attempt, state):
    conn.execute("INSERT INTO acquisition_events(attempt_id,state,at) VALUES (?,?,?)",
                 (attempt, state, now()))

def claim(vault, supplied, mode):
    """Compare plan against current evidence under write reservation, then durably claim."""
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v3(conn)
            snapshot, song, format_ = supplied["snapshot_id"], supplied["song_id"], supplied["format"]
            canonical_id(song)
            valid_format(format_)
            _, items = verify_snapshot(conn, snapshot)
            fresh = entry(conn, vault, snapshot, song, format_, supplied["entitlement"], mode, items, {})
            allowed = "owner_handoff" if mode == "owner_handoff" else "requires_initial_approval"
            if supplied != fresh or fresh["action"] != allowed:
                raise ValueError("stale or blocked acquisition plan")
            attempt = str(uuid.uuid4())
            state = "local_in_flight" if mode == "owner_handoff" else "initial_in_flight"
            conn.execute("INSERT INTO acquisition_attempts "
                         "(id,snapshot_id,song_id,format,mode,plan_id,plan,state,created_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?)",
                         (attempt, snapshot, song, format_, mode, fresh["plan_id"],
                          canonical_json(fresh), state, now()))
            event(conn, attempt, state)
            conn.commit()
            return attempt
        finally:
            if conn.in_transaction:
                conn.rollback()

def transition(vault, attempt, expected, state, *, quote=None, confirm=False):
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            require_v3(conn)
            row = get_attempt(conn, attempt)
            if row["state"] != expected or state not in STATES.get(expected, set()):
                raise ValueError("invalid or already attempted acquisition transition")
            if confirm and (expected != "requires_credit" or quote != row["credit_quote"]):
                raise ValueError("credit approval does not match quoted cost")
            conn.execute("UPDATE acquisition_attempts SET state=?, credit_quote=COALESCE(?,credit_quote),"
                         "confirmed=CASE WHEN ? THEN 1 ELSE confirmed END WHERE id=?",
                         (state, quote, int(confirm), attempt))
            event(conn, attempt, state)
            conn.commit()
        finally:
            if conn.in_transaction:
                conn.rollback()

def receipts(vault):
    with closing(vault._connect()) as conn:
        require_v3(conn)
        return {"attempts": [{"attempt_id": r["id"], "song_id": r["song_id"], "format": r["format"],
                             "snapshot_id": r["snapshot_id"], "mode": r["mode"], "state": r["state"],
                             "credit_quote": r["credit_quote"], "confirmed": bool(r["confirmed"])}
                            for r in conn.execute("SELECT * FROM acquisition_attempts ORDER BY created_at,id")],
                "receipts": [json.loads(r[0]) for r in conn.execute(
                    "SELECT receipt FROM acquisition_receipts ORDER BY attempt_id")]}

def valid_expectation(digest, size):
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("expected SHA-256 required")
    if type(size) is not int or not 0 < size <= delivery.MAX_MEDIA:
        raise ValueError("expected media length outside bounds")

def publish(vault, attempt, source, expected_digest, expected_size):
    """Copy, validate and publish original bytes; commit track/link/import/receipt together."""
    valid_expectation(expected_digest, expected_size)
    source = Path(source).expanduser().absolute()
    if source.resolve().is_relative_to(vault.root):
        raise ValueError("preservation source must be outside the vault")
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        stage = None
        try:
            require_v3(conn)
            row = get_attempt(conn, attempt)
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 7 and conn.execute(
                    "SELECT 1 FROM recovery_notes WHERE attempt_id=?", (attempt,)).fetchone():
                raise ValueError("attempt explicitly abandoned")
            if row["state"] not in ("local_in_flight", "transfer_in_flight"):
                raise ValueError("attempt is not eligible for publication")
            _, items = verify_snapshot(conn, row["snapshot_id"])
            with open_regular(source) as original, tempfile.NamedTemporaryFile(
                    dir=vault.staging, prefix="preserve-", delete=False) as out:
                stage = Path(out.name)
                before = os.fstat(original.fileno())
                if before.st_size != expected_size:
                    raise ValueError("source size mismatch")
                h = hashlib.sha256()
                remaining = expected_size
                while remaining:
                    data = original.read(min(CHUNK, remaining))
                    if not data or out.write(data) != len(data):
                        raise ValueError("incomplete staging write")
                    remaining -= len(data)
                    h.update(data)
                after = os.fstat(original.fileno())
                if original.read(1) or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                        after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError("source changed during staging")
                if h.hexdigest() != expected_digest:
                    raise ValueError("source digest mismatch")
                out.flush()
                os.fsync(out.fileno())
            meta = validate_media(stage, row["format"], expected_size)
            if hash_file(stage) != (expected_digest, expected_size):
                raise ValueError("staged media changed during validation")
            dest = object_path(vault.root, expected_digest)
            existing = conn.execute("SELECT size FROM objects WHERE digest=?", (expected_digest,)).fetchone()
            if dest.parent.exists() or dest.parent.is_symlink():
                if not directory(dest.parent):
                    raise ValueError("unsafe object shard")
            else:
                dest.parent.mkdir(mode=0o700)
                fsync_dir(vault.store)
            if dest.exists() or dest.is_symlink():
                if not regular(dest) or hash_file(dest) != (expected_digest, expected_size):
                    raise ValueError("existing object integrity failure")
            elif existing is not None:
                raise ValueError("catalogued object missing")
            else:
                os.link(stage, dest, follow_symlinks=False)
            if existing is not None and existing[0] != expected_size:
                raise ValueError("catalogue size mismatch")
            with open_regular(dest) as published:
                os.fsync(published.fileno())
            fsync_dir(dest.parent)
            if existing is None:
                conn.execute("INSERT INTO objects VALUES (?,?,?,?)",
                             (expected_digest, expected_size, canonical_json(meta), now()))
            song = row["song_id"]
            link = conn.execute("SELECT track_id FROM provider_links WHERE provider='suno' AND song_id=?",
                                (song,)).fetchone()
            track = link[0] if link else str(uuid.uuid4())
            if link is None:
                conn.execute("INSERT INTO tracks VALUES (?,?,?)", (track, items[song] or song, now()))
                conn.execute("INSERT INTO provider_links VALUES (?,?,?,?,?)",
                             ("suno", song, track, row["snapshot_id"], now()))
            import_id = str(uuid.uuid4())
            # No local path, signed URL, arbitrary provider response or credential is persisted.
            conn.execute("INSERT INTO imports VALUES (?,?,?,?,?)",
                         (import_id, track, expected_digest, "acquisition:" + attempt, now()))
            receipt = {"schema": 1, "attempt_id": attempt, "plan_id": row["plan_id"],
                       "snapshot_id": row["snapshot_id"], "song_id": song, "track_id": track,
                       "import_id": import_id, "requested_format": row["format"],
                       "container": meta["format"]["format_name"],
                       "codec": meta["streams"][0]["codec_name"], "size": expected_size,
                       "sha256": expected_digest, "mode": row["mode"],
                       "identity_evidence": "owner_asserted" if row["mode"] == "owner_handoff" else "synthetic",
                       "credit_quote": row["credit_quote"], "confirmation_sent": bool(row["confirmed"]),
                       "observed_credit_delta": None, "validation": "container_structure_and_full_audio_decode",
                       "preserved_at": now()}
            conn.execute("INSERT INTO acquisition_receipts VALUES (?,?,?,?,?)",
                         (attempt, import_id, expected_digest, digest_json(receipt), canonical_json(receipt)))
            conn.execute("UPDATE acquisition_attempts SET state='preserved' WHERE id=?", (attempt,))
            event(conn, attempt, "preserved")
            stage.unlink()
            stage = None
            fsync_dir(vault.staging)
            conn.commit()
            return receipt
        finally:
            if stage is not None:
                stage.unlink(missing_ok=True)
            if conn.in_transaction:
                conn.rollback()

def preserve_file(vault, supplied, source, digest, size, *, approved=False):
    if approved is not True:
        raise ValueError("explicit owner attestation required")
    valid_expectation(digest, size)
    attempt = claim(vault, supplied, "owner_handoff")
    try:
        return publish(vault, attempt, source, digest, size)
    except Exception:
        transition(vault, attempt, "local_in_flight", "integrity_failed")
        raise ValueError("local preservation failed; inspect acquisition ledger") from None

def _synthetic_response(vault, attempt, expected, response, *, resolve, transport, clock):
    """Handle one synthetic response; no live MCP contract is implied."""
    with closing(vault._connect()) as conn:
        row = dict(get_attempt(conn, attempt))
    try:
        if (not isinstance(response, dict) or response.get("song_id") != row["song_id"]
                or response.get("format") != row["format"]):
            raise ValueError("response identity mismatch")
        status = response.get("status")
        if status == "ok":
            delivery.validate_capability(response, row["song_id"], row["format"], clock())
        elif status == "requires_credit":
            quote = response.get("credits")
            if (expected != "initial_in_flight" or set(response) != {"status","song_id","format","credits"}
                    or type(quote) is not int or not 0 < quote <= 100000):
                raise ValueError("invalid credit quote")
            transition(vault, attempt, expected, "requires_credit", quote=quote)
            return {"attempt_id": attempt, "state": "requires_credit", "credit_quote": quote}
        elif (status in ("processing", "permission_denied", "unknown_entitlement")
              and set(response) == {"status","song_id","format"}):
            transition(vault, attempt, expected, status)
            return {"attempt_id": attempt, "state": status}
        else:
            raise ValueError("unknown response")
    except (ValueError, TypeError):
        transition(vault, attempt, expected, "invalid_response")
        return {"attempt_id": attempt, "state": "invalid_response"}
    transition(vault, attempt, expected, "transfer_in_flight")
    # No capability or partial media persisted in the ledger. Temp file outside vault.
    with tempfile.TemporaryDirectory(prefix="suno-archive-") as tmp:
        path = Path(tmp) / "media"
        try:
            with path.open("xb") as output:
                digest, size = delivery.transfer(response, row["song_id"], row["format"], output,
                                                 resolve=resolve, transport=transport, clock=clock)
                output.flush()
                os.fsync(output.fileno())
        except Exception:
            transition(vault, attempt, "transfer_in_flight", "transfer_failed")
            return {"attempt_id": attempt, "state": "transfer_failed"}
        try:
            receipt = publish(vault, attempt, path, digest, size)
        except Exception:
            transition(vault, attempt, "transfer_in_flight", "integrity_failed")
            return {"attempt_id": attempt, "state": "integrity_failed"}
    return {"attempt_id": attempt, "state": "preserved", "receipt": receipt}

def synthetic_initial(vault, supplied, adapter, *, approved=False, resolve, transport, clock):
    """Trusted test-only injection. No public CLI can issue a provider operation."""
    if approved is not True:
        raise ValueError("explicit initial approval required")
    attempt = claim(vault, supplied, "synthetic")
    try:
        response = adapter({"id": supplied["song_id"], "format": supplied["format"]})
    except Exception:
        transition(vault, attempt, "initial_in_flight", "ambiguous")
        return {"attempt_id": attempt, "state": "ambiguous"}
    return _synthetic_response(vault, attempt, "initial_in_flight", response,
                               resolve=resolve, transport=transport, clock=clock)

def synthetic_confirm(vault, attempt, adapter, *, approved=False, credits, resolve, transport, clock):
    if approved is not True or type(credits) is not int or credits <= 0:
        raise ValueError("explicit approval of exact credit quote required")
    with closing(vault._connect()) as conn:
        row = dict(get_attempt(conn, attempt))
    if row["mode"] != "synthetic":
        raise ValueError("not a synthetic attempt")
    # State is durable BEFORE the only confirmed invocation. No retries after ambiguity.
    transition(vault, attempt, "requires_credit", "confirm_in_flight", quote=credits, confirm=True)
    try:
        response = adapter({"id": row["song_id"], "format": row["format"], "confirm": True})
    except Exception:
        transition(vault, attempt, "confirm_in_flight", "ambiguous")
        return {"attempt_id": attempt, "state": "ambiguous"}
    return _synthetic_response(vault, attempt, "confirm_in_flight", response,
                               resolve=resolve, transport=transport, clock=clock)

def verify_ledger(conn):
    errors = []
    for row in conn.execute("SELECT * FROM acquisition_attempts ORDER BY id"):
        aid = row["id"]
        try:
            plan_data = json.loads(row["plan"])
            if not isinstance(plan_data, dict):
                raise ValueError("plan must be a JSON object")
            pid = plan_data.pop("plan_id")
            if (digest_json(plan_data) != pid or pid != row["plan_id"]
                    or any(plan_data[k] != row[k] for k in ("snapshot_id","song_id","format","mode"))):
                raise ValueError("plan projection")
            history = [r[0] for r in conn.execute(
                "SELECT state FROM acquisition_events WHERE attempt_id=? ORDER BY seq", (aid,))]
            if (not history or history[0] != ("local_in_flight" if row["mode"] == "owner_handoff"
                                             else "initial_in_flight")
                    or history[-1] != row["state"]
                    or any(b not in STATES.get(a, set()) for a, b in zip(history, history[1:]))
                    or bool(row["confirmed"]) != ("confirm_in_flight" in history)
                    or (row["credit_quote"] is not None) != ("requires_credit" in history)):
                raise ValueError("event history")
            rec = conn.execute("SELECT * FROM acquisition_receipts WHERE attempt_id=?", (aid,)).fetchone()
            if (rec is not None) != (row["state"] == "preserved"):
                raise ValueError("receipt presence")
            if rec:
                value = json.loads(rec["receipt"])
                if not isinstance(value, dict):
                    raise ValueError("receipt must be a JSON object")
                imported = conn.execute("SELECT * FROM imports WHERE id=?", (rec["import_id"],)).fetchone()
                obj = conn.execute("SELECT size FROM objects WHERE digest=?", (rec["digest"],)).fetchone()
                linked = conn.execute("SELECT track_id FROM provider_links WHERE provider='suno' AND song_id=?",
                                      (row["song_id"],)).fetchone()
                if (digest_json(value) != rec["receipt_sha256"] or value["attempt_id"] != aid
                        or value["plan_id"] != row["plan_id"]
                        or value["requested_format"] != row["format"]
                        or value["confirmation_sent"] != bool(row["confirmed"])
                        or value["credit_quote"] != row["credit_quote"]
                        or any(value[k] != row[k] for k in ("snapshot_id","song_id","mode"))
                        or value["sha256"] != rec["digest"] or value["import_id"] != rec["import_id"]
                        or not imported or imported["digest"] != rec["digest"]
                        or imported["source_path"] != "acquisition:" + aid
                        or not obj or obj[0] != value["size"]
                        or not linked or linked[0] != imported["track_id"] or value["track_id"] != linked[0]):
                    raise ValueError("receipt projection")
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
            errors.append({"kind": "acquisition_ledger_integrity", "attempt_id": aid})
    return errors
