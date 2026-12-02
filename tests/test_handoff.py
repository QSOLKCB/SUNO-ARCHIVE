"""Synthetic-only intake, identity, ZIP, publication and recovery regressions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import errno
import hashlib
import json
from pathlib import Path
import random
import shutil
import sqlite3
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from test_vault import audio
from test_observatory import A, B, inventory
from suno_archive import handoff as h, zip_intake as z, ledger, observatory as o, phoenix, foundry
from suno_archive.integrity import object_path, hash_file
from suno_archive.local_media import validate_local
from suno_archive.vault import Vault

def sha(data): return hashlib.sha256(data).hexdigest()

def metadata(path,fmt,size):
    return {"format":{"format_name":fmt},"streams":[{"codec_type":"audio","codec_name":"pcm_s16le",
            "sample_rate":8000,"channels":1}],"validation":"synthetic_test_stub"}

class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.vault=Vault(self.root/"vault");self.vault.initialize()
        self.source=audio(self.root/"recording.wav")
        self.data=self.source.read_bytes()
        path=self.root/"inventory.json";path.write_text(json.dumps(inventory()))
        self.snapshot=o.import_inventory(self.vault,path)["snapshot_id"]

    def apply(self,source=None,declaration=None):
        source=source or self.source
        plan=h.plan(self.vault,source)
        with patch("suno_archive.handoff.validate_local",side_effect=metadata):
            return h.apply(self.vault,source,plan["plan_id"],declaration or {"source":"authorized_local"},approved=True)

    def counts(self):
        with closing(self.vault._connect()) as conn:
            return tuple(conn.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in
                         ("objects","tracks","handoff_items","handoff_runs","provider_links"))

    def test_quarantine_identity_and_duplicate_receipts(self):
        plan=h.plan(self.vault,self.source)
        self.assertEqual(plan,h.plan(self.vault,self.source))
        self.assertEqual(self.counts(),(0,0,0,0,0))
        first=self.apply(declaration={"source":"official_browser","claims":{"0":{"resource_id":A,"requested_format":"wav"}}})
        item=first["items"][0]["receipt"]
        self.assertEqual(self.counts(),(1,0,1,1,0))
        self.assertEqual(h.history(self.vault)["unresolved_audio"],1)
        self.assertEqual(o.reconcile(self.vault,self.snapshot)["verified_coverage_percent"],0)
        self.assertEqual(item["ownership"],"UNKNOWN")
        self.assertIsNone(item["allocation_delta"])
        self.assertTrue(self.vault.verify()["ok"])
        with self.assertRaises(ValueError):
            h.bind(self.vault,item["id"],{"mode":"provider","snapshot_id":self.snapshot,"song_id":B},approved=True)
        bound=h.bind(self.vault,item["id"],{"mode":"provider","snapshot_id":self.snapshot,"song_id":A},approved=True)
        second=self.apply(declaration={"source":"authorized_local","claims":{"0":{"binding":{
            "mode":"provider","snapshot_id":self.snapshot,"song_id":B}}}})
        self.assertNotEqual(item["id"],second["items"][0]["receipt"]["id"])
        self.assertNotEqual(bound["track_id"],second["items"][0]["binding"]["track_id"])
        self.assertTrue(second["items"][0]["receipt"]["object_reused"])
        self.assertEqual(self.counts(),(1,2,2,2,2))
        self.assertEqual(o.reconcile(self.vault,self.snapshot)["verified_coverage_percent"],100)
        self.assertEqual(object_path(self.vault.root,sha(self.data)).read_bytes(),self.data)
        self.assertTrue(self.vault.verify()["ok"])

    def test_inventory_link_respects_locally_bound_resource(self):
        claim = {"resource_id": A, "binding": {"mode": "local", "track_id": None}}
        entry = self.apply(declaration={"source": "official_browser", "claims": {"0": claim}})["items"][0]
        track = entry["binding"]["track_id"]
        with self.assertRaisesRegex(ValueError, "declared handoff resource"):
            o.link(self.vault, self.snapshot, B, track)
        self.assertEqual(o.reconcile(self.vault, self.snapshot)["counts"]["unlinked"], 2)
        o.link(self.vault, self.snapshot, A, track)
        self.assertTrue(self.vault.verify()["ok"])
        # Old candidates could already contain the contradictory association.
        with closing(self.vault._connect()) as conn:
            conn.execute("UPDATE provider_links SET song_id=? WHERE track_id=?", (B, track))
        self.assertIn("handoff_ledger_integrity", [e["kind"] for e in self.vault.verify()["errors"]])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_distributor_uses_explicit_track_title_and_bounded_validation(self):
        source = audio(self.root / "private-session-notes.wav")
        claim = {"binding": {"mode": "local", "track_id": None}}
        bound = self.apply(source, {"source": "authorized_local", "claims": {"0": claim}})["items"][0]["binding"]
        release = ledger.create_release(self.vault, "Synthetic", "First", "album", "Artist",
                                        publication_date="2026-01-01")["release_id"]
        ledger.assign_track(self.vault, release, bound["import_id"], 1, 1)
        # The fallback belongs to the track, including its other representations.
        alternate = self.vault.import_file(source, track_id=bound["track_id"])
        ledger.assign_track(self.vault, release, alternate["import_id"], 1, 2)
        cover = self.root / "cover.png"
        cover.write_bytes(b"\x89PNG\r\n\x1a\n")
        ledger.attach(self.vault, "release", release, "artwork", cover, sensitive=False)
        dest = self.root / "package"
        with patch.object(foundry, "validate_local", wraps=validate_local) as validated:
            foundry.export_package(self.vault, release, dest, mode="distributor", approved=True)
            validated.assert_called_once()
        public = (dest / "RELEASE.json").read_text()
        self.assertNotIn(source.stem, public)
        self.assertEqual([t["title"] for t in json.loads(public)["tracks"]], ["Local recording"] * 2)
        self.assertEqual(ledger.release_detail(self.vault, release)["tracks"][0]["title"], source.stem)
        ledger.assertion(self.vault, "track", bound["track_id"], "title", "OWNER_ASSERTED", "Public title")
        preflight = foundry.preflight(self.vault, release, mode="distributor")
        self.assertEqual([t["title"] for t in preflight["tracks"]], ["Public title"] * 2)

    def test_host_receipt_and_secret_exclusion(self):
        base={"source":"mcp_host","host_receipt":{"schema":1,"resource_id":A,"requested_format":"wav",
              "sha256":sha(self.data),"size":len(self.data),"http_status":200},
              "allocation":{"before":12,"after":12,"observed_at_before":None,"observed_at_after":None,
                            "confirmed":False,"attribution":"host_reported"}}
        result=self.apply(declaration=base)["items"][0]["receipt"]
        self.assertEqual(result["provenance"],"HOST_REPORTED")
        self.assertEqual(result["allocation_delta"],0)
        self.assertEqual(result["download_permission"],"unknown")
        self.assertEqual(result["resource_id"],A)
        for field,value in (("sha256","0"*64),("size",1),("url","https://example.invalid/?signature=secret"),
                            ("resource_id","https://example.invalid/s/token"),("http_status",403)):
            bad={**base,"host_receipt":{**base["host_receipt"],field:value}}
            with self.subTest(field=field),self.assertRaises(ValueError): self.apply(declaration=bad)
        self.assertEqual(self.counts(),(1,0,1,1,0))
        self.assertTrue(self.vault.verify()["ok"])

    def test_stale_plan_approval_and_directory(self):
        inbox=self.root/"inbox";inbox.mkdir()
        (inbox/"a.wav").write_bytes(self.data)
        (inbox/"b.wav").write_bytes(self.data)
        (inbox/"unsupported.exe").write_bytes(b"not executable in tests")
        plan=h.plan(self.vault,inbox)
        self.assertEqual(plan["omitted"],["unsupported.exe"])
        self.assertEqual(plan["duplicate_ordinals"],[1])
        with self.assertRaises(ValueError): h.apply(self.vault,inbox,plan["plan_id"],{"source":"authorized_local"})
        (inbox/"a.wav").write_bytes(self.data+b"changed")
        with self.assertRaisesRegex(ValueError,"stale"):
            h.apply(self.vault,inbox,plan["plan_id"],{"source":"authorized_local"},approved=True)
        self.assertEqual(self.counts(),(0,0,0,0,0))
        (inbox/"a.wav").write_bytes(self.data)
        result=self.apply(inbox)
        self.assertEqual(len(result["items"]),2)
        self.assertEqual(self.counts(),(1,0,2,1,0))

    def make_zip(self,name,entries,compression=zipfile.ZIP_STORED):
        path=self.root/name
        with warnings.catch_warnings(),zipfile.ZipFile(path,"w",compression=compression) as archive:
            warnings.simplefilter("ignore",UserWarning)
            for entry,data in entries: archive.writestr(entry,data)
        return path

    def test_zip_exact_members_sidecar_and_backup(self):
        source=self.make_zip("local.zip",[("folder/a.wav",self.data),("folder/a.txt",b"synthetic lyrics")],
                             zipfile.ZIP_DEFLATED)
        original=source.read_bytes()
        plan=h.plan(self.vault,source)
        self.assertEqual([e["kind"] for e in plan["items"]],["zip","audio","evidence"])
        self.assertEqual(plan["items"][0]["sha256"],sha(original))
        result=self.apply(source,{"source":"generic_zip","claims":{"1":{"binding":{"mode":"local","track_id":None}}}})
        entries=result["items"]
        self.assertEqual(entries[1]["receipt"]["entry"]["parent_zip"],sha(original))
        track=entries[1]["binding"]["track_id"]
        h.bind(self.vault,entries[2]["receipt"]["id"],{"mode":"evidence","subject_kind":"track",
               "subject_id":track,"role":"lyrics","sensitive":False},approved=True)
        self.assertEqual(ledger.evidence_path(self.vault,sha(original)).read_bytes(),original)
        self.assertEqual(ledger.evidence_path(self.vault,sha(b"synthetic lyrics")).read_bytes(),b"synthetic lyrics")
        self.assertTrue(self.vault.verify()["ok"])
        backup=self.root/"backup";phoenix.create(self.vault,backup,approved=True)
        source.unlink()
        shutil.rmtree(self.vault.root)
        restored=Vault(self.root/"restored");phoenix.restore(backup,restored.root,approved=True)
        self.assertTrue(restored.verify()["ok"])
        self.assertEqual(h.history(restored,result["run_id"])["items"],h.history(Vault(backup),result["run_id"])["items"])
        self.assertEqual(ledger.evidence_path(restored,sha(original)).read_bytes(),original)
        self.assertEqual(object_path(restored.root,sha(self.data)).read_bytes(),self.data)

    def test_deflated_member_crosses_output_buffer_boundary(self):
        pattern = random.Random(31).randbytes(116)
        payload = (pattern * 566)[:65537]
        source = self.make_zip("boundary.zip", [("lyrics.txt", payload)], zipfile.ZIP_DEFLATED)
        result = self.apply(source, {"source": "generic_zip"})
        receipt = result["items"][1]["receipt"]
        self.assertEqual(receipt["entry"]["sha256"], sha(payload))
        self.assertEqual(ledger.evidence_path(self.vault, sha(payload)).read_bytes(), payload)

    def test_compare_duplicate_handoff_receipts(self):
        source = self.root / "sidecar.txt"
        source.write_text("synthetic sidecar")
        first = self.apply(source)["items"][0]["receipt"]["id"]
        before = self.root / "before"
        phoenix.create(self.vault, before, approved=True)
        second = self.apply(source)["items"][0]["receipt"]["id"]
        after = self.root / "after"
        phoenix.create(self.vault, after, approved=True)
        diff = phoenix.compare(before, after)
        self.assertNotEqual(first, second)
        self.assertEqual(diff["new_acquisition_receipts"], [second])
        self.assertEqual(diff["added_objects"], [])
        self.assertEqual(diff["physical_bytes_delta"], 0)

    def test_zip_path_and_type_rejection(self):
        link=zipfile.ZipInfo("link.wav");link.create_system=3;link.external_attr=(stat.S_IFLNK|0o777)<<16
        cases=[
          [("../evil.wav",self.data)],[("/evil.wav",self.data)],[("C:/evil.wav",self.data)],
          [("a\\evil.wav",self.data)],[("x.zip",b"nested")],[(link,b"target")],
          [("a.wav",self.data),("a.wav",self.data)],
          [("A.wav",self.data),("a.wav",self.data)],
          [("caf\u00e9.wav",self.data),("cafe\u0301.wav",self.data)],
          [("A/x.wav",self.data),("a/y.wav",self.data)],
          [("a.txt",b"file"),("a.txt/x.wav",self.data)],
        ]
        for i,entries in enumerate(cases):
            with self.subTest(case=i):
                path=self.make_zip(f"bad-{i}.zip",entries)
                with self.assertRaises(ValueError): h.plan(self.vault,path)
        self.assertEqual(self.counts(),(0,0,0,0,0))

    def test_zip_limits_and_header_crc_corruption(self):
        source=self.make_zip("limit.zip",[("a.wav",self.data),("b.wav",self.data)])
        for setting in ("MAX_ENTRIES","MAX_CENTRAL","MAX_EXPANDED","MAX_MEMBER","MAX_INPUT"):
            with self.subTest(setting=setting),patch.object(z,setting,1),self.assertRaises(ValueError):
                h.plan(self.vault,source)
        # EOCD forgery is rejected before allocating ZipFile's central directory.
        with patch.object(z,"MAX_CENTRAL",1),patch.object(z.zipfile,"ZipFile",side_effect=AssertionError("too late")):
            with self.assertRaises(ValueError):h.plan(self.vault,source)
        raw=bytearray(source.read_bytes())
        n,x=struct.unpack_from("<HH",raw,26)
        raw[30+n+x]^=1
        broken=self.root/"crc.zip";broken.write_bytes(raw)
        with self.assertRaises(ValueError):h.plan(self.vault,broken)
        raw=bytearray(source.read_bytes());struct.pack_into("<I",raw,22,123)
        mismatch=self.root/"local-header.zip";mismatch.write_bytes(raw)
        with self.assertRaises(ValueError):h.plan(self.vault,mismatch)
        compressed=self.make_zip("ratio.zip",[("a.txt",b"a"*10000)],zipfile.ZIP_DEFLATED)
        with patch.object(z,"MAX_RATIO",2),self.assertRaises(ValueError): h.plan(self.vault,compressed)

    def test_source_symlink_and_ancestor_rejected(self):
        link=self.root/"link.wav";link.symlink_to(self.source)
        with self.assertRaises((ValueError,OSError)):h.plan(self.vault,link)
        inbox=self.root/"inbox";inbox.mkdir();(inbox/"a.wav").write_bytes(self.data)
        alias=self.root/"alias";alias.symlink_to(inbox,target_is_directory=True)
        with self.assertRaises((ValueError,OSError)):h.plan(self.vault,alias/"a.wav")

    def test_existing_object_corruption_no_replacement(self):
        self.apply()
        obj=object_path(self.vault.root,sha(self.data));obj.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):self.apply()
        self.assertEqual(obj.read_bytes(),b"corrupt")
        self.assertFalse(self.vault.verify()["ok"])
        self.assertEqual({r["state"] for r in h.history(self.vault)["runs"]},{"preserved","failed"})

    def test_disk_full_and_interrupted_commit(self):
        with patch("suno_archive.handoff.os.link",side_effect=OSError(errno.ENOSPC,"synthetic disk full")):
            with self.assertRaises(OSError):self.apply()
        self.assertEqual(self.counts(),(0,0,0,1,0))
        self.assertEqual(h.history(self.vault)["runs"][0]["state"],"failed")
        self.assertTrue(self.vault.verify()["ok"])
        with patch("suno_archive.handoff.bind_conn",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.apply(declaration={"source":"authorized_local","claims":{"0":{"binding":{"mode":"local","track_id":None}}}})
        self.assertEqual(self.counts(),(0,0,0,2,0))
        self.assertIn("in_flight",{r["state"] for r in h.history(self.vault)["runs"]})
        self.assertIn("orphan",[e["kind"] for e in self.vault.verify()["errors"]])

    def test_concurrent_publication(self):
        plan=h.plan(self.vault,self.source)
        def run(_):return h.apply(self.vault,self.source,plan["plan_id"],{"source":"authorized_local"},approved=True)
        with patch("suno_archive.handoff.validate_local",side_effect=metadata),ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(run,range(2)))
        self.assertNotEqual(results[0]["run_id"],results[1]["run_id"])
        self.assertEqual(self.counts(),(1,0,2,2,0))
        self.assertTrue(self.vault.verify()["ok"])

    def test_receipt_tamper_and_migration(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; PRAGMA user_version=7;")
        backup=self.root/"v7-backup";phoenix.create(self.vault,backup,approved=True)
        restored=Vault(self.root/"v7-restored");phoenix.restore(backup,restored.root,approved=True)
        self.assertEqual(o.migrate(restored)["schema_version"],8)
        self.assertTrue(restored.verify()["ok"])
        self.assertEqual(o.migrate(self.vault)["schema_version"],8)
        receipt = self.apply()["items"][0]["receipt"]
        current = self.root / "v8-backup"
        phoenix.create(self.vault, current, approved=True)
        self.assertEqual(phoenix.compare(backup, current)["new_acquisition_receipts"], [receipt["id"]])
        with closing(self.vault._connect()) as conn: conn.execute("UPDATE handoff_items SET receipt='null'")
        self.assertIn("handoff_ledger_integrity",[e["kind"] for e in self.vault.verify()["errors"]])

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"requires FFmpeg")
class NativeFormatTests(unittest.TestCase):
    def test_actual_four_native_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);vault=Vault(root/"vault");vault.initialize()
            inbox=root/"inbox";inbox.mkdir()
            wav=audio(inbox/"recording.wav")
            def encode(args,target):
                try:
                    subprocess.run(["ffmpeg","-nostdin","-v","error","-threads","1",*args,str(target)],
                                   check=True,timeout=60,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                except subprocess.CalledProcessError as exc:
                    self.fail("synthetic fixture encoder failed: "+exc.stderr.decode("utf-8",errors="replace"))
            # Explicit MP4 muxer: FFmpeg otherwise selects ipod for .m4a and rejects Opus.
            encode(["-i",str(wav),"-c:a","libmp3lame"],inbox/"recording.mp3")
            encode(["-i",str(wav),"-ar","48000","-c:a","libopus","-strict","-2","-f","mp4"],inbox/"recording.m4a")
            encode(["-f","lavfi","-i","color=c=black:s=64x64:r=10:d=0.3","-i",str(wav),
                    "-c:v","mpeg4","-c:a","aac","-shortest"],inbox/"recording.mp4")
            plan=h.plan(vault,inbox)
            result=h.apply(vault,inbox,plan["plan_id"],{"source":"official_browser",
                    "claims":{str(e["ordinal"]):{"binding":{"mode":"local","track_id":None}} for e in plan["items"]}},
                    approved=True)
            expected={"mp3":"mp3","wav":"pcm_s16le","m4a":"opus","mp4":"aac"}
            for entry in result["items"]:
                r=entry["receipt"];e=r["entry"];fmt=e["format"]
                self.assertEqual(r["observed"]["streams"][0]["codec_name"],expected[fmt])
                self.assertEqual(hash_file(object_path(vault.root,e["sha256"])),(e["sha256"],e["size"]))
                self.assertEqual((inbox/e["name"]).read_bytes(),object_path(vault.root,e["sha256"]).read_bytes())
            self.assertTrue(vault.verify()["ok"])
            # Full decode fails for a truncated ISO box and ID3-only bytes.
            bad=root/"truncated.mp4";bad.write_bytes((inbox/"recording.mp4").read_bytes()[:-1])
            with self.assertRaises(ValueError):validate_local(bad,"mp4",bad.stat().st_size)
            bad=root/"bad.mp3";bad.write_bytes(b"ID3")
            with self.assertRaises(ValueError):validate_local(bad,"mp3",3)
