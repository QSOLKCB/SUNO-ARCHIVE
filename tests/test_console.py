import http.client
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest

from urllib.parse import urlencode

from test_ledger import album
from suno_archive.console import Console
from suno_archive import ledger
from suno_archive.vault import Vault

class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.vault=Vault(self.root/"vault"); self.vault.initialize()
        self.rid,self.tracks=album(self.root,self.vault)
        self.server=None
        self.addCleanup(self.stop)

    def start(self,enabled=False):
        export=self.root/"exports"
        if enabled: export.mkdir()
        self.server=Console(self.vault,0,export_root=export if enabled else None)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=5); self.server=None

    def request(self,path,method="GET",headers=None,body=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=10)
        try:
            conn.request(method,path,body=body,headers={"Host":self.server.host,**(headers or {})})
            r=conn.getresponse(); return r.status,dict(r.getheaders()),r.read()
        finally: conn.close()

    def test_offline_startup_and_headers(self):
        self.start()
        self.assertEqual(self.server.server_address[0],"127.0.0.1")
        for path in ("/","/app.js","/style.css","/api/dashboard","/api/catalogue","/api/releases"):
            status,h,b=self.request(path)
            self.assertEqual(status,200,path); self.assertIn("Content-Security-Policy",h)
            self.assertNotIn("Access-Control-Allow-Origin",h)
        self.assertTrue(json.loads(self.request("/api/session")[2])["read_only"])

    def test_host_origin_and_traversal(self):
        self.start()
        self.assertEqual(self.request("/api/dashboard",headers={"Host":"evil.test"})[0],403)
        self.assertEqual(self.request("/api/dashboard",headers={"Origin":"https://evil.test"})[0],403)
        for path in ("/../catalogue.sqlite3","/%2e%2e/catalogue.sqlite3","/media/bad","/artwork/bad"):
            self.assertEqual(self.request(path)[0],400)
        self.assertEqual(self.request("/catalogue.sqlite3")[0],404)

    def test_search_hostile_metadata_and_sql(self):
        title="<script>alert(1)</script>"
        from test_vault import audio
        from unittest.mock import patch
        with patch("suno_archive.vault.inspect_media",return_value={"format":{"format_name":"wav"},"streams":[]}):
            self.vault.import_file(audio(self.root/"hostile.wav",55),title=title)
        self.start()
        result=json.loads(self.request("/api/catalogue?"+urlencode({"search":title}))[2])
        self.assertEqual(result["tracks"][0]["title"],title)
        result=json.loads(self.request("/api/catalogue?"+urlencode({"search":"' OR 1=1 --"}))[2])
        self.assertEqual(result["tracks"],[])
        self.assertIn(b"textContent",self.request("/app.js")[2])
        self.assertNotIn(b"innerHTML",self.request("/app.js")[2])

    def test_corrected_metadata_in_listings_and_filters(self):
        tid = self.tracks[1]["track_id"]
        first = ledger.assertion(self.vault, "track", tid, "title", "OWNER_ASSERTED", "Temporary")
        ledger.assertion(self.vault, "track", tid, "title", "OWNER_ASSERTED", "A recording",
                         supersedes=first["id"])
        ledger.create_release(self.vault, "Middle", "First", "album", "Other")
        for field, value in (("title", "A release"), ("artist", "Amended"), ("release_version", "Second")):
            ledger.assertion(self.vault, "release", self.rid, field, "OWNER_ASSERTED", value)
        self.start()

        def listing(**query):
            return json.loads(self.request("/api/catalogue?" + urlencode(query))[2])["tracks"]

        self.assertEqual(listing()[0]["id"], tid)
        tracks = listing(search="RECORDING", artist="amended", album="a release")
        self.assertEqual([(t["id"], t["title"]) for t in tracks], [(tid, "A recording")])
        for query in ({"search": "Temporary"}, {"search": "track2"}, {"album": "Synthetic Album"},
                      {"artist": "Synthetic Artist"}):
            self.assertEqual(listing(**query), [])
        release = json.loads(self.request("/api/releases")[2])["releases"][0]
        self.assertEqual((release["id"], release["title"], release["artist"], release["edition"]),
                         (self.rid, "A release", "Amended", "Second"))

        ledger.assertion(self.vault, "track", tid, "title", "DISPUTED", "Another title")
        self.assertEqual(listing(search="track2")[0]["id"], tid)
        self.assertEqual(listing(search="A recording"), [])

    def test_ranges_and_missing_media(self):
        self.start(); path="/media/"+self.tracks[0]["sha256"]
        status,h,data=self.request(path,headers={"Range":"bytes=0-9"})
        self.assertEqual((status,len(data)),(206,10))
        self.assertTrue(h["Content-Range"].startswith("bytes 0-9/"))
        for value in ("bytes=0-99999999","bytes=-100","bytes=0-1,3-4","bytes=10-0"):
            self.assertEqual(self.request(path,headers={"Range":value})[0],416)
        from suno_archive.integrity import object_path
        object_path(self.vault.root,self.tracks[0]["sha256"]).unlink()
        self.assertEqual(self.request(path)[0],404)
        rows=json.loads(self.request("/api/catalogue?missing=1")[2])["tracks"]
        self.assertEqual(len(rows),1)

    def test_read_only_and_csrf(self):
        self.start(); body=json.dumps({"release":self.rid,"mode":"private","approved":True})
        headers={"Origin":self.server.origin,"X-CSRF-Token":self.server.csrf,"Content-Type":"application/json"}
        self.assertEqual(self.request("/api/export","POST",headers,body)[0],403)
        self.stop(); self.start(True)
        headers={"Origin":self.server.origin,"Content-Type":"application/json"}
        self.assertEqual(self.request("/api/export","POST",headers,body)[0],403)
        headers["X-CSRF-Token"]=self.server.csrf; headers["Origin"]="https://evil.test"
        self.assertEqual(self.request("/api/export","POST",headers,body)[0],403)
        self.assertFalse(list((self.root/"exports").iterdir()))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"requires FFmpeg")
    def test_release_preflight_and_confirmed_export(self):
        self.start(True)
        d=json.loads(self.request("/api/release?id="+self.rid)[2]); self.assertEqual(len(d["tracks"]),2)
        e=next(x for x in d["dossier"]["evidence"] if x["role"]=="artwork")
        self.assertEqual(self.request("/artwork/"+e["id"])[0],200)
        r=json.loads(self.request("/api/preflight?id="+self.rid)[2])
        self.assertIn("RELEASE_PACKAGE_COMPLETE",r["status"])
        headers={"Origin":self.server.origin,"X-CSRF-Token":self.server.csrf,"Content-Type":"application/json"}
        body=json.dumps({"release":self.rid,"mode":"private","approved":True})
        status,h,data=self.request("/api/export","POST",headers,body)
        self.assertEqual(status,201,data)
        from suno_archive.foundry import verify_package
        self.assertTrue(verify_package(json.loads(data)["package"])["ok"])
        self.assertTrue(self.vault.verify()["ok"])
