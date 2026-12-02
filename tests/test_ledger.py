from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_vault import audio
from suno_archive import ledger as l, observatory as o
from suno_archive.vault import Vault

def album(root,vault):
    with patch("suno_archive.vault.inspect_media",return_value={"format":{"format_name":"wav"},"streams":[]}):
        tracks=[vault.import_file(audio(root/f"track{i}.wav",i*100)) for i in (1,2)]
    rid=l.create_release(vault,"Synthetic Album","First","album","Synthetic Artist",publication_date="2026-01-01")["release_id"]
    for i,t in enumerate(tracks,1):
        l.assign_track(vault,rid,t["import_id"],1,i)
        l.identifier(vault,"track",t["track_id"],"ISRC",f"USABC260000{i}")
        lyric=root/f"lyric{i}.txt"; lyric.write_text("Synthetic lyric "+str(i))
        l.attach(vault,"track",t["track_id"],"lyrics",lyric,sensitive=False)
    cover=root/"cover.png"
    import base64
    cover.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ9kAAAAASUVORK5CYII="))
    l.attach(vault,"release",rid,"artwork",cover,sensitive=False)
    l.identifier(vault,"release",rid,"GTIN","012345678905")
    l.distribution(vault,rid,"published","Synthetic Distributor","2026-01-01",{"platform_id":"fixture"})
    return rid,tracks

def rights(domain="composition"):
    return {"domain":domain,"claim":None,"holders":None,"licence":None,"licence_version":None,
            "attribution":None,"commercial_use":"unknown","distribution":"unknown","effective_date":None}

class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.vault=Vault(self.root/"vault"); self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)

    def test_conflict_correction_and_unknown_rights(self):
        t=self.tracks[0]["track_id"]
        first=l.assertion(self.vault,"track",t,"composer","OWNER_ASSERTED","A")
        l.assertion(self.vault,"track",t,"composer","DISPUTED","B")
        l.assertion(self.vault,"track",t,"composer","OWNER_ASSERTED","C",supersedes=first["id"])
        l.assertion(self.vault,"track",t,"rights","UNKNOWN",rights())
        self.assertEqual(len(l.dossier(self.vault,"track",t)["assertions"]),4)
        self.assertTrue(self.vault.verify()["ok"])
        with self.assertRaises(ValueError):
            l.assertion(self.vault,"track",t,"artist","OWNER_ASSERTED","C",supersedes=first["id"])

    def test_identifiers_and_editions(self):
        other=l.create_release(self.vault,"Synthetic Album","Second","album","Synthetic Artist",parent_id=self.rid)["release_id"]
        self.assertNotEqual(other,self.rid)
        for bad in ("123","012345678904"):
            with self.assertRaises(ValueError): l.identifier(self.vault,"release",other,"GTIN",bad)
        with self.assertRaises(sqlite3.IntegrityError):
            l.identifier(self.vault,"release",other,"GTIN","0012345678905")
        with self.assertRaises(ValueError):
            l.identifier(self.vault,"track",self.tracks[1]["track_id"],"ISRC","bad")
        with self.assertRaises(sqlite3.IntegrityError):
            l.assign_track(self.vault,self.rid,self.tracks[1]["import_id"],1,1)

    def test_evidence_dedup_and_tampering(self):
        cover=self.root/"cover.png"
        e=l.attach(self.vault,"release",self.rid,"historical_document",cover)
        d=l.dossier(self.vault,"release",self.rid)
        self.assertEqual(len(d["evidence"]),2)
        self.assertEqual(len({x["digest"] for x in d["evidence"]}),1)
        self.assertEqual(l.evidence_path(self.vault,e["sha256"]).read_bytes(),cover.read_bytes())
        l.evidence_path(self.vault,e["sha256"]).write_bytes(b"tampered")
        self.assertIn("evidence_integrity",[x["kind"] for x in self.vault.verify()["errors"]])

    def test_dossier_deterministic_and_associated_evidence(self):
        d=l.release_detail(self.vault,self.rid)
        self.assertEqual(json.dumps(d,sort_keys=True),json.dumps(l.release_detail(self.vault,self.rid),sort_keys=True))
        self.assertEqual([x["position"] for x in d["tracks"]],[1,2])
        self.assertEqual(d["distribution"][0]["event"],"published")
        e=d["dossier"]["evidence"][0]["id"]
        with self.assertRaises(ValueError):
            l.assertion(self.vault,"track",self.tracks[0]["track_id"],"rights","DOCUMENT_SUPPORTED",rights(),evidence_id=e)

    def test_interrupted_assertion(self):
        before=l.dossier(self.vault,"release",self.rid)
        with self.assertRaises(RuntimeError):
            with l.transaction(self.vault) as conn:
                conn.execute("INSERT INTO distribution_events(release_id,event,distributor,details) VALUES (?,?,?,?)",
                             (self.rid,"withdrawal","Synthetic","{}"))
                raise RuntimeError("fault")
        self.assertEqual(len(l.release_detail(self.vault,self.rid)["distribution"]),1)
        self.assertEqual(l.dossier(self.vault,"release",self.rid),before)

    def test_assertion_corruption(self):
        row=l.assertion(self.vault,"release",self.rid,"owner_notes","OWNER_ASSERTED","original")
        with closing(self.vault._connect()) as conn:
            conn.execute("UPDATE assertions SET value='null' WHERE id=?",(row["id"],))
        self.assertIn("provenance_assertion_integrity",[e["kind"] for e in self.vault.verify()["errors"]])

    def test_migration_v3(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; DROP TABLE vault_identity; DROP TABLE distribution_events; DROP TABLE assertions; DROP TABLE evidence_links;"
                               "DROP TABLE evidence_objects; DROP TABLE identifiers; DROP TABLE release_tracks;"
                               "DROP TABLE releases; PRAGMA user_version=3;")
        original=self.vault.catalogue()
        self.assertEqual(o.migrate(self.vault),{"schema_version":8,"migrated":True})
        self.assertEqual(self.vault.catalogue(),original)
        self.assertEqual(o.migrate(self.vault),{"schema_version":8,"migrated":False})
