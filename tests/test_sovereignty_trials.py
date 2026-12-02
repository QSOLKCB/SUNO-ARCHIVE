from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import sovereignty_trials as trials


class TrialReceiptTests(unittest.TestCase):
    def test_failed_import_retains_receipt_metrics_and_vault(self):
        with tempfile.TemporaryDirectory() as parent:
            stdout = io.StringIO()
            # This regression tests failure accounting, not media decoding. Keep
            # real fixture publication/SQLite operations but stub the decoder.
            metadata = {"format": {"format_name": "wav"}, "streams": [{
                "codec_type": "audio", "codec_name": "pcm_s16le",
                "sample_rate": 8000, "channels": 1}]}
            with (
                patch.object(tempfile, "tempdir", parent),
                patch("sys.argv", ["sovereignty_trials.py"]),
                patch.object(trials, "scale_trial") as scale,
                patch.object(trials.shutil, "which", return_value=None),
                patch.object(trials.preservation, "validate_media", return_value=metadata) as validate,

                patch.object(trials.Vault, "import_file", side_effect=RuntimeError("synthetic import failure")) as imported,
                redirect_stdout(stdout),
                self.assertRaisesRegex(RuntimeError, "synthetic import failure"),
            ):
                scale.side_effect = lambda root, count, seed, result: result.update(recordings=count)
                trials.main()

            self.assertEqual(validate.call_count, 2)
            imported.assert_called_once()

            receipt_line, = (line for line in stdout.getvalue().splitlines()
                             if line.startswith("SOVEREIGNTY_TRIALS "))
            receipt = json.loads(receipt_line.removeprefix("SOVEREIGNTY_TRIALS "))
            evidence = Path(receipt["evidence_dir"])
            self.assertEqual(evidence.parent, Path(parent))
            self.assertEqual(json.loads((evidence / "receipt.json").read_text()), receipt)
            self.assertIn("RuntimeError: synthetic import failure", (evidence / "traceback.txt").read_text())
            self.assertTrue((evidence / "mixed/vault").is_dir())
            self.assertEqual(receipt["head"], trials.version_command(["git", "rev-parse", "HEAD"]))
            self.assertEqual(receipt["tree"], trials.version_command(["git", "rev-parse", "HEAD^{tree}"]))
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["failure"]["stage"], "mixed")
            self.assertEqual([r["recordings"] for r in receipt["scale"]], [100, 1000, 10000])
            mixed = receipt["mixed"]
            self.assertEqual(mixed["attempted"], 1)
            self.assertEqual(mixed["completed"], 0)
            self.assertEqual(mixed["expected_failures"], 0)
            self.assertEqual(mixed["unexpected_failures"], 1)
            self.assertEqual(mixed["operations"], {"import": 1})
            self.assertIn("import", mixed["seconds_by_operation"])
            self.assertNotIn("final_integrity", mixed)
