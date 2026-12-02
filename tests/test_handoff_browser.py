"""Workbench regressions using the real loopback server and an installed Chromium."""
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest

from test_observatory import A, B, inventory
from test_vault import audio
from suno_archive import handoff, observatory
from suno_archive.console import Console
from suno_archive.vault import Vault

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

CHROMIUM = shutil.which("chromium") or shutil.which("google-chrome")


@unittest.skipUnless(sync_playwright and CHROMIUM, "requires installed Playwright and Chromium")
class HandoffBrowserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.vault = Vault(self.root / "vault")
        self.vault.initialize()
        server = Console(self.vault, 0, import_root=self.inbox)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.goto(server.origin)
        self.page.get_by_role("heading", name="Archive overview").wait_for()
        self.button("Workbench").click()

    def button(self, label):
        return self.page.get_by_role("button", name=label, exact=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_json_claim_survives_binding_controls(self):
        audio(self.inbox / "synthetic.wav")
        path = self.root / "inventory.json"
        path.write_text(json.dumps(inventory()))
        snapshot = observatory.import_inventory(self.vault, path)["snapshot_id"]
        self.page.get_by_label("Optional sanitized host receipt, allocation and claims JSON").fill(
            json.dumps({"claims": {"0": {"resource_id": A, "requested_format": "wav"}}}))
        self.button("Inspect files / ZIP and hash bytes").click()
        self.page.get_by_label("Identity binding").select_option("provider")
        self.page.get_by_label("Inventory snapshot SHA-256", exact=True).first.fill(snapshot)
        song = self.page.get_by_label("Canonical song UUID", exact=True).first
        song.fill(B)
        preserve = self.button("Preserve complete planned bundle")
        with self.page.expect_response(lambda r: r.url.endswith("/api/handoff-apply")) as bad:
            preserve.click()
        self.assertEqual(bad.value.status, 400)
        self.assertEqual(handoff.history(self.vault)["runs"], [])
        song.fill(A)
        with self.page.expect_response(lambda r: r.url.endswith("/api/handoff-apply")) as good:
            preserve.click()
        self.assertEqual(good.value.status, 201)
        item = good.value.json()["items"][0]
        self.assertEqual(item["receipt"]["resource_id"], A)
        self.assertEqual(item["receipt"]["requested_format"], "wav")
        self.assertEqual(item["binding"]["song_id"], A)

    def preserve(self, path, plan):
        return handoff.apply(self.vault, path, plan["plan_id"], {"source": "authorized_local"}, approved=True)

    def test_navigation_reaches_last_run(self):
        sidecar = self.inbox / "sidecar.txt"
        sidecar.write_text("synthetic sidecar")
        plan = handoff.plan(self.vault, sidecar)
        oldest = self.preserve(sidecar, plan)
        for _ in range(100):
            self.preserve(sidecar, plan)
        self.button("Inspect acquisition receipts and unresolved counts").click()
        self.button("Next runs").click()
        inspect = self.button("Inspect " + oldest["run_id"])
        inspect.click()
        self.page.get_by_text(oldest["items"][0]["receipt"]["id"], exact=False).wait_for()
        self.assertEqual(self.button("Next runs").count(), 0)
        self.button("Previous runs").click()
        self.button("Next runs").wait_for()
        self.assertEqual(inspect.count(), 0)

    def test_navigation_reaches_last_receipt(self):
        for i in range(101):
            (self.inbox / f"{i:03d}.txt").write_text("synthetic sidecar")
        run = self.preserve(self.inbox, handoff.plan(self.vault, self.inbox))
        last_receipt = run["items"][-1]["receipt"]["id"]
        self.button("Inspect acquisition receipts and unresolved counts").click()
        self.button("Inspect " + run["run_id"]).click()
        self.button("Next receipts").click()
        self.page.get_by_text(last_receipt, exact=False).wait_for()
        self.assertEqual(self.button("Next receipts").count(), 0)
        self.button("Previous receipts").click()
        self.button("Next receipts").wait_for()
        self.assertEqual(self.page.get_by_text(last_receipt, exact=False).count(), 0)
