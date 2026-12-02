from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import threading

from test_ledger import album
from suno_archive import phoenix as p, ledger as l, foundry as f, observatory as o
from suno_archive.vault import Vault
from suno_archive.integrity import object_path

class PhoenixTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.vault=Vault(self.root/"vault"); self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)
        self.backup=self.root/"backup"

    def create(self):
        return p.create(self.vault,self.backup,approved=True)

    def test_backup_restore_and_reconstruction(self):
        original=f.export_package(self.vault,self.rid,self.root/"reference",approved=True)
        meta=self.create()["metadata"]
        self.assertTrue(p.verify_backup(self.backup)["ok"])
        shutil.rmtree(self.vault.root) # disposable fixture only
        dest=self.root/"different-location"
        p.restore(self.backup,dest,approved=True)
        restored=Vault(dest)
        self.assertTrue(restored.verify()["ok"])
        for t in self.tracks:
            self.assertTrue(object_path(dest,t["sha256"]).exists())
        result=f.export_package(restored,self.rid,self.root/"reconstructed",approved=True)
        self.assertEqual(result["package_id"],original["package_id"])
        self.assertTrue(f.verify_package(self.root/"reconstructed")["ok"])
        self.assertEqual(meta["vault_id"],p.create(restored,self.root/"again",approved=True)["metadata"]["vault_id"])

    def test_missing_corrupt_and_manifest(self):
        self.create()
        obj=object_path(self.backup,self.tracks[0]["sha256"])
        data=obj.read_bytes()
        obj.write_bytes(b"bad")
        self.assertFalse(p.verify_backup(self.backup)["ok"])
        obj.write_bytes(data)
        obj.unlink()
        self.assertFalse(p.verify_backup(self.backup)["ok"])
        obj.write_bytes(data)
        manifest=self.backup/"SHA256SUMS"
        old=manifest.read_bytes()
        manifest.write_bytes(old+old.splitlines(keepends=True)[0])
        self.assertFalse(p.verify_backup(self.backup)["ok"])
        manifest.write_bytes(old+b"0"*64+b"  ../outside\n")
        self.assertFalse(p.verify_backup(self.backup)["ok"])
        manifest.write_bytes(old)
        (self.backup/"catalogue.sqlite3").unlink()
        self.assertFalse(p.verify_backup(self.backup)["ok"])
        with self.assertRaises(ValueError):
            p.restore(self.backup,self.root/"bad",approved=True)
        self.assertFalse((self.root/"bad").exists())

    def test_source_residue_and_orphans(self):
        residue=self.vault.staging/"partial"; residue.write_bytes(b"x")
        with self.assertRaises(ValueError): self.create()
        self.assertTrue(residue.exists()); residue.unlink()
        shard=self.vault.store/"ff"; shard.mkdir()
        (shard/("f"*64)).write_bytes(b"x")
        with self.assertRaises(ValueError): self.create()
        self.assertFalse(self.backup.exists())

    def test_no_clobber_and_interruption(self):
        with patch("suno_archive.phoenix.foundry.copy_checked",side_effect=OSError("fault")):
            with self.assertRaises(OSError): self.create()
        self.assertFalse(self.backup.exists())
        self.create()
        with self.assertRaises(FileExistsError): self.create()
        dest=self.root/"restore"
        with patch("suno_archive.phoenix.foundry.publish_directory",side_effect=OSError("fault")):
            with self.assertRaises(OSError): p.restore(self.backup,dest,approved=True)
        self.assertFalse(dest.exists())
        self.assertTrue(p.verify_backup(self.backup)["ok"])
        dest.mkdir()
        with self.assertRaises(FileExistsError): p.restore(self.backup,dest,approved=True)

    def test_compare_and_symlink(self):
        self.create()
        l.assertion(self.vault,"release",self.rid,"owner_notes","OWNER_ASSERTED","synthetic addition")
        second=self.root/"second"
        p.create(self.vault,second,approved=True)
        diff=p.compare(self.backup,second)
        self.assertEqual(len(diff["new_assertions"]),1)
        self.assertEqual(diff["changed_release_editions"],[self.rid])
        (second/"extra").symlink_to(self.backup/"BACKUP.json")
        self.assertFalse(p.verify_backup(second)["ok"])

    def test_writer_reservation_and_wal(self):
        with closing(self.vault._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        original=p.copy_db
        seen=[]
        def check(source,target):
            with closing(sqlite3.connect(source,timeout=0)) as other:
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
                seen.append(True)
            original(source,target)
        with patch("suno_archive.phoenix.copy_db",side_effect=check):
            self.create()
        self.assertEqual(seen,[True])
        self.assertTrue(p.verify_backup(self.backup)["ok"])

    def test_migrate_v4_identity_stable(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; DROP TABLE vault_identity; PRAGMA user_version=4;")
        self.assertEqual(o.migrate(self.vault)["schema_version"],7)
        first=self.create()["metadata"]["vault_id"]
        self.assertFalse(o.migrate(self.vault)["migrated"])
        self.assertEqual(p.create(self.vault,self.root/"second",approved=True)["metadata"]["vault_id"],first)

    def test_empty_vault_backup(self):
        empty=Vault(self.root/"empty"); empty.initialize()
        p.create(empty,self.backup,approved=True)
        self.assertTrue(p.verify_backup(self.backup)["ok"])
        self.assertTrue(p.restore(self.backup,self.root/"new",approved=True)["ok"])
