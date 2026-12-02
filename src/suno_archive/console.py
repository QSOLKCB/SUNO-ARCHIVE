"""Loopback-only creator console. No generic filesystem or provider endpoints."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit, parse_qs

from . import ledger, foundry, preservation, observatory, phoenix, workbench, handoff
from .integrity import DIGEST, directory, regular, open_regular, object_path, hash_file
from .vault import canonical_json

PAGE=50
MAX_BODY=16384
# A decision can include a 255-character filename (up to 12 JSON escape bytes per character).
MAX_BATCH_BODY = 1024 + workbench.MAX_ITEMS * 4096
MAX_RANGE=8*1024*1024
WEB=Path(__file__).resolve().parents[2]/"web"
STATIC={"/":("index.html","text/html; charset=utf-8"),
        "/app.js":("app.js","text/javascript; charset=utf-8"),
        "/style.css":("style.css","text/css; charset=utf-8")}
FORMATS={"mp3":"audio/mpeg","wav":"audio/wav","flac":"audio/flac","ogg":"audio/ogg",
         "mov,mp4,m4a,3gp,3g2,mj2":"audio/mp4","aac":"audio/aac","m4a":"audio/mp4","mp4":"video/mp4"}

def bounded_int(value,minimum,maximum):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,9}",value):
        raise ValueError("invalid integer")
    n=int(value)
    if not minimum<=n<=maximum:
        raise ValueError("integer outside bounds")
    return n

def params(query):
    result=parse_qs(query,keep_blank_values=True,max_num_fields=12)
    if any(len(v)!=1 or len(v[0])>256 for v in result.values()):
        raise ValueError("invalid query")
    return {k:v[0] for k,v in result.items()}

def identity(value):
    return observatory.canonical_id(value)

def read_range(value,size):
    if value is None:
        return 0,size-1,False
    match=re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})",value)
    if not match:
        raise ValueError("unsupported range")
    start=int(match[1]); end=int(match[2]) if match[2] else min(size-1,start+MAX_RANGE-1)
    if not 0<=start<=end<size or end-start+1>MAX_RANGE:
        raise ValueError("range outside bounds")
    return start,end,True

def present(vault,digest,size):
    try:
        p=object_path(vault.root,digest)
        return int(directory(p.parent) and regular(p) and p.stat().st_size==size)
    except (OSError,ValueError):
        return 0

def dashboard(vault):
    with ledger.transaction(vault,write=False) as conn:
        result={name:conn.execute(sql).fetchone()[0] for name,sql in {
            "recordings":"SELECT count(*) FROM tracks",
            "audio_objects":"SELECT count(*) FROM objects",
            "evidence_objects":"SELECT count(*) FROM evidence_objects",
            "physical_bytes":"SELECT coalesce((SELECT sum(size) FROM objects),0)+coalesce((SELECT sum(size) FROM evidence_objects),0)",
            "releases":"SELECT count(*) FROM releases",
            "distribution_events":"SELECT count(*) FROM distribution_events",
            "known_provider_songs":"SELECT count(DISTINCT song_id) FROM inventory_items",
            "rights_assertions_unknown_or_disputed":"SELECT count(*) FROM assertions WHERE field='rights' AND classification IN ('UNKNOWN','DISPUTED')",
            "tracks_without_imports":"SELECT count(*) FROM tracks t WHERE NOT EXISTS(SELECT 1 FROM imports i WHERE i.track_id=t.id)"
        }.items()}
        result["formats"]=[dict(r) for r in conn.execute(
            "SELECT json_extract(metadata,'$.format.format_name') AS format,count(*) AS count "
            "FROM objects GROUP BY format ORDER BY format")]
        result["acquisition_states"]=[dict(r) for r in conn.execute(
            "SELECT state,count(*) AS count FROM acquisition_attempts GROUP BY state ORDER BY state")]
        result["snapshots"]=[dict(r) for r in conn.execute(
            "SELECT id,scope,observed_at,item_count FROM inventory_snapshots ORDER BY observed_at DESC,id LIMIT 20")]
        result["release_with_tracklist"]=conn.execute(
            "SELECT count(DISTINCT release_id) FROM release_tracks").fetchone()[0]
        result["integrity_status"]="NOT_CHECKED_IN_THIS_VIEW"
        result["coverage_status"]="SELECT_SNAPSHOT_FOR_VERIFIED_RECONCILIATION"
        result["live_acquisition"]="LIVE_ACQUISITION_UNQUALIFIED"
        return result

# Resolve each field before searching, sorting or paginating. A competing assertion
# still counts even when its classification or value cannot supply display text.
LISTING_METADATA = """
WITH corrections AS (
    SELECT track_id, release_id, field, assertion_text(classification, value) AS text_value
    FROM assertions
    WHERE field IN ('title', 'artist', 'release_version')
      AND id NOT IN (SELECT supersedes FROM assertions WHERE supersedes IS NOT NULL)
    GROUP BY track_id, release_id, field
    HAVING count(*) = 1
), listed_tracks AS (
    SELECT t.id, coalesce(c.text_value, t.title) AS title, t.created_at
    FROM tracks t LEFT JOIN corrections c ON c.track_id = t.id AND c.field = 'title'
), listed_releases AS (
    SELECT r.id, coalesce(t.text_value, r.title) AS title, coalesce(a.text_value, r.artist) AS artist,
           coalesce(e.text_value, r.edition) AS edition, r.kind, r.parent_id
    FROM releases r
    LEFT JOIN corrections t ON t.release_id = r.id AND t.field = 'title'
    LEFT JOIN corrections a ON a.release_id = r.id AND a.field = 'artist'
    LEFT JOIN corrections e ON e.release_id = r.id AND e.field = 'release_version'
)
"""

def listing_rows(conn, sql, args):
    conn.create_function("assertion_text", 2,
                         lambda classification, value: ledger.assertion_text(classification, json.loads(value)))
    return [dict(row) for row in conn.execute(LISTING_METADATA + sql, args)]

def catalogue(vault,q):
    page=bounded_int(q.get("page","1"),1,100000)
    clauses=[]; args=[]
    if q.get("search"):
        clauses.append("instr(lower(t.title),lower(?))>0"); args.append(q["search"])
    if q.get("artist"):
        clauses.append("EXISTS(SELECT 1 FROM imports i JOIN release_tracks rt ON rt.import_id=i.id "
                       "JOIN listed_releases r ON r.id=rt.release_id WHERE i.track_id=t.id AND instr(lower(r.artist),lower(?))>0)")
        args.append(q["artist"])
    if q.get("album"):
        clauses.append("EXISTS(SELECT 1 FROM imports i JOIN release_tracks rt ON rt.import_id=i.id "
                       "JOIN listed_releases r ON r.id=rt.release_id WHERE i.track_id=t.id AND instr(lower(r.title),lower(?))>0)")
        args.append(q["album"])
    if q.get("format"):
        clauses.append("EXISTS(SELECT 1 FROM imports i JOIN objects o ON o.digest=i.digest "
                       "WHERE i.track_id=t.id AND json_extract(o.metadata,'$.format.format_name')=?)")
        args.append(q["format"])
    if q.get("rights"):
        if q["rights"] not in ("unknown","disputed","asserted"):
            raise ValueError("invalid rights filter")
        if q["rights"]=="unknown":
            clauses.append("(NOT EXISTS(SELECT 1 FROM assertions a WHERE a.track_id=t.id AND a.field='rights') "
                           "OR EXISTS(SELECT 1 FROM assertions a WHERE a.track_id=t.id AND a.field='rights' AND a.classification='UNKNOWN'))")
        else:
            clauses.append("EXISTS(SELECT 1 FROM assertions a WHERE a.track_id=t.id AND a.field='rights' "
                           "AND a.classification "+("='DISPUTED'" if q["rights"]=="disputed" else "NOT IN ('UNKNOWN','DISPUTED')")+")")
    if q.get("missing")=="1":
        clauses.append("(NOT EXISTS(SELECT 1 FROM imports i WHERE i.track_id=t.id) OR EXISTS("
                       "SELECT 1 FROM imports i JOIN objects o ON o.digest=i.digest WHERE i.track_id=t.id "
                       "AND local_present(o.digest,o.size)=0))")
    sql="SELECT t.id,t.title,t.created_at FROM listed_tracks t"
    if clauses: sql+=" WHERE "+" AND ".join(clauses)
    with ledger.transaction(vault,write=False) as conn:
        conn.create_function("local_present",2,lambda digest,size:present(vault,digest,size))
        rows=listing_rows(conn, sql+" ORDER BY t.title COLLATE NOCASE,t.id LIMIT ? OFFSET ?",
                          (*args,PAGE+1,(page-1)*PAGE))
        return {"page":page,"more":len(rows)>PAGE,"tracks":rows[:PAGE]}

def track(vault,tid):
    identity(tid)
    with ledger.transaction(vault,write=False) as conn:
        ledger.subject(conn,"track",tid)
        row=dict(conn.execute("SELECT * FROM tracks WHERE id=?",(tid,)).fetchone())
        media=[dict(r) for r in conn.execute(
            "SELECT DISTINCT o.digest,o.size,json_extract(o.metadata,'$.format.format_name') AS format,json_extract(o.metadata,'$.streams[0].codec_name') AS codec,json_extract(o.metadata,'$.format.duration') AS duration "
            "FROM imports i JOIN objects o ON o.digest=i.digest WHERE i.track_id=? ORDER BY o.digest LIMIT 101",(tid,))]
        for m in media[:100]:
            m["status"]="present_length_matches" if present(vault,m["digest"],m["size"]) else "missing_or_unsafe"
        history=[dict(r) for r in conn.execute(
            "SELECT id,field,classification,value,supersedes,recorded_at FROM assertions WHERE track_id=? "
            "ORDER BY seq DESC LIMIT 101",(tid,))]
        for a in history[:100]: a["value"]=json.loads(a["value"])
        evidence=[dict(r) for r in conn.execute(
            "SELECT id,role,digest,sensitive FROM evidence_links WHERE track_id=? ORDER BY id LIMIT 101",(tid,))]
        titles=[dict(r) for r in conn.execute(
            "SELECT a.id,a.field,a.classification,a.value,a.supersedes FROM assertions a "
            "WHERE a.track_id=? AND a.field='title' AND NOT EXISTS("
            "SELECT 1 FROM assertions b WHERE b.supersedes=a.id) ORDER BY a.id LIMIT 2",(tid,))]
        for a in titles: a["value"]=json.loads(a["value"])
        row["title"]=ledger.effective_text({"assertions":titles},"title",row["title"])
        imports=[dict(r) for r in conn.execute("SELECT id,digest FROM imports WHERE track_id=? ORDER BY id LIMIT 100",(tid,))]
        return {"track":row,"media":media[:100],"imports":imports,"assertions":history[:100],"evidence":evidence[:100],
                "truncated":any(len(x)>100 for x in (media,history,evidence)),
                "integrity_basis":"presence_and_length_only; run verify for hashes"}

def releases(vault,q):
    page=bounded_int(q.get("page","1"),1,100000)
    with ledger.transaction(vault,write=False) as conn:
        rows=listing_rows(conn, "SELECT id,title,edition,artist,kind,parent_id FROM listed_releases "
                          "ORDER BY title COLLATE NOCASE,id LIMIT ? OFFSET ?", (PAGE+1,(page-1)*PAGE))
        return {"page":page,"more":len(rows)>PAGE,"releases":rows[:PAGE]}

class Console(HTTPServer):
    def __init__(self,vault,port=8765,*,export_root=None,enable_edits=False,import_root=None,backup_root=None):
        if type(port) is not int or not 0<=port<=65535:
            raise ValueError("invalid port")
        self.vault=vault
        self.export_root=None
        if export_root is not None:
            root=Path(export_root).expanduser().absolute()
            if not directory(root) or any(p.is_symlink() for p in (root,*root.parents)):
                raise ValueError("unsafe export root")
            # Validate the configured root using the same publication boundary.
            foundry.safe_destination(vault,root/("probe-"+secrets.token_hex(16)))
            self.export_root=root.resolve()
        self.enable_edits=enable_edits is True
        self.import_root=workbench.root_for(vault,import_root) if import_root is not None else None
        self.backup_root=None
        if backup_root is not None:
            self.backup_root=phoenix.root_path(backup_root)
            foundry.safe_destination(vault,self.backup_root/("probe-"+secrets.token_hex(16)))
        self.mutations=any((self.export_root,self.enable_edits,self.import_root,self.backup_root))
        self.requests=set()
        self.csrf=secrets.token_urlsafe(32)
        with ledger.transaction(vault,write=False):
            pass
        super().__init__(("127.0.0.1",port),Handler)
        self.host="127.0.0.1:"+str(self.server_port)
        self.origin="http://"+self.host

class Handler(BaseHTTPRequestHandler):
    server_version="SUNO-ARCHIVE"
    sys_version=""
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def log_message(self,*args):
        pass
    def headers_for(self,status,ctype,length,extra=()):
        self.send_response(status)
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(length))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; media-src 'self'; connect-src 'self'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'")
        for key,val in extra: self.send_header(key,val)
        self.end_headers()
    def reply(self,status,value):
        data=canonical_json(value).encode("ascii")
        self.headers_for(status,"application/json; charset=utf-8",len(data))
        self.wfile.write(data)
    def allowed(self,mutation=False):
        if self.headers.get_all("Host")!=[self.server.host]:
            self.reply(403,{"error":"invalid host"}); return False
        origins=self.headers.get_all("Origin")
        if (origins is not None and origins!=[self.server.origin]) or (
                mutation and origins!=[self.server.origin]):
            self.reply(403,{"error":"invalid origin"}); return False
        if self.headers.get("Sec-Fetch-Site") in ("cross-site","same-site"):
            self.reply(403,{"error":"cross-origin request"}); return False
        if mutation and (not self.server.mutations or
                         self.headers.get_all("X-CSRF-Token")!=[self.server.csrf]):
            self.reply(403,{"error":"read-only or invalid CSRF"}); return False
        return True
    def parse_target(self):
        if len(self.path)>2048 or not self.path.startswith("/") or self.path.startswith("//"):
            raise ValueError("invalid target")
        url=urlsplit(self.path)
        if url.scheme or url.netloc or url.fragment or "%" in url.path or ".." in url.path or "\\" in url.path:
            raise ValueError("invalid target")
        return url.path,params(url.query)
    def do_GET(self):
        if not self.allowed(): return
        try:
            self.get()
        except (ValueError,KeyError,TypeError,sqlite3.Error,OSError):
            self.reply(400,{"error":"invalid request or unavailable archive data"})
    def get(self):
        path,q=self.parse_target(); vault=self.server.vault
        if path in STATIC:
            name,mime=STATIC[path]
            data=(WEB/name).read_bytes()
            self.headers_for(200,mime,len(data)); self.wfile.write(data); return
        if path.startswith("/media/"):
            if path.count("/")!=2: raise ValueError("invalid media route")
            self.media(path.split("/")[-1]); return
        if path.startswith("/artwork/"):
            if path.count("/")!=2: raise ValueError("invalid artwork route")
            self.artwork(path.split("/")[-1]); return
        if path=="/api/session":
            result={"read_only":not self.server.mutations,"csrf":self.server.csrf,
                    "can_export":self.server.export_root is not None,"can_edit":self.server.enable_edits,
                    "can_import":self.server.import_root is not None,"can_backup":self.server.backup_root is not None,
                    "live_acquisition":"LIVE_ACQUISITION_UNQUALIFIED"}
        elif path=="/api/dashboard": result=dashboard(vault)
        elif path=="/api/catalogue": result=catalogue(vault,q)
        elif path=="/api/track": result=track(vault,q["id"])
        elif path=="/api/releases": result=releases(vault,q)
        elif path=="/api/release": result=ledger.release_detail(vault,identity(q["id"]))
        elif path=="/api/preflight": result=foundry.preflight(vault,identity(q["id"]),q.get("mode","private"))
        elif path=="/api/verify": result=vault.verify()
        elif path=="/api/reconcile": result=observatory.reconcile(vault,q["snapshot"])
        elif path=="/api/plan": result=preservation.plan(vault,q["snapshot"],q.get("format","wav"))
        elif path=="/api/receipts": result=preservation.receipts(vault)
        elif path=="/api/lyrics": result=workbench.lyrics(vault,q["id"])
        elif path=="/api/batch-plan" and self.server.import_root:
            result=workbench.plan(vault,self.server.import_root)
        elif path=="/api/batch-history": result=workbench.history(vault,q.get("batch"))
        elif path=="/api/handoff-plan" and self.server.import_root:
            result=handoff.plan(vault,handoff.console_source(vault,self.server.import_root,q.get("name","")))
        elif path=="/api/handoff-history":
            result=handoff.history(vault,q.get("run"),bounded_int(q.get("offset","0"),0,10**7))
        elif path=="/api/backups" and self.server.backup_root:
            result=workbench.backups(self.server.backup_root)
        elif path=="/api/backup-verify" and self.server.backup_root:
            result=phoenix.verify_backup(workbench.backup_path(self.server.backup_root,q["name"]))
        elif path=="/api/backup-compare" and self.server.backup_root:
            result=phoenix.compare(workbench.backup_path(self.server.backup_root,q["before"]),
                                   workbench.backup_path(self.server.backup_root,q["after"]))
        elif path=="/api/dossier":
            result=ledger.dossier(vault,q["kind"],identity(q["id"]))
        else: self.reply(404,{"error":"not found"}); return
        self.reply(200,result)
    def media(self,digest):
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        vault=self.server.vault
        with ledger.transaction(vault,write=False) as conn:
            r=conn.execute("SELECT size,json_extract(metadata,'$.format.format_name') AS format FROM objects "
                           "WHERE digest=? AND EXISTS(SELECT 1 FROM imports WHERE imports.digest=objects.digest)",(digest,)).fetchone()
            if not r or r["format"] not in FORMATS or not present(vault,digest,r["size"]):
                self.reply(404,{"error":"media unavailable"}); return
            path=object_path(vault.root,digest)
            with open_regular(path) as stream:
                if os.fstat(stream.fileno()).st_size!=r["size"] or not 0<r["size"]<=512*1024*1024:
                    self.reply(404,{"error":"media unavailable"}); return
                try:
                    values=self.headers.get_all("Range")
                    if values and len(values)!=1: raise ValueError("multiple ranges")
                    start,end,partial=read_range(values[0] if values else None,r["size"])
                except ValueError:
                    self.headers_for(416,"application/octet-stream",0,
                                     [("Content-Range","bytes */"+str(r["size"]))]); return
                extra=[("Accept-Ranges","bytes")]
                if partial: extra.append(("Content-Range",f"bytes {start}-{end}/{r['size']}"))
                self.headers_for(206 if partial else 200,FORMATS[r["format"]],end-start+1,extra)
                stream.seek(start); left=end-start+1
                while left:
                    chunk=stream.read(min(left,65536))
                    if not chunk: break
                    self.wfile.write(chunk); left-=len(chunk)
    def artwork(self,eid):
        identity(eid); vault=self.server.vault
        with ledger.transaction(vault,write=False) as conn:
            r=conn.execute("SELECT e.digest,o.size FROM evidence_links e JOIN evidence_objects o "
                           "ON e.digest=o.digest WHERE e.id=? AND e.role='artwork'",(eid,)).fetchone()
            if not r or r["size"]>8*1024*1024 or not ledger.evidence_ok(vault,r["digest"],r["size"]):
                self.reply(404,{"error":"artwork unavailable"}); return
            path=ledger.evidence_path(vault,r["digest"]); fmt=foundry.artwork_type(path)
            with open_regular(path) as stream: data=stream.read(r["size"]+1)
            import hashlib
            if len(data)!=r["size"] or hashlib.sha256(data).hexdigest()!=r["digest"]:
                raise ValueError("artwork changed")
            self.headers_for(200,"image/png" if fmt=="png" else "image/jpeg",len(data))
            self.wfile.write(data)
    def do_POST(self):
        if not self.allowed(mutation=True): return
        try:
            path,q=self.parse_target()
            enabled={"/api/export":self.server.export_root,"/api/edit":self.server.enable_edits,
                     "/api/batch-apply":self.server.import_root,"/api/backup-create":self.server.backup_root,
                     "/api/handoff-apply":self.server.import_root,"/api/handoff-bind":self.server.enable_edits}
            if path not in enabled or q: self.reply(404,{"error":"not found"}); return
            if not enabled[path]: self.reply(403,{"error":"operation disabled"}); return
            if (self.headers.get_all("Content-Type")!=["application/json"] or
                    self.headers.get_all("Transfer-Encoding") is not None or
                    len(self.headers.get_all("Content-Length") or [])!=1):
                raise ValueError("invalid body framing")
            limit = MAX_BATCH_BODY if path in ("/api/batch-apply","/api/handoff-apply") else MAX_BODY
            length=bounded_int(self.headers["Content-Length"],1,limit)
            raw=self.rfile.read(length)
            if len(raw)!=length: raise ValueError("short body")
            value=json.loads(raw,object_pairs_hook=observatory.unique_keys,parse_constant=observatory.reject_constant)
            if not isinstance(value,dict) or value.get("approved") is not True:
                raise ValueError("explicit owner approval required")
            request_id=value.pop("request_id",None)
            if request_id is None and path=="/api/export":
                # Compatibility with the previous export API; exact replays are blocked.
                request_id=workbench.digest(value)
            elif not isinstance(request_id,str) or not re.fullmatch("[0-9a-f]{32}",request_id):
                raise ValueError("invalid request identity")
            if request_id in self.server.requests or len(self.server.requests)>=2048:
                raise ValueError("duplicate request or session limit; restart console")
            self.server.requests.add(request_id)
            vault=self.server.vault
            if path=="/api/export" and set(value)=={"release","mode","approved"}:
                rid=identity(value["release"])
                dest=self.server.export_root/("release-"+rid+"-"+secrets.token_hex(8))
                result=foundry.export_package(vault,rid,dest,mode=value["mode"],approved=True)
            elif path=="/api/edit" and set(value)=={"operation","args","approved"}:
                result=workbench.edit(vault,value)
            elif path=="/api/batch-apply" and set(value)=={"plan_id","decisions","approved"}:
                result=workbench.apply(vault,self.server.import_root,value["plan_id"],value["decisions"],approved=True)
            elif path=="/api/handoff-apply" and set(value)=={"name","plan_id","declaration","approved"}:
                source=handoff.console_source(vault,self.server.import_root,value["name"])
                result=handoff.apply(vault,source,value["plan_id"],value["declaration"],approved=True)
            elif path=="/api/handoff-bind" and set(value)=={"item","binding","approved"}:
                result=handoff.bind(vault,value["item"],value["binding"],approved=True)
            elif path=="/api/backup-create" and set(value)=={"approved"}:
                dest=self.server.backup_root/("backup-"+secrets.token_hex(16))
                result=phoenix.create(vault,dest,approved=True)
            else:
                raise ValueError("invalid operation payload")
            self.reply(201,result)
        except (ValueError,KeyError,TypeError,OSError,sqlite3.Error,RecursionError):
            self.reply(400,{"error":"export rejected or blocked"})
    def do_OPTIONS(self):
        self.reply(405,{"error":"not supported"})

def serve(vault,port=8765,export_root=None,**options):
    with Console(vault,port,export_root=export_root,**options) as server:
        print("Creator's Console: "+server.origin,flush=True)
        try: server.serve_forever()
        except KeyboardInterrupt: pass
