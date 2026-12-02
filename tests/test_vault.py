import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from suno_archive.vault import Vault
from suno_archive.integrity import object_path

def audio(path, amplitude=123):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(struct.pack("<800h", *([amplitude, -amplitude] * 400)))
    return path

class VaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = Vault(self.root / "vault")
        self.vault.initialize()
        self.source = audio(self.root / "test.wav")

    def test_empty_and_reinit(self):
        self.assertTrue(self.vault.verify()["ok"])
        with self.assertRaises(ValueError):
            self.vault.initialize()

    def test_git_boundary(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        with self.assertRaises(ValueError):
            Vault(repo / "private")

    def test_missing_vault_never_created(self):
        absent = self.root / "absent"
        with self.assertRaises(ValueError):
            Vault(absent).verify()
        self.assertFalse(absent.exists())

    def test_missing_probe_fails_closed(self):
        with patch("suno_archive.importers.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "ffprobe"):
                self.vault.import_file(self.source)
        self.assertEqual(self.vault.verify()["objects"], 0)

    @unittest.skipUnless(shutil.which("ffprobe"), "requires FFmpeg")
    def test_import_dedup_and_explicit_association(self):
        original = self.source.read_bytes()
        first = self.vault.import_file(self.source)
        self.assertEqual(first["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(object_path(self.vault.root, first["sha256"]).read_bytes(), original)
        repeat = self.vault.import_file(self.source)
        self.assertEqual(first["import_id"], repeat["import_id"])
        self.assertTrue(repeat["already_imported"])
        copy = self.root / "copy.wav"
        copy.write_bytes(original)
        other = self.vault.import_file(copy)
        self.assertTrue(other["object_reused"])
        self.assertNotEqual(first["track_id"], other["track_id"])
        variant = audio(self.root / "variant.wav", 321)
        attached = self.vault.import_file(variant, track_id=first["track_id"])
        self.assertEqual(attached["track_id"], first["track_id"])
        report = self.vault.verify()
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["tracks"], report["objects"], report["imports"]), (2, 2, 3))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(len(self.vault.catalogue()), 3)

    @unittest.skipUnless(shutil.which("ffprobe"), "requires FFmpeg")
    def test_corrupt_and_missing_fail_closed(self):
        result = self.vault.import_file(self.source)
        dest = object_path(self.vault.root, result["sha256"])
        dest.write_bytes(b"bad")
        self.assertFalse(self.vault.verify()["ok"])
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.vault.import_file(self.source)
        self.assertEqual(dest.read_bytes(), b"bad")
        dest.unlink()
        self.assertFalse(self.vault.verify()["ok"])
        with self.assertRaisesRegex(ValueError, "missing"):
            self.vault.import_file(self.source)

    @unittest.skipUnless(shutil.which("ffprobe"), "requires FFmpeg")
    def test_orphan_adoption_and_staging_residue(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        dest = object_path(self.vault.root, digest)
        dest.parent.mkdir()
        dest.write_bytes(self.source.read_bytes())
        self.assertEqual(self.vault.verify()["errors"][0]["kind"], "orphan")
        self.vault.import_file(self.source)
        self.assertTrue(self.vault.verify()["ok"])
        (self.vault.staging / "abandoned").write_bytes(b"x")
        self.assertFalse(self.vault.verify()["ok"])

    @unittest.skipUnless(shutil.which("ffprobe"), "requires FFmpeg")
    def test_invalid_audio_rejected(self):
        bad = self.root / "fake.mp3"
        bad.write_bytes(b"ID3")
        with self.assertRaises(ValueError):
            self.vault.import_file(bad)
        self.assertTrue(self.vault.verify()["ok"])
        self.assertEqual(self.vault.verify()["objects"], 0)

    def test_symlink_and_fifo_sources_rejected(self):
        link = self.root / "link.wav"
        link.symlink_to(self.source)
        with self.assertRaises(OSError):
            self.vault.import_file(link)
        fifo = self.root / "fifo.wav"
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            self.vault.import_file(fifo)
        self.assertTrue(self.vault.verify()["ok"])

    def test_unsafe_shard(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        shard = object_path(self.vault.root, digest).parent
        shard.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.vault.import_file(self.source)
        self.assertFalse(self.vault.verify()["ok"])

    def test_unknown_track(self):
        with self.assertRaisesRegex(ValueError, "unknown track"):
            self.vault.import_file(self.source, track_id="not-a-track")
        self.assertTrue(self.vault.verify()["ok"])

    def test_schema_version_rejected(self):
        with sqlite3.connect(self.vault.db) as conn:
            conn.execute("PRAGMA user_version=99")
        with self.assertRaisesRegex(ValueError, "schema"):
            self.vault.verify()

    def test_cli_nonzero_on_orphan(self):
        (self.vault.staging / "abandoned").write_bytes(b"x")
        proc = subprocess.run([sys.executable, str(ROOT / "archive.py"), "--vault",
                               str(self.vault.root), "verify"], capture_output=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(b"staging_residue", proc.stdout)

if __name__ == "__main__":
    unittest.main()
