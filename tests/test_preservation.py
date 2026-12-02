from contextlib import closing, contextmanager, redirect_stdout, redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_vault import audio
from test_observatory import A, B, inventory
from suno_archive import delivery as d, observatory as o, preservation as p
from suno_archive.cli import main
from suno_archive.integrity import object_path
from suno_archive.media import validate_media
from suno_archive.vault import Vault

NOW = 1000
SECRET = "synthetic-secret-never-persist"
PUBLIC = "8.8.8.8"

def sha(data):
    return hashlib.sha256(data).hexdigest()

def capability(data, song=A, fmt="wav"):
    return {"status": "ok", "song_id": song, "format": fmt,
            "url": "https://" + d.HOST + "/synthetic?signature=" + SECRET,
            "expires_at": NOW + 100, "size": len(data), "sha256": sha(data)}

class Response(io.BytesIO):
    def __init__(self, data, *, status=200, peer=PUBLIC, tls=d.HOST, headers=None):
        super().__init__(data)
        self.status = status
        self.peer_ip = peer
        self.tls_host = tls
        self.headers = headers if headers is not None else [
            ("Content-Length", str(len(data))), ("Content-Type", "audio/wav")]

def transport_for(data, **kwargs):
    @contextmanager
    def transport(endpoint, headers):
        assert endpoint.host == d.HOST and endpoint.ip == PUBLIC
        assert set(headers) == {"Host", "Accept-Encoding", "Connection"}
        assert SECRET in endpoint.target
        assert SECRET not in repr(endpoint)
        with Response(data, **kwargs) as response:
            yield response
    return transport

