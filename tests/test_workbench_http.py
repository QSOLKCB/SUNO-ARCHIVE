import json
from pathlib import Path
import tempfile
import threading
import unittest
import http.client

from test_ledger import album
from test_vault import audio
from suno_archive.console import Console, MAX_BATCH_BODY
from suno_archive.vault import Vault

class WorkbenchHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.vault=Vault(self.root/"vault");self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)
        self.inbox=self.root/"inbox";self.inbox.mkdir();audio(self.inbox/"synthetic.wav",22)
        self.backups=self.root/"backups";self.backups.mkdir()
        self.server=Console(self.vault,0,enable_edits=True,import_root=self.inbox,backup_root=self.backups)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.stop)
    def stop(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=5)
    def request(self,path,value=None,csrf=True):
        conn=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=20)
        try:
            headers={"Host":self.server.host}
            if value is not None:
                headers.update({"Origin":self.server.origin,"Content-Type":"application/json"})
                if csrf: headers["X-CSRF-Token"]=self.server.csrf
            conn.request("GET" if value is None else "POST",path,None if value is None else json.dumps(value),headers)
            response=conn.getresponse();return response.status,json.loads(response.read())
        finally: conn.close()
    def test_edit_csrf_replay_and_export_boundary(self):
        payload={"approved":True,"request_id":"1"*32,"operation":"assert","args":{"kind":"track",
            "identity":self.tracks[0]["track_id"],"field":"owner_notes","classification":"OWNER_ASSERTED",
            "value":"<script>text</script>","supersedes":None,"evidence_id":None,"expected_current":[]}}
        self.assertEqual(self.request("/api/edit",payload,csrf=False)[0],403)
        self.assertEqual(self.request("/api/edit",payload)[0],201)
        self.assertEqual(self.request("/api/edit",payload)[0],400)
        self.assertEqual(self.request("/api/export",{"approved":True,"release":self.rid,"mode":"private"})[0],403)
    def test_backup_create_verify_and_path_boundary(self):
        self.assertEqual(self.request("/api/backup-create",{"approved":True,"request_id":"2"*32})[0],201)
        rows=self.request("/api/backups")[1]["backups"]
        self.assertEqual(len(rows),1)
        self.assertTrue(self.request("/api/backup-verify?name="+rows[0]["name"])[1]["ok"])
        self.assertEqual(self.request("/api/backup-verify?name=..%2Fvault")[0],400)
        self.assertEqual(self.request("/api/restore",{"approved":True,"request_id":"3"*32})[0],404)
    def test_dry_run_and_release_construction(self):
        status,plan=self.request("/api/batch-plan")
        self.assertEqual(status,200)
        self.assertEqual(plan["items"][0]["kind"],"audio")
        payload={"approved":True,"request_id":"4"*32,"operation":"release-create",
                 "args":{"title":"New","edition":"First","kind":"single","artist":"Synthetic",
                         "label":None,"publication_date":"2026-01-01","parent_id":None}}
        status,new=self.request("/api/edit",payload);self.assertEqual(status,201)
        with self.vault._connect() as conn:
            imp=conn.execute("SELECT id FROM imports ORDER BY id LIMIT 1").fetchone()[0]
        payload={"approved":True,"request_id":"5"*32,"operation":"release-track",
                 "args":{"release":new["release_id"],"import_id":imp,"disc":1,"position":1}}
        self.assertEqual(self.request("/api/edit",payload)[0],201)

    def test_large_selected_batch(self):
        decisions = {}
        for i in range(150):
            name = f"lyrics-{i}.txt"
            (self.inbox / name).write_text("Synthetic lyrics")
            decisions[name] = {"subject_kind": "track", "subject_id": self.tracks[0]["track_id"],
                               "role": "lyrics", "sensitive": True}
        status, plan = self.request("/api/batch-plan")
        self.assertEqual(status, 200)
        payload = {"approved": True, "request_id": "6"*32, "plan_id": plan["plan_id"],
                   "decisions": decisions}
        self.assertGreater(len(json.dumps(payload, separators=(",", ":"))), 16384)
        status, result = self.request("/api/batch-apply", payload)
        self.assertEqual(status, 201, result)
        self.assertEqual({item["name"]: item["state"] for item in result["items"]},
                         dict.fromkeys(decisions, "completed"))

    def test_route_specific_request_limits(self):
        payload = {"approved": True, "request_id": "7"*32, "operation": "assert", "args": {
            "kind": "track", "identity": self.tracks[0]["track_id"], "field": "owner_notes",
            "classification": "OWNER_ASSERTED", "value": "x"*16384, "supersedes": None,
            "evidence_id": None, "expected_current": []}}
        self.assertEqual(self.request("/api/edit", payload)[0], 400)

        # An oversized declared length must be rejected before waiting for any bytes.
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/batch-apply", headers={
            "Origin": self.server.origin, "Content-Type": "application/json",
            "X-CSRF-Token": self.server.csrf, "Content-Length": str(MAX_BATCH_BODY + 1)})
        self.assertEqual(conn.getresponse().status, 400)

    def test_handoff_routes_and_explicit_reconciliation(self):
        from unittest.mock import patch
        status,plan=self.request("/api/handoff-plan?name=synthetic.wav")
        self.assertEqual(status,200)
        self.assertEqual(self.request("/api/handoff-plan?name=..%2Fvault")[0],400)
        payload={"approved":True,"request_id":"8"*32,"name":"synthetic.wav",
                 "plan_id":plan["plan_id"],"declaration":{"source":"official_browser"}}
        self.assertEqual(self.request("/api/handoff-apply",payload,csrf=False)[0],403)
        with patch("suno_archive.handoff.validate_local",return_value={"format":{"format_name":"wav"},
                "streams":[{"codec_type":"audio","codec_name":"pcm_s16le"}]}):
            status,result=self.request("/api/handoff-apply",payload)
        self.assertEqual(status,201,result)
        self.assertEqual(self.request("/api/handoff-apply",payload)[0],400)
        item=result["items"][0]["receipt"]["id"]
        self.assertEqual(self.request("/api/handoff-history")[1]["unresolved_audio"],1)
        self.assertEqual(self.request("/api/handoff-bind",{"approved":True,"request_id":"9"*32,"item":item,
                         "binding":{"mode":"local","track_id":None}})[0],201)
        self.assertEqual(self.request("/api/handoff-history")[1]["unresolved_audio"],0)
        self.assertTrue(self.vault.verify()["ok"])
