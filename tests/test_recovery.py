from contextlib import closing
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import json

from test_vault import audio
from test_observatory import A, inventory
from suno_archive import recovery as r, preservation as p, observatory as o, phoenix, workbench
from suno_archive.vault import Vault

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.vault=Vault(self.root/"vault");self.vault.initialize()
        path=self.root/"inventory.json";path.write_text(json.dumps(inventory()))
        self.sid=o.import_inventory(self.vault,path)["snapshot_id"]
    def test_abandon_local_no_replay_or_publication(self):
        selected=p.plan_one(self.vault,self.sid,A,"wav")
        aid=p.claim(self.vault,selected,"owner_handoff")
        with self.assertRaises(ValueError): r.abandon_local(self.vault,aid,"stopped")
        r.abandon_local(self.vault,aid,"synthetic stopped operation",approved=True)
        source=audio(self.root/"test.wav");data=source.read_bytes()
        with self.assertRaisesRegex(ValueError,"abandoned"):
            p.publish(self.vault,aid,source,hashlib.sha256(data).hexdigest(),len(data))
        self.assertEqual(r.report(self.vault)["attempts"][0]["effective_disposition"],"LOCAL_ABANDONED")
        self.assertFalse(r.report(self.vault)["attempts"][0]["retry_authorized"])
        with self.assertRaises(ValueError): p.claim(self.vault,selected,"owner_handoff")
        self.assertTrue(self.vault.verify()["ok"])
    def test_ambiguous_provider_never_abandoned_or_retried(self):
        selected=p.plan_one(self.vault,self.sid,A,"wav",mode="synthetic")
        aid=p.claim(self.vault,selected,"synthetic")
        p.transition(self.vault,aid,"initial_in_flight","ambiguous")
        with self.assertRaises(ValueError): r.abandon_local(self.vault,aid,"stopped",approved=True)
        row=r.report(self.vault)["attempts"][0]
        self.assertEqual(row["effective_disposition"],"AMBIGUOUS_PROVIDER_INVOCATION")
        self.assertIsNone(row["observed_credit_delta"])
    def test_recovery_note_tampering(self):
        aid=p.claim(self.vault,p.plan_one(self.vault,self.sid,A,"wav"),"owner_handoff")
        r.abandon_local(self.vault,aid,"stopped",approved=True)
        with closing(self.vault._connect()) as conn: conn.execute("UPDATE recovery_notes SET reason='changed'")
        self.assertIn("recovery_note_integrity",[e["kind"] for e in self.vault.verify()["errors"]])
    def test_migrate_v6_backup_and_restore(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; PRAGMA user_version=6;")
        backup=self.root/"old-backup"
        phoenix.create(self.vault,backup,approved=True)
        phoenix.restore(backup,self.root/"restored",approved=True)
        self.assertEqual(o.migrate(Vault(self.root/"restored"))["schema_version"],8)
        self.assertTrue(Vault(self.root/"restored").verify()["ok"])
    def test_backup_unexpected_empty_dir(self):
        backup=self.root/"backup";phoenix.create(self.vault,backup,approved=True)
        (backup/"unexpected").mkdir()
        self.assertFalse(phoenix.verify_backup(backup)["ok"])
    def test_restore_manifest_swap_detected(self):
        backup=self.root/"backup";phoenix.create(self.vault,backup,approved=True)
        real=phoenix.parse_manifest;calls=0
        def swapped(root):
            nonlocal calls
            result=real(root);calls+=1
            if calls==2: result["catalogue.sqlite3"]="0"*64
            return result
        with patch("suno_archive.phoenix.parse_manifest",side_effect=swapped):
            with self.assertRaisesRegex(ValueError,"manifest changed"):
                phoenix.restore(backup,self.root/"restore",approved=True)
        self.assertFalse((self.root/"restore").exists())
    def test_bounded_hash_rejects_file_growth(self):
        source=self.root/"sample";source.write_bytes(b"abcdef")
        with self.assertRaisesRegex(ValueError,"grew"):
            workbench.bounded_hash(source,3)
        with self.assertRaisesRegex(ValueError,"shortened"):
            workbench.bounded_hash(source,8)