class DeliveryTests(unittest.TestCase):
    def test_finite_and_identity(self):
        data = b"abc"
        for expiry in (float("nan"), float("inf"), -float("inf"), NOW, True, None, "1100", 10**100):
            cap = capability(data)
            cap["expires_at"] = expiry
            with self.subTest(expiry=expiry), self.assertRaises(d.PolicyError):
                d.validate_capability(cap, A, "wav", NOW)
        for key, value in (("song_id", B), ("format", "mp3"), ("size", d.MAX_MEDIA+1),
                           ("size", True), ("sha256", "no"), ("extra", SECRET)):
            cap = capability(data)
            cap[key] = value
            with self.subTest(key=key), self.assertRaises(d.PolicyError):
                d.validate_capability(cap, A, "wav", NOW)
        d.validate_capability(capability(data), A, "wav", NOW)

    def test_unsafe_urls(self):
        urls = ["http://" + d.HOST + "/x", "https://evil.test/x",
                "https://" + d.HOST + ".evil.test/x", "https://u@" + d.HOST + "/x",
                "https://" + d.HOST + ":444/x", "https://" + d.HOST + "/x#frag",
                "https://" + d.HOST + "//evil.test/x", "https://" + d.HOST + "/a\\b",
                "https://" + d.HOST + "/x\n", "https://" + d.HOST + "/ x"]
        for url in urls:
            resolver = Mock(return_value=[PUBLIC])
            with self.subTest(url=url), self.assertRaises(d.PolicyError):
                d.pin(url, resolver)
            resolver.assert_not_called()

    def test_all_dns_answers_and_pin(self):
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "224.0.0.1", "ff02::1",
                   "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "100.64.0.1",
                   "0.0.0.0", "192.0.2.1", "2002:7f00:1::", "fe80::1%eth0"):
            with self.subTest(ip=ip), self.assertRaises(d.PolicyError):
                d.pin(capability(b"x")["url"], lambda _: [PUBLIC, ip])
        resolver = Mock(return_value=[PUBLIC, "1.1.1.1"])
        endpoint = d.pin(capability(b"x")["url"], resolver)
        self.assertEqual(endpoint.ip, "1.1.1.1")
        resolver.assert_called_once_with(d.HOST)

    def test_valid_bounded_transfer(self):
        data = b"abc" * 50000
        dest = io.BytesIO()
        resolver = Mock(return_value=[PUBLIC])
        self.assertEqual(d.transfer(capability(data), A, "wav", dest,
                         resolve=resolver, transport=transport_for(data), clock=lambda: NOW),
                         (sha(data), len(data)))
        self.assertEqual(dest.getvalue(), data)
        resolver.assert_called_once_with(d.HOST)

    def test_redirect_peer_and_framing_fail_closed(self):
        data = b"abc"
        variants = [
            {"status": 302}, {"status": 206}, {"peer": "1.1.1.1"}, {"peer": "127.0.0.1"},
            {"tls": "evil.test"}, {"headers": [("Content-Length", "3"), ("Content-Length", "3")]},
            {"headers": [("Content-Length", "3"), ("Content-Type", "text/html")]},
            {"headers": [("Content-Length", "4"), ("Content-Type", "audio/wav")]},
            {"headers": [("Content-Length", "3"), ("Content-Type", "audio/wav"), ("Content-Encoding", "gzip")]},
            {"headers": [("Content-Length", "3"), ("Content-Type", "audio/wav"), ("Transfer-Encoding", "chunked")]},
            {"headers": [("Content-Length", "3"), ("Content-Type", "audio/wav"), ("Content-Range", "bytes 0-2/3")]},
        ]
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(d.PolicyError):
                d.transfer(capability(data), A, "wav", io.BytesIO(), resolve=lambda _: [PUBLIC],
                           transport=transport_for(data, **variant), clock=lambda: NOW)

    def test_short_excess_and_digest(self):
        data = b"abc"
        headers = [("Content-Length", "3"), ("Content-Type", "audio/wav")]
        for body in (b"ab", b"abcd", b"bad"):
            with self.subTest(body=body), self.assertRaises(d.PolicyError):
                d.transfer(capability(data), A, "wav", io.BytesIO(), resolve=lambda _: [PUBLIC],
                           transport=transport_for(body, headers=headers), clock=lambda: NOW)
        class ShortWriter(io.BytesIO):
            def write(self, data):
                return len(data) - 1
        with self.assertRaisesRegex(d.PolicyError, "short"):
            d.transfer(capability(data), A, "wav", ShortWriter(), resolve=lambda _: [PUBLIC],
                       transport=transport_for(data), clock=lambda: NOW)

    def test_expiry_before_transfer(self):
        clock = Mock(side_effect=[NOW, NOW+101])
        transport = Mock()
        with self.assertRaisesRegex(d.PolicyError, "expired"):
            d.transfer(capability(b"abc"), A, "wav", io.BytesIO(),
                       resolve=lambda _: [PUBLIC], transport=transport, clock=clock)
        transport.assert_not_called()

class PreservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = Vault(self.root / "vault")
        self.vault.initialize()
        path = self.root / "inventory.json"
        path.write_text(json.dumps(inventory()))
        self.snapshot = o.import_inventory(self.vault, path)["snapshot_id"]
        self.source = audio(self.root / "local.wav")
        self.data = self.source.read_bytes()

    def plan(self, song=A, mode="owner_handoff", entitlement="unknown", fmt="wav"):
        return next(e for e in p.plan(self.vault, self.snapshot, fmt, mode=mode,
                                     entitlements={song: entitlement})["entries"] if e["song_id"] == song)

    def args(self, **kwargs):
        return {"resolve": lambda _: [PUBLIC], "transport": transport_for(self.data),
                "clock": lambda: NOW, **kwargs}

    def start(self, adapter, **kwargs):
        return p.synthetic_initial(self.vault, self.plan(mode="synthetic"), adapter,
                                   approved=True, **self.args(**kwargs))

    def handoff(self, song=A, **kwargs):
        return p.preserve_file(self.vault, self.plan(song), self.source,
                               sha(self.data), len(self.data), approved=True, **kwargs)

    def test_deterministic_plan_and_explicit_labels(self):
        before = self.vault.db.read_bytes()
        first = p.plan(self.vault, self.snapshot, "wav")
        self.assertEqual(first, p.plan(self.vault, self.snapshot, "wav"))
        self.assertEqual(first["network_operations"], 0)
        self.assertEqual(first["credits_spent"], 0)
        self.assertEqual(self.vault.db.read_bytes(), before)
        for label in p.ENTITLEMENTS:
            self.assertEqual(self.plan(entitlement=label)["entitlement"], label)
        self.assertEqual(self.plan(mode="synthetic", entitlement="permission_denied")["action"],
                         "permission_denied")
        self.assertEqual(p.receipts(self.vault)["attempts"], [])

    def test_migrate_v2_preserves_inventory(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; DROP TABLE vault_identity; DROP TABLE distribution_events; DROP TABLE assertions; DROP TABLE evidence_links; DROP TABLE evidence_objects; DROP TABLE identifiers; DROP TABLE release_tracks; DROP TABLE releases; "
                               "DROP TABLE acquisition_receipts; DROP TABLE acquisition_events; "
                               "DROP TABLE acquisition_attempts; PRAGMA user_version=2;")
        self.assertEqual(o.snapshots(self.vault)[0]["snapshot_id"], self.snapshot)
        with self.assertRaisesRegex(ValueError, "migrate"):
            self.plan()
        self.assertEqual(o.migrate(self.vault), {"schema_version": 8, "migrated": True})
        self.assertEqual(o.migrate(self.vault), {"schema_version": 8, "migrated": False})
        self.assertEqual(o.snapshots(self.vault)[0]["snapshot_id"], self.snapshot)
        self.assertTrue(self.vault.verify()["ok"])

    def test_non_object_plan_json_preserves_full_verify_report(self):
        first = p.claim(self.vault, self.plan(A), "owner_handoff")
        second = p.claim(self.vault, self.plan(B), "owner_handoff")
        (self.vault.staging / "unrelated-residue").write_bytes(b"x")
        for invalid in ("null", "[]", "[1]", "123", "true", '"text"'):
            with closing(self.vault._connect()) as conn:
                conn.execute("UPDATE acquisition_attempts SET plan=? WHERE id=?", (invalid, first))
                conn.execute("UPDATE acquisition_attempts SET plan='{}' WHERE id=?", (second,))
            with self.subTest(invalid=invalid):
                report = self.vault.verify()
                self.assertFalse(report["ok"])
                self.assertEqual({e["attempt_id"] for e in report["errors"]
                                  if e["kind"] == "acquisition_ledger_integrity"}, {first, second})
                self.assertIn("staging_residue", [e["kind"] for e in report["errors"]])

    def assert_event_lookup_indexed(self, conn):
        details = [row[3] for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT state FROM acquisition_events "
            "WHERE attempt_id=? ORDER BY seq", ("example",))]
        self.assertTrue(any("SEARCH" in detail and "acquisition_events_attempt_seq" in detail
                            for detail in details), details)
        self.assertFalse(any("SCAN acquisition_events" in detail or "TEMP B-TREE" in detail
                             for detail in details), details)
        columns = [row[2] for row in conn.execute(
            "PRAGMA index_info(acquisition_events_attempt_seq)")]
        self.assertEqual(columns, ["attempt_id", "seq"])

    def test_event_history_index_and_existing_v3_upgrade(self):
        aid = p.claim(self.vault, self.plan(), "owner_handoff")
        p.transition(self.vault, aid, "local_in_flight", "integrity_failed")
        with closing(self.vault._connect()) as conn:
            self.assert_event_lookup_indexed(conn)
            history = list(conn.execute("SELECT * FROM acquisition_events ORDER BY seq"))
            conn.execute("DROP INDEX acquisition_events_attempt_seq")
        self.assertEqual(o.migrate(self.vault), {"schema_version": 8, "migrated": False})
        self.assertEqual(o.migrate(self.vault), {"schema_version": 8, "migrated": False})
        with closing(self.vault._connect()) as conn:
            self.assert_event_lookup_indexed(conn)
            self.assertEqual(list(conn.execute("SELECT * FROM acquisition_events ORDER BY seq")), history)
        self.assertTrue(self.vault.verify()["ok"])

    def test_event_history_index_after_v2_migration(self):
        with closing(self.vault._connect()) as conn:
            conn.executescript("DROP TABLE handoff_bindings; DROP TABLE handoff_items; DROP TABLE handoff_runs; DROP TABLE recovery_notes; DROP INDEX assertions_supersedes; DROP TABLE batch_items; DROP TABLE batch_runs; DROP TABLE vault_identity; DROP TABLE distribution_events; DROP TABLE assertions; DROP TABLE evidence_links; DROP TABLE evidence_objects; DROP TABLE identifiers; DROP TABLE release_tracks; DROP TABLE releases; "
                               "DROP TABLE acquisition_receipts; DROP TABLE acquisition_events; "
                               "DROP TABLE acquisition_attempts; PRAGMA user_version=2;")
        o.migrate(self.vault)
        with closing(self.vault._connect()) as conn:
            self.assert_event_lookup_indexed(conn)

    def test_selected_plan_matches_full_without_unrelated_media_io(self):
        with patch("suno_archive.vault.inspect_media",
                   return_value={"format": {"format_name": "wav"}, "streams": []}):
            a = self.vault.import_file(self.source)
            b = self.vault.import_file(audio(self.root / "different.wav", 321))
        o.link(self.vault, self.snapshot, A, a["track_id"])
        o.link(self.vault, self.snapshot, B, b["track_id"])
        expected = self.plan(B, entitlement="repeat_eligible", fmt="mp3")
        with patch("suno_archive.preservation.hash_file", wraps=p.hash_file) as hashed:
            actual = p.plan_one(self.vault, self.snapshot, B, "mp3",
                                entitlement="repeat_eligible")
        self.assertEqual(actual, expected)
        hashed.assert_called_once_with(object_path(self.vault.root, b["sha256"]))
        with self.assertRaisesRegex(ValueError, "not in"):
            p.plan_one(self.vault, self.snapshot, "00000000-0000-4000-8000-000000000003", "wav")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_preserve_cli_does_not_plan_or_hash_unrelated_tracks(self):
        unrelated = self.handoff(A)
        source = audio(self.root / "different.wav", 321)
        data = source.read_bytes()
        selected = self.plan(B)
        argv = ["--vault", str(self.vault.root), "preserve-file", self.snapshot, B,
                str(source), "--format", "wav", "--plan-id", selected["plan_id"],
                "--sha256", sha(data), "--size", str(len(data)), "--owner-authorized"]
        with patch("suno_archive.preservation.plan",
                   side_effect=AssertionError("full plan invoked")), \
                patch("suno_archive.preservation.hash_file", wraps=p.hash_file) as hashed, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(argv), 0)
        self.assertEqual(json.loads(output.getvalue())["sha256"], sha(data))
        unrelated_path = object_path(self.vault.root, unrelated["sha256"])
        self.assertNotIn(unrelated_path, [call.args[0] for call in hashed.call_args_list])
        # A formerly valid plan cannot be reused after publication.
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(argv), 1)
        self.assertTrue(self.vault.verify()["ok"])

    def test_initial_approval_and_denial_before_adapter(self):
        adapter = Mock()
        with self.assertRaisesRegex(ValueError, "approval"):
            p.synthetic_initial(self.vault, self.plan(mode="synthetic"), adapter, **self.args())
        with self.assertRaises(ValueError):
            p.synthetic_initial(self.vault, self.plan(mode="synthetic", entitlement="permission_denied"),
                                adapter, approved=True, **self.args())
        adapter.assert_not_called()
        self.assertEqual(p.receipts(self.vault)["attempts"], [])

    def test_credit_quote_explicit_confirmation_and_ambiguous_timeout(self):
        def quote(request):
            self.assertEqual(request, {"id": A, "format": "wav"})
            self.assertEqual(p.receipts(self.vault)["attempts"][0]["state"], "initial_in_flight")
            return {"status": "requires_credit", "song_id": A, "format": "wav", "credits": 2}
        result = self.start(quote)
        aid = result["attempt_id"]
        self.assertEqual(result["state"], "requires_credit")
        adapter = Mock()
        for approved, credits in ((False, 2), (True, 1), (True, True)):
            with self.assertRaises(ValueError):
                p.synthetic_confirm(self.vault, aid, adapter, approved=approved,
                                    credits=credits, **self.args())
        adapter.assert_not_called()
        def timeout(request):
            self.assertEqual(request, {"id": A, "format": "wav", "confirm": True})
            self.assertEqual(p.receipts(self.vault)["attempts"][0]["state"], "confirm_in_flight")
            raise TimeoutError(SECRET)
        result = p.synthetic_confirm(self.vault, aid, timeout, approved=True, credits=2, **self.args())
        self.assertEqual(result["state"], "ambiguous")
        with self.assertRaises(ValueError):
            p.synthetic_confirm(self.vault, aid, adapter, approved=True, credits=2, **self.args())
        adapter.assert_not_called()
        self.assertNotIn(SECRET, self.vault.db.read_bytes().decode("latin1"))
        self.assertTrue(self.vault.verify()["ok"])

    def test_initial_timeout_no_retry(self):
        saved = self.plan(mode="synthetic")
        adapter = Mock(side_effect=TimeoutError(SECRET))
        first = p.synthetic_initial(self.vault, saved, adapter, approved=True, **self.args())
        self.assertEqual(first["state"], "ambiguous")
        for candidate in (saved, self.plan(mode="synthetic")):
            with self.assertRaises(ValueError):
                p.synthetic_initial(self.vault, candidate, adapter, approved=True, **self.args())
        adapter.assert_called_once()
        self.assertTrue(self.vault.verify()["ok"])

    def test_processing_no_poll_and_other_statuses(self):
        for song, status in ((A, "processing"), (B, "unknown_entitlement")):
            adapter = Mock(return_value={"status": status, "song_id": song, "format": "wav"})
            saved = self.plan(song, mode="synthetic")
            result = p.synthetic_initial(self.vault, saved, adapter, approved=True, **self.args())
            self.assertEqual(result["state"], status)
            with self.assertRaises(ValueError):
                p.synthetic_initial(self.vault, saved, adapter, approved=True, **self.args())
            adapter.assert_called_once()
        self.assertTrue(self.vault.verify()["ok"])

    def test_response_identity_and_expiry(self):
        cap = capability(self.data, song=B)
        adapter = Mock(return_value=cap)
        transport = Mock()
        result = self.start(adapter, transport=transport)
        self.assertEqual(result["state"], "invalid_response")
        transport.assert_not_called()
        self.assertTrue(self.vault.verify()["ok"])

    def test_transfer_failure_retains_state(self):
        adapter = Mock(return_value=capability(self.data))
        result = self.start(adapter, transport=transport_for(self.data, status=302))
        self.assertEqual(result["state"], "transfer_failed")
        self.assertEqual(self.vault.verify()["objects"], 0)
        self.assertTrue(self.vault.verify()["ok"])

    def test_wrong_hash_and_no_approval(self):
        selected = self.plan()
        with self.assertRaisesRegex(ValueError, "attestation"):
            p.preserve_file(self.vault, selected, self.source, sha(self.data), len(self.data))
        self.assertEqual(p.receipts(self.vault)["attempts"], [])
        with self.assertRaisesRegex(ValueError, "preservation failed"):
            p.preserve_file(self.vault, selected, self.source, "0"*64, len(self.data), approved=True)
        self.assertEqual(p.receipts(self.vault)["attempts"][0]["state"], "integrity_failed")
        self.assertTrue(self.vault.verify()["ok"])
        self.assertEqual(self.vault.verify()["tracks"], 0)

    def test_truncated_media_rejected(self):
        for name, data, fmt in (("bad.wav", self.data[:-1], "wav"),
                                ("bad.mp3", b"ID3", "mp3")):
            path = self.root / name
            path.write_bytes(data)
            with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                validate_media(path, fmt, len(data))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_owner_handoff_dedup_and_receipts(self):
        first = self.handoff()
        second = self.handoff(B)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["track_id"], second["track_id"])
        self.assertNotEqual(first["attempt_id"], second["attempt_id"])
        self.assertEqual(first["mode"], "owner_handoff")
        self.assertEqual(first["container"], "wav")
        self.assertEqual(first["codec"], "pcm_s16le")
        self.assertIsNone(first["observed_credit_delta"])
        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertEqual(object_path(self.vault.root, first["sha256"]).read_bytes(), self.data)
        self.assertEqual(self.plan()["action"], "already_archived")
        self.assertEqual(self.plan(fmt="mp3")["action"], "owner_handoff")
        report = self.vault.verify()
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["objects"], report["tracks"], report["imports"]), (1, 2, 2))
        self.assertEqual(o.reconcile(self.vault, self.snapshot)["verified_coverage_percent"], 100)
        self.assertEqual(len(p.receipts(self.vault)["receipts"]), 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_confirmed_synthetic_success_and_secret_exclusion(self):
        adapter = Mock(side_effect=[
            {"status": "requires_credit", "song_id": A, "format": "wav", "credits": 1},
            capability(self.data)])
        result = self.start(adapter)
        done = p.synthetic_confirm(self.vault, result["attempt_id"], adapter, approved=True,
                                   credits=1, **self.args())
        self.assertEqual(done["state"], "preserved")
        self.assertEqual(done["receipt"]["mode"], "synthetic")
        self.assertTrue(done["receipt"]["confirmation_sent"])
        self.assertIsNone(done["receipt"]["observed_credit_delta"])
        self.assertEqual(adapter.call_count, 2)
        self.assertNotIn(SECRET, self.vault.db.read_bytes().decode("latin1"))
        self.assertTrue(self.vault.verify()["ok"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_mp3_native_and_truncated_frame(self):
        path = self.root / "encoded.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.source),
                        "-codec:a", "libmp3lame", str(path)], check=True, timeout=30)
        data = path.read_bytes()
        receipt = p.preserve_file(self.vault, self.plan(fmt="mp3"), path, sha(data), len(data),
                                  approved=True)
        self.assertEqual((receipt["container"], receipt["codec"]), ("mp3", "mp3"))
        self.assertEqual(object_path(self.vault.root, receipt["sha256"]).read_bytes(), data)
        bad = self.root / "truncated.mp3"
        bad.write_bytes(data[:-1])
        with self.assertRaises(ValueError):
            validate_media(bad, "mp3", len(data)-1)
        self.assertTrue(self.vault.verify()["ok"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_atomic_publication_rollback_and_orphan(self):
        original_event = p.event
        def fault(conn, aid, state):
            if state == "preserved":
                raise RuntimeError("injected transaction failure")
            return original_event(conn, aid, state)
        with patch("suno_archive.preservation.event", side_effect=fault):
            with self.assertRaises(ValueError):
                self.handoff()
        report = self.vault.verify()
        self.assertEqual((report["tracks"], report["objects"], report["imports"]), (0,0,0))
        self.assertEqual(p.receipts(self.vault)["receipts"], [])
        self.assertEqual(p.receipts(self.vault)["attempts"][0]["state"], "integrity_failed")
        self.assertIn("orphan", [e["kind"] for e in report["errors"]])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_tampered_receipt_and_corrupt_object(self):
        receipt = self.handoff()
        path = object_path(self.vault.root, receipt["sha256"])
        path.write_bytes(b"bad")
        self.assertEqual(self.plan()["action"], "integrity_failed")
        with closing(self.vault._connect()) as conn:
            conn.execute("UPDATE acquisition_receipts SET receipt='{}'")
        self.assertIn("acquisition_ledger_integrity", [e["kind"] for e in self.vault.verify()["errors"]])

if __name__ == "__main__":
    unittest.main()
