import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from test_ledger import album
from suno_archive import foundry as f, ledger as l
from suno_archive.integrity import object_path
from suno_archive.vault import Vault

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"requires FFmpeg")
class FoundryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.vault=Vault(self.root/"vault"); self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)

    def test_offline_repeat_export_and_independent_verification(self):
        original=self.vault.db.read_bytes()
        with patch("socket.socket",side_effect=AssertionError("network")):
            a=f.export_package(self.vault,self.rid,self.root/"one",approved=True)
            b=f.export_package(self.vault,self.rid,self.root/"two",approved=True)
        self.assertEqual(a["package_id"],b["package_id"])
        self.assertEqual((self.root/"one/SHA256SUMS").read_bytes(),(self.root/"two/SHA256SUMS").read_bytes())
        self.assertTrue(f.verify_package(self.root/"two")["ok"])
        self.assertEqual(self.vault.db.read_bytes(),original)
        self.assertTrue(self.vault.verify()["ok"])
        for t in self.tracks:
            self.assertEqual(hashlib.sha256(object_path(self.vault.root,t["sha256"]).read_bytes()).hexdigest(),t["sha256"])

    def test_modes_and_explicit_document_selection(self):
        doc=self.root/"private.txt"; doc.write_text("synthetic private evidence")
        eid=l.attach(self.vault,"release",self.rid,"rights_document",doc)["evidence_id"]
        f.export_package(self.vault,self.rid,self.root/"private",approved=True,selected=[eid])
        self.assertTrue((self.root/"private/provenance"/(eid+".bin")).is_file())
        f.export_package(self.vault,self.rid,self.root/"public",approved=True,mode="distributor")
        self.assertFalse(list((self.root/"public/provenance").iterdir()))
        with self.assertRaises(ValueError):
            f.export_package(self.vault,self.rid,self.root/"bad",approved=True,mode="distributor",selected=[eid])
        self.assertFalse((self.root/"bad").exists())

    def test_preflight_corruption_and_rights(self):
        r=f.preflight(self.vault,self.rid)
        self.assertIn("RIGHTS_REVIEW_REQUIRED",r["status"])
        self.assertIn("RELEASE_PACKAGE_COMPLETE",r["status"])
        object_path(self.vault.root,self.tracks[0]["sha256"]).unlink()
        self.assertIn("RECONSTRUCTION_BLOCKED",f.preflight(self.vault,self.rid)["status"])
        with self.assertRaises(ValueError):
            f.export_package(self.vault,self.rid,self.root/"bad",approved=True)
        self.assertFalse((self.root/"bad").exists())

    def test_no_clobber_symlink_and_approval(self):
        existing=self.root/"existing"; existing.mkdir()
        with self.assertRaises(FileExistsError):
            f.export_package(self.vault,self.rid,existing,approved=True)
        with self.assertRaises(ValueError):
            f.export_package(self.vault,self.rid,self.root/"no")
        link=self.root/"link"; link.symlink_to(existing,target_is_directory=True)
        with self.assertRaises(ValueError):
            f.export_package(self.vault,self.rid,link/"package",approved=True)
        self.assertFalse(list(existing.iterdir()))

    def test_atomic_race_and_manifest_tamper(self):
        dest=self.root/"race"
        real=f.publish_directory
        def race(stage,target):
            target.mkdir()
            real(stage,target)
        with patch("suno_archive.foundry.publish_directory",side_effect=race):
            with self.assertRaises(OSError):
                f.export_package(self.vault,self.rid,dest,approved=True)
        self.assertFalse(list(dest.iterdir()))
        self.assertFalse(list(self.root.glob(".release-stage-*")))
        f.export_package(self.vault,self.rid,self.root/"good",approved=True)
        (self.root/"good/README.md").write_text("changed")
        self.assertFalse(f.verify_package(self.root/"good")["ok"])
