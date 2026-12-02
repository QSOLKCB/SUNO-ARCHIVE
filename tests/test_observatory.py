from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_vault import audio
from suno_archive import observatory as o
from suno_archive.integrity import object_path
from suno_archive.vault import Vault

A = "00000000-0000-4000-8000-000000000001"
B = "00000000-0000-4000-8000-000000000002"

def inventory():
    return {"schema": 1, "provider": "suno", "scope": "synthetic",
            "observed_at": "2026-01-01T00:00:00Z",
            "pages": [{"request_cursor": None, "next_cursor": "p1",
                       "items": [{"id": A, "title": "Same title"}]},
                      {"request_cursor": "p1", "next_cursor": None,
                       "items": [{"id": B, "title": "Same title"}]}]}

class ObservatoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = Vault(self.root / "vault")
        self.vault.initialize()
        self.path = self.root / "inventory.json"

    def ingest(self, value=None):
        self.path.write_text(json.dumps(inventory() if value is None else value))
        return o.import_inventory(self.vault, self.path)

    def media(self, name="Same title.wav", amplitude=123):
        # Focus these tests on catalogue semantics; ARCHIVE-001 tests exercise ffprobe.
        with patch("suno_archive.vault.inspect_media", return_value={"format": {}, "streams": []}):
            return self.vault.import_file(audio(self.root / name, amplitude))

    def test_migration_preserves_existing_objects(self):
        original = self.media()
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; DROP TABLE vault_identity; DROP TABLE distribution_events; DROP TABLE assertions; DROP TABLE evidence_links; DROP TABLE evidence_objects; DROP TABLE identifiers; DROP TABLE release_tracks; DROP TABLE releases; "
                               "DROP TABLE acquisition_receipts; DROP TABLE acquisition_events; "
                               "DROP TABLE acquisition_attempts; DROP TABLE provider_links; DROP TABLE inventory_items; "
                               "DROP TABLE inventory_snapshots; PRAGMA user_version=1;")
        self.assertTrue(self.vault.verify()["ok"])
        with self.assertRaisesRegex(ValueError, "migrate"):
            o.snapshots(self.vault)
        self.assertTrue(o.migrate(self.vault)["migrated"])
        self.assertFalse(o.migrate(self.vault)["migrated"])
        self.assertTrue(self.vault.verify()["ok"])
        self.assertEqual(self.vault.catalogue()[0]["sha256"], original["sha256"])
        self.assertEqual(self.ingest()["items"], 2)

    def test_idempotence_and_immutable_history(self):
        first = self.ingest()
        self.assertTrue(self.ingest()["already_imported"])
        newer = inventory()
        newer["observed_at"] = "2026-01-02T00:00:00Z"
        newer["pages"][0]["items"][0]["title"] = "New title"
        second = self.ingest(newer)
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual(len(o.snapshots(self.vault)), 2)
        self.assertEqual(o.reconcile(self.vault, first["snapshot_id"])["songs"][0]["title"], "Same title")
        self.assertTrue(self.vault.verify()["ok"])

    def test_bad_pagination_atomic(self):
        for variant in range(6):
            value = inventory()
            if variant == 0:
                value["pages"].pop()
            elif variant == 1:
                value["pages"][1]["request_cursor"] = "p2"
            elif variant == 2:
                value["pages"][1]["items"][0]["id"] = A
            elif variant == 3:
                value["pages"][1]["next_cursor"] = "p1"
            elif variant == 4:
                value["pages"][0]["next_cursor"] = "raw-secret-cursor"
            else:
                value["pages"][0]["next_cursor"] = None
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                self.ingest(value)
        self.assertEqual(o.snapshots(self.vault), [])

    def test_bad_identity_and_fields(self):
        for variant in range(5):
            value = inventory()
            if variant == 0:
                value["pages"][0]["items"][0]["id"] = "share-token"
            elif variant == 1:
                value["pages"][0]["items"][0]["url"] = "secret"
            elif variant == 2:
                value["observed_at"] = "2026-01-01"
            elif variant == 3:
                value["schema"] = True
            else:
                value["pages"][0]["items"][0]["title"] = 123
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                self.ingest(value)
        self.assertEqual(o.snapshots(self.vault), [])

    def test_duplicate_json_keys(self):
        self.path.write_text('{"schema":1,"schema":1}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            o.import_inventory(self.vault, self.path)

    def test_explicit_links_and_hash_coverage(self):
        snapshot = self.ingest()["snapshot_id"]
        first = self.media()
        second = self.media("other.wav", 321)
        before = o.reconcile(self.vault, snapshot)
        self.assertEqual(before["counts"]["unlinked"], 2)
        self.assertEqual(before["verified_coverage_percent"], 0)
        o.link(self.vault, snapshot, A, first["track_id"])
        self.assertTrue(o.link(self.vault, snapshot, A, first["track_id"])["already_linked"])
        with self.assertRaises(ValueError):
            o.link(self.vault, snapshot, A, second["track_id"])
        with self.assertRaises(ValueError):
            o.link(self.vault, snapshot, B, first["track_id"])
        report = o.reconcile(self.vault, snapshot)
        self.assertEqual(report["verified_coverage_percent"], 50)
        self.assertEqual(report["local_unlinked_tracks"], [second["track_id"]])
        obj = object_path(self.vault.root, first["sha256"])
        obj.write_bytes(b"corrupt")
        report = o.reconcile(self.vault, snapshot)
        self.assertEqual(report["counts"]["linked_integrity_failed"], 1)
        self.assertEqual(report["verified_coverage_percent"], 0)
        self.assertEqual(obj.read_bytes(), b"corrupt")
        obj.unlink()
        self.assertEqual(o.reconcile(self.vault, snapshot)["counts"]["linked_integrity_failed"], 1)

    def test_empty_inventory_and_outside_snapshot(self):
        snapshot = self.ingest()["snapshot_id"]
        local = self.media()
        o.link(self.vault, snapshot, A, local["track_id"])
        empty = inventory()
        empty["pages"] = [{"request_cursor": None, "next_cursor": None, "items": []}]
        latest = self.ingest(empty)["snapshot_id"]
        result = o.reconcile(self.vault, latest)
        self.assertIsNone(result["verified_coverage_percent"])
        self.assertEqual(result["linked_songs_outside_snapshot"], [A])
        self.assertEqual(o.reconcile(self.vault, snapshot)["verified_coverage_percent"], 50)

    def test_shared_object_hashed_once(self):
        snapshot = self.ingest()["snapshot_id"]
        first, second = self.media(), self.media("copy.wav")
        self.assertEqual(first["sha256"], second["sha256"])
        o.link(self.vault, snapshot, A, first["track_id"])
        o.link(self.vault, snapshot, B, second["track_id"])
        report = o.reconcile(self.vault, snapshot)
        self.assertEqual(report["checked_objects"], 1)
        self.assertEqual(report["verified_coverage_percent"], 100)

    def test_projection_corruption_detected(self):
        snapshot = self.ingest()["snapshot_id"]
        with closing(self.vault._connect()) as conn:
            conn.execute("UPDATE inventory_items SET title='tampered' WHERE song_id=?", (A,))
        with self.assertRaisesRegex(ValueError, "projection"):
            o.reconcile(self.vault, snapshot)
        self.assertFalse(self.vault.verify()["ok"])
        with self.assertRaises(ValueError):
            self.ingest()

    def test_unknown_song_and_track(self):
        snapshot = self.ingest()["snapshot_id"]
        local = self.media()
        with self.assertRaisesRegex(ValueError, "not in"):
            o.link(self.vault, snapshot, "00000000-0000-4000-8000-000000000003", local["track_id"])
        with self.assertRaisesRegex(ValueError, "unknown local"):
            o.link(self.vault, snapshot, A, "missing")
        self.assertEqual(o.reconcile(self.vault, snapshot)["counts"]["unlinked"], 2)

if __name__ == "__main__":
    unittest.main()
