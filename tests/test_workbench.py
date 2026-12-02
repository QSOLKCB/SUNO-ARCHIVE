from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_vault import audio
from test_ledger import album
from suno_archive import workbench as w, ledger as l, phoenix as p, observatory as o
from suno_archive.vault import Vault
from suno_archive.integrity import object_path

class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.vault=Vault(self.root/"vault"); self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)
        self.inbox=self.root/"inbox"; self.inbox.mkdir()
        self.song=audio(self.inbox/"new.wav",321)
        (self.inbox/"new.txt").write_text("<script>synthetic lyrics</script>")

    def test_plan_and_stale_rejection(self):
        before=self.vault.db.read_bytes()
        first=w.plan(self.vault,self.inbox)
        self.assertEqual(first,w.plan(self.vault,self.inbox))
        self.assertEqual(self.vault.db.read_bytes(),before)
        self.assertEqual(first["items"][0]["suggested_audio_names"],["new.wav"])
        self.song.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"stale"):
            w.apply(self.vault,self.inbox,first["plan_id"],{"new.wav":{"track_id":None}},approved=True)

    def test_batch_results_and_duplicate_bytes(self):
        first=w.plan(self.vault,self.inbox)
        choices={"new.wav":{"track_id":None},"new.txt":{"subject_kind":"release","subject_id":self.rid,"role":"lyrics","sensitive":True}}
        with patch("suno_archive.vault.inspect_media",return_value={"format":{"format_name":"wav"},"streams":[]}):
            result=w.apply(self.vault,self.inbox,first["plan_id"],choices,approved=True)
        self.assertEqual([x["state"] for x in result["items"]],["completed","completed"])
        self.assertEqual(w.lyrics(self.vault,result["items"][0]["result"]["evidence_id"])["text"],"<script>synthetic lyrics</script>")
        second=w.plan(self.vault,self.inbox)
        self.assertTrue(all(x["duplicate_bytes"] for x in second["items"]))
        result2=w.apply(self.vault,self.inbox,second["plan_id"],choices,approved=True)
        self.assertTrue(result2["items"][0]["result"]["already_attached"])
        self.assertTrue(result2["items"][1]["result"]["already_imported"])
        self.assertTrue(self.vault.verify()["ok"])

    def test_unsafe_source_and_expected_digest(self):
        (self.inbox/"unsafe.wav").symlink_to(self.song)
        with self.assertRaises(ValueError): w.plan(self.vault,self.inbox)
        with self.assertRaises(ValueError): self.vault.import_file(self.song,expected_digest="0"*64)
        self.assertTrue(self.vault.verify()["ok"])

    def test_append_only_edit_and_stale_history(self):
        tid=self.tracks[0]["track_id"]
        value={"operation":"assert","args":{"kind":"track","identity":tid,"field":"title","classification":"OWNER_ASSERTED",
               "value":"Corrected","supersedes":None,"evidence_id":None,"expected_current":[]}}
        first=w.edit(self.vault,value)
        with self.assertRaisesRegex(ValueError,"stale"): w.edit(self.vault,value)
        value["args"].update(value="Final",supersedes=first["id"],expected_current=[first["id"]])
        w.edit(self.vault,value)
        self.assertEqual(l.release_detail(self.vault,self.rid)["tracks"][0]["title"],"Final")
        self.assertEqual(len(l.dossier(self.vault,"track",tid)["assertions"]),2)

    def test_migrate_v5_and_restore_old_backup(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; PRAGMA user_version=5;")
        backup=self.root/"v5-backup"
        p.create(self.vault,backup,approved=True)
        self.assertTrue(p.verify_backup(backup)["ok"])
        restored=Vault(self.root/"restore")
        p.restore(backup,restored.root,approved=True)
        self.assertEqual(o.migrate(restored)["schema_version"],8)
        self.assertTrue(restored.verify()["ok"])

    def test_batch_failed_item_preserves_outcome(self):
        plan=w.plan(self.vault,self.inbox)
        with patch("suno_archive.vault.inspect_media",side_effect=ValueError("fault")):
            result=w.apply(self.vault,self.inbox,plan["plan_id"],{"new.wav":{"track_id":None}},approved=True)
        self.assertEqual(result["items"][0]["state"],"failed")
        with self.assertRaises(sqlite3.IntegrityError):
            w.apply(self.vault,self.inbox,plan["plan_id"],{"new.wav":{"track_id":None}},approved=True)

    def test_backup_roots(self):
        root=self.root/"backups";root.mkdir()
        with self.assertRaises(ValueError): w.backup_path(root,"../vault")
        p.create(self.vault,root/"one",approved=True)
        self.assertEqual(w.backups(root)["backups"][0]["name"],"one")
        self.assertTrue(p.verify_backup(w.backup_path(root,"one"))["ok"])
