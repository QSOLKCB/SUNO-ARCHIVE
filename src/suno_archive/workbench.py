"""Bounded local batch plans and durable per-item outcome journal."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from . import ledger, phoenix
from .integrity import regular, directory, hash_file, DIGEST, open_regular
from .observatory import canonical_id, load_inventory
from .vault import canonical_json, now

MAX_ITEMS=500
MAX_AUDIO=512*1024*1024
MAX_BATCH_BYTES=2*1024*1024*1024
AUDIO={".wav",".mp3",".flac",".ogg",".opus",".m4a",".mp4",".aiff",".aac",".webm"}
ART={".png",".jpg",".jpeg"}
DOC={".pdf",".json",".md",".csv"}
def name_ok(name):
    if (not isinstance(name,str) or not 1<=len(name)<=255 or name in (".","..")
            or "/" in name or "\\" in name or any(ord(c)<32 or 0xD800<=ord(c)<=0xDFFF for c in name)):
        raise ValueError("invalid local filename")
    return name

def root_for(vault,root):
    path=phoenix.root_path(root)
    if path.is_relative_to(vault.root) or vault.root.is_relative_to(path):
        raise ValueError("import root must be separate from vault")
    if any((p/".git").exists() or (p/".git").is_symlink() for p in (path,*path.parents)):
        raise ValueError("import root must be outside Git")
    return path

def classify(path):
    ext=path.suffix.lower()
    if ext in AUDIO: return "audio"
    if ext in ART: return "artwork"
    if ext==".txt": return "lyrics"
    if ext in DOC: return "historical_document"
    return "unsupported"

def digest(value):
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()

def require(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0]<6:
        raise ValueError("run migrate before using workbench")

def bounded_hash(path,size):
    h=hashlib.sha256()
    total=0
    with open_regular(path) as stream:
        while total<size:
            chunk=stream.read(min(1024*1024,size-total))
            if not chunk:
                raise ValueError("source shortened during planning")
            total+=len(chunk)
            h.update(chunk)
        if stream.read(1):
            raise ValueError("source grew during planning")
    return h.hexdigest(),total

def plan_conn(conn,vault,root):
    require(conn)
    root=root_for(vault,root)
    entries=[]
    total_bytes=0
    for path in root.iterdir():
        if len(entries)>=MAX_ITEMS:
            raise ValueError("import directory entry limit")
        name=name_ok(path.name)
        if path.is_symlink():
            raise ValueError("symlink in import root")
        if directory(path):
            entries.append({"name":name,"kind":"directory_skipped"})
            continue
        if not regular(path):
            raise ValueError("unsafe import entry")
        kind=classify(path)
        if kind=="unsupported":
            entries.append({"name":name,"kind":kind}); continue
        size=path.stat().st_size
        if not 0<size<=(MAX_AUDIO if kind=="audio" else ledger.MAX_EVIDENCE):
            entries.append({"name":name,"kind":"size_rejected"}); continue
        total_bytes+=size
        if total_bytes>MAX_BATCH_BYTES:
            raise ValueError("batch byte limit exceeded; split the directory")
        sha,length=bounded_hash(path,size)
        if length!=size:
            raise ValueError("source changed during planning")
        table="objects" if kind=="audio" else "evidence_objects"
        duplicate=conn.execute("SELECT 1 FROM "+table+" WHERE digest=?",(sha,)).fetchone() is not None
        prior=[r[0] for r in conn.execute("SELECT DISTINCT track_id FROM imports WHERE source_path=? AND digest=? ORDER BY track_id",
                                         (str(path),sha))] if kind=="audio" else []
        entries.append({"name":name,"kind":kind,"sha256":sha,"size":length,
                        "duplicate_bytes":duplicate,"prior_local_tracks":prior})
    entries.sort(key=lambda e:e["name"])
    audio=[e for e in entries if e["kind"]=="audio"]
    seen=set()
    for e in entries:
        if "sha256" not in e: continue
        key=(e["kind"]=="audio",e["sha256"])
        e["duplicate_in_batch"]=key in seen; seen.add(key)
        if e["kind"]!="audio":
            e["suggested_audio_names"]=[x["name"] for x in audio
                if Path(x["name"]).stem.casefold()==Path(e["name"]).stem.casefold()]
    value={"schema":1,"root":str(root),"items":entries}
    return {**value,"plan_id":digest(value)}

def plan(vault,root):
    with ledger.transaction(vault,write=False) as conn:
        return plan_conn(conn,vault,root)

def validate_decisions(conn,plan,decisions):
    if not isinstance(decisions,dict) or not decisions or len(decisions)>MAX_ITEMS:
        raise ValueError("explicit item decisions required")
    entries={e["name"]:e for e in plan["items"]}
    for name,choice in decisions.items():
        name_ok(name)
        item=entries.get(name)
        if not item or "sha256" not in item or not isinstance(choice,dict):
            raise ValueError("invalid selected item")
        if item["kind"]=="audio":
            if set(choice)!={"track_id"}:
                raise ValueError("audio requires explicit new/existing track choice")
            if choice["track_id"] is not None:
                ledger.subject(conn,"track",canonical_id(choice["track_id"]))
            elif len(item["prior_local_tracks"])>1:
                raise ValueError("ambiguous prior import")
        else:
            if set(choice)!={"subject_kind","subject_id","role","sensitive"}:
                raise ValueError("evidence requires explicit subject, role and sensitivity")
            if type(choice["sensitive"]) is not bool or choice["role"] not in ledger.ROLES:
                raise ValueError("invalid evidence decision")
            ledger.subject(conn,choice["subject_kind"],canonical_id(choice["subject_id"]))
    return entries

def result_state(vault,batch,name,previous,state,result=None):
    with ledger.transaction(vault) as conn:
        row=conn.execute("UPDATE batch_items SET state=?,result=? WHERE batch_id=? AND name=? AND state=?",
                         (state,canonical_json(result) if result is not None else None,batch,name,previous))
        if row.rowcount!=1: raise ValueError("batch item already processed")

def apply(vault,root,plan_id,decisions,*,approved=False):
    if approved is not True:
        raise ValueError("explicit import approval required")
    with ledger.transaction(vault) as conn:
        fresh=plan_conn(conn,vault,root)
        if fresh["plan_id"]!=plan_id:
            raise ValueError("stale batch plan")
        entries=validate_decisions(conn,fresh,decisions)
        # Claim once before any publication; interrupted attempts remain inspectable.
        conn.execute("INSERT INTO batch_runs VALUES (?,?,?,?,?)",
                     (plan_id,canonical_json(fresh),canonical_json(decisions),digest(decisions),now()))
        conn.executemany("INSERT INTO batch_items VALUES (?,?,'pending',NULL)",
                         ((plan_id,name) for name in sorted(decisions)))
    for name,choice in sorted(decisions.items()):
        result_state(vault,plan_id,name,"pending","in_flight")
        item=entries[name]
        try:
            root=root_for(vault,root)
            source=root/name_ok(name)
            if not regular(source):
                raise ValueError("source missing or unsafe")
            if item["kind"]=="audio":
                result=vault.import_file(source,track_id=choice["track_id"],
                    expected_digest=item["sha256"],expected_size=item["size"])
            else:
                result=ledger.attach(vault,choice["subject_kind"],choice["subject_id"],choice["role"],
                    source,sensitive=choice["sensitive"],expected_digest=item["sha256"],
                    expected_size=item["size"],idempotent=True)
        except (OSError,ValueError,sqlite3.Error,TypeError):
            result_state(vault,plan_id,name,"in_flight","failed",{"error":"local import failed"})
        else:
            result_state(vault,plan_id,name,"in_flight","completed",result)
    return history(vault,plan_id)

def history(vault,batch=None):
    with ledger.transaction(vault,write=False) as conn:
        require(conn)
        if batch is None:
            return {"batches":[dict(r) for r in conn.execute(
                "SELECT id,created_at FROM batch_runs ORDER BY created_at DESC,id LIMIT 100")]}
        row=conn.execute("SELECT * FROM batch_runs WHERE id=?",(batch,)).fetchone()
        if not row: raise ValueError("unknown batch")
        items=[]
        for r in conn.execute("SELECT * FROM batch_items WHERE batch_id=? ORDER BY name",(batch,)):
            item=dict(r)
            item["result"]=json.loads(item["result"]) if item["result"] is not None else None
            items.append(item)
        return {"batch_id":batch,"items":items}

def verify_batches(conn):
    errors=[]
    for row in conn.execute("SELECT * FROM batch_runs ORDER BY id"):
        try:
            plan=json.loads(row["plan"])
            decisions=json.loads(row["decisions"])
            pid=plan.pop("plan_id") if isinstance(plan,dict) else None
            if (pid!=row["id"] or digest(plan)!=pid or not isinstance(decisions,dict)
                    or digest(decisions)!=row["decision_sha256"]):
                raise ValueError("batch hashes")
            items={r["name"]:r for r in conn.execute("SELECT * FROM batch_items WHERE batch_id=?",(row["id"],))}
            if set(items)!=set(decisions): raise ValueError("batch projection")
            planned={e["name"]:e for e in plan["items"]}
            for name,item in items.items():
                if name not in planned: raise ValueError("missing planned item")
                if item["state"] in ("pending","in_flight"):
                    if item["result"] is not None: raise ValueError("unexpected result")
                    continue
                result=json.loads(item["result"])
                if not isinstance(result,dict): raise ValueError("invalid item result")
                if item["state"]=="completed":
                    if result.get("sha256")!=planned[name]["sha256"]:
                        raise ValueError("result digest mismatch")
                    if planned[name]["kind"]=="audio":
                        ref=conn.execute("SELECT digest FROM imports WHERE id=?",(result.get("import_id"),)).fetchone()
                    else:
                        ref=conn.execute("SELECT digest FROM evidence_links WHERE id=?",(result.get("evidence_id"),)).fetchone()
                    if not ref or ref[0]!=result["sha256"]: raise ValueError("missing result reference")
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            errors.append({"kind":"batch_ledger_integrity","batch_id":row["id"]})
    return errors

def edit(vault,value):
    """Explicit operation allowlist; same ledger service as CLI, no arbitrary dispatch."""
    if not isinstance(value,dict) or not isinstance(value.get("args"),dict):
        raise ValueError("invalid edit request")
    args=value["args"]; op=value.get("operation")
    if op=="assert":
        allowed={"kind","identity","field","classification","value","supersedes","evidence_id","expected_current"}
        if set(args)!=allowed or not isinstance(args["expected_current"],list):
            raise ValueError("invalid assertion request")
        return ledger.assertion(vault,args["kind"],canonical_id(args["identity"]),args["field"],
            args["classification"],args["value"],supersedes=args["supersedes"],evidence_id=args["evidence_id"],
            expected_current=args["expected_current"])
    if op=="release-create" and set(args)=={"title","edition","kind","artist","label","publication_date","parent_id"}:
        return ledger.create_release(vault,**args)
    if op=="release-track" and set(args)=={"release","import_id","disc","position"}:
        return ledger.assign_track(vault,canonical_id(args["release"]),canonical_id(args["import_id"]),args["disc"],args["position"])
    if op=="identifier" and set(args)=={"kind","identity","scheme","value"}:
        return ledger.identifier(vault,args["kind"],canonical_id(args["identity"]),args["scheme"],args["value"])
    if op=="distribution" and set(args)=={"release","event","distributor","occurred_at","details"}:
        return ledger.distribution(vault,canonical_id(args["release"]),args["event"],args["distributor"],args["occurred_at"],args["details"])
    raise ValueError("unsupported edit operation")

def lyrics(vault,eid):
    canonical_id(eid)
    with ledger.transaction(vault,write=False) as conn:
        e=conn.execute("SELECT e.digest,o.size FROM evidence_links e JOIN evidence_objects o ON o.digest=e.digest "
                       "WHERE e.id=? AND e.role='lyrics'",(eid,)).fetchone()
        if not e or e["size"]>1024*1024 or not ledger.evidence_ok(vault,e["digest"],e["size"]):
            raise ValueError("lyrics unavailable")
        with open_regular(ledger.evidence_path(vault,e["digest"])) as stream:
            raw=stream.read(1024*1024+1)
        if len(raw)!=e["size"] or hashlib.sha256(raw).hexdigest()!=e["digest"]:
            raise ValueError("lyrics changed")
        return {"text":raw.decode("utf-8")}

def backup_path(root,name):
    root=phoenix.root_path(root)
    return phoenix.root_path(root/name_ok(name))

def backups(root):
    root=phoenix.root_path(root)
    result=[]
    for n,path in enumerate(root.iterdir()):
        if n>=500: raise ValueError("backup root entry limit")
        if directory(path) and regular(path/"BACKUP.json"):
            try: result.append({"name":path.name,"metadata":phoenix.inspect(path),"verified":False})
            except (ValueError,OSError,TypeError): result.append({"name":path.name,"invalid_metadata":True})
    return {"backups":sorted(result,key=lambda x:x["name"])}

COMMANDS={"batch-plan","batch-apply","batch-history"}
def add_commands(commands):
    commands.add_parser("batch-plan").add_argument("directory")
    a=commands.add_parser("batch-apply")
    a.add_argument("directory"); a.add_argument("plan_id"); a.add_argument("decisions_file")
    a.add_argument("--owner-authorized",action="store_true")
    commands.add_parser("batch-history").add_argument("--batch")
def dispatch(vault,args):
    if args.command=="batch-plan": return plan(vault,args.directory)
    if args.command=="batch-history": return history(vault,args.batch)
    return apply(vault,args.directory,args.plan_id,load_inventory(args.decisions_file),approved=args.owner_authorized)
