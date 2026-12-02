import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from test_ledger import album, rights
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

    def test_private_rights_projection_excludes_unrestricted_values(self):
        value=rights("artwork")
        value.update(claim="https://private.invalid/synthetic-token",
                     holders=["SYNTHETIC_HOLDER_SECRET"],licence="SYNTHETIC_LICENCE_SECRET",
                     licence_version="SYNTHETIC_VERSION_SECRET",attribution="SYNTHETIC_ATTRIBUTION_SECRET",
                     commercial_use="allowed",distribution="unknown",effective_date="2026-01-01")
        assertion=l.assertion(self.vault,"release",self.rid,"rights","OWNER_ASSERTED",value,
                              source="SYNTHETIC_SOURCE_SECRET")
        dest=self.root/"private-rights"
        f.export_package(self.vault,self.rid,dest,approved=True)
        projection=json.loads((dest/"provenance/ledger.json").read_text())
        entry=next(a for a in projection["release"]["assertions"] if a["id"]==assertion["id"])
        self.assertEqual(entry["value"],{"domain":"artwork","commercial_use":"allowed",
                         "distribution":"unknown","effective_date":"2026-01-01"})
        for path in dest.rglob("*.json"):
            self.assertNotIn("SECRET",path.read_text())
            self.assertNotIn("private.invalid",path.read_text())
        self.assertEqual(l.dossier(self.vault,"release",self.rid)["assertions"][0]["value"],value)

    def test_credit_corrections_and_competing_claims(self):
        tid=self.tracks[0]["track_id"]
        old=l.assertion(self.vault,"track",tid,"composer","OWNER_ASSERTED","https://private.invalid/old")
        middle=l.assertion(self.vault,"track",tid,"composer","OWNER_ASSERTED","Incorrect",
                           supersedes=old["id"])
        l.assertion(self.vault,"track",tid,"composer","OWNER_ASSERTED","Corrected",
                    supersedes=middle["id"])
        l.assertion(self.vault,"track",tid,"composer","DISPUTED","Competing")
        for mode in ("private","distributor"):
            dest=self.root/("credits-"+mode)
            f.export_package(self.vault,self.rid,dest,mode=mode,approved=True)
            meta=json.loads((dest/"RELEASE.json").read_text())
            self.assertEqual(meta["tracks"][0]["credits"],
                             [{"field":"composer","classification":"OWNER_ASSERTED","value":"Corrected"},
                              {"field":"composer","classification":"DISPUTED","value":"Competing"}])
        self.assertEqual(len(l.dossier(self.vault,"track",tid)["assertions"]),4)

    def test_current_rights_evidence_checked_regardless_of_role(self):
        doc=self.root/"historical.txt"
        original=b"synthetic historical evidence"
        doc.write_bytes(original)
        subjects=[("release",self.rid,("artwork",))]
        subjects.extend(("track",t["track_id"],("composition","sound_recording","lyrics"))
                        for t in self.tracks)
        for kind,identity,domains in subjects:
            attached=l.attach(self.vault,kind,identity,"historical_document",doc)
            for domain in domains:
                value=rights(domain)
                value.update(commercial_use="allowed",distribution="allowed")
                l.assertion(self.vault,kind,identity,"rights","DOCUMENT_SUPPORTED",value,
                            evidence_id=attached["evidence_id"])
        before=f.preflight(self.vault,self.rid)
        self.assertEqual(before["rights_review"],[])
        path=l.evidence_path(self.vault,attached["sha256"])
        for damaged in (b"corrupt",None):
            if damaged is None:
                path.unlink()
            else:
                path.write_bytes(damaged)
            with self.subTest(damaged=damaged):
                for mode in ("private","distributor"):
                    report=f.preflight(self.vault,self.rid,mode)
                    self.assertIn("RIGHTS_REVIEW_REQUIRED",report["status"])
                    self.assertEqual({i["subject_id"] for i in report["rights_review"]
                                      if i["reason"]=="missing_or_corrupt_rights_evidence"},
                                     {identity for _,identity,_ in subjects})
        path.write_bytes(original)
        self.assertEqual(f.preflight(self.vault,self.rid)["rights_review"],[])

    def test_superseded_rights_reference_does_not_block_current_evidence(self):
        tid=self.tracks[0]["track_id"]
        doc=self.root/"old.txt"; doc.write_text("obsolete")
        old=l.attach(self.vault,"track",tid,"historical_document",doc)
        value=rights()
        value.update(commercial_use="allowed",distribution="allowed")
        prior=l.assertion(self.vault,"track",tid,"rights","DOCUMENT_SUPPORTED",value,
                          evidence_id=old["evidence_id"])
        doc.write_text("replacement")
        new=l.attach(self.vault,"track",tid,"historical_document",doc)
        l.assertion(self.vault,"track",tid,"rights","DOCUMENT_SUPPORTED",value,
                    supersedes=prior["id"],evidence_id=new["evidence_id"])
        l.evidence_path(self.vault,old["sha256"]).unlink()
        report=f.preflight(self.vault,self.rid)
        self.assertFalse(any(i.get("evidence_id")==old["evidence_id"] for i in report["rights_review"]))

    def test_traversal_failure_returns_failed_verification(self):
        dest=self.root/"walk-failure"
        f.export_package(self.vault,self.rid,dest,approved=True)
        real_walk=f.os.walk
        def walk_with_error(*args,**kwargs):
            # Simulate scandir failing while all manifested files remain readable.
            yield from real_walk(*args,**kwargs)
            if kwargs.get("onerror"):
                kwargs["onerror"](PermissionError("synthetic unreadable directory"))
        with patch("suno_archive.foundry.os.walk",side_effect=walk_with_error):
            report=f.verify_package(dest)
        self.assertFalse(report["ok"])
        self.assertIn("directory_traversal_failed",report["errors"])
        self.assertTrue(f.verify_package(dest)["ok"])
