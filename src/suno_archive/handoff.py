"""Acquisition-independent handoff: one catalogue, exact bytes, explicit bindings.

All inputs are completed local files. No provider request or credential handling.
"""
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import stat
import struct
import tempfile
import uuid
import zipfile
import zlib

from . import __version__, ledger, observatory, zip_intake
from .integrity import CHUNK, DIGEST, hash_file, open_regular
from .local_media import FORMATS, MAX_MEDIA, validate_local
from .vault import canonical_json, now

SOURCES=("authorized_local","official_browser","generic_zip","owner_declared_official_zip","mcp_host")
PERMISSIONS=("allowed","denied","unknown")
SIDE_EXT={".txt",".png",".jpg",".jpeg",".pdf",".json",".md",".csv"}
MAX_DIRECTORY=500
MAX_BATCH=2*1024**3
MAX_DECLARATION=2*1024**2
FREE_RESERVE=16*1024**2
DIR_FLAGS=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW

def require(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0]<8:
        raise ValueError("run migrate before using handoff")

def digest(value):
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()

def hexhash(value):
    if not isinstance(value,str) or not DIGEST.fullmatch(value):
        raise ValueError("invalid SHA-256")
    return value

def timestamp(value):
    if value is None: return None
    if not isinstance(value,str) or len(value)>40 or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",value):
        raise ValueError("expected timezone-aware acquisition timestamp")
    if datetime.fromisoformat(value.replace("Z","+00:00")).utcoffset() is None:
        raise ValueError("expected timezone-aware acquisition timestamp")
    return value

@contextmanager
def dir_fd(path):
    """Walk absolute directory components without following any symlink."""
    path=Path(path).absolute()
    if ".." in path.parts: raise ValueError("unsafe source path")
    fd=os.open("/",DIR_FLAGS)
    try:
        for component in path.parts[1:]:
            nextfd=os.open(component,DIR_FLAGS,dir_fd=fd)
            os.close(fd);fd=nextfd
        yield fd
    finally:
        os.close(fd)

def safe_source(vault,source):
    path=Path(source).expanduser().absolute()
    if ".." in path.parts or path.is_relative_to(vault.root):
        raise ValueError("source must be outside vault")
    if any((p/".git").exists() or (p/".git").is_symlink() for p in (path,*path.parents)):
        raise ValueError("source must be outside Git")
    return path

def check_free(path,size):
    if shutil.disk_usage(path).free<size+FREE_RESERVE:
        raise OSError("insufficient staging space")

def snapshot_file(parent,name,target,limit):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
    with os.fdopen(fd,"rb") as src:
        before=os.fstat(src.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0<before.st_size<=limit:
            raise ValueError("source is not a bounded regular file")
        check_free(target.parent,before.st_size)
        h=hashlib.sha256();total=0
        with target.open("xb") as out:
            while total<before.st_size:
                data=src.read(min(CHUNK,before.st_size-total))
                if not data or out.write(data)!=len(data): raise OSError("incomplete snapshot write")
                h.update(data);total+=len(data)
            after=os.fstat(src.fileno())
            if src.read(1) or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(
                    after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise ValueError("source changed during snapshot")
            out.flush();os.fsync(out.fileno())
        return h.hexdigest(),total

def classification(name):
    ext=Path(name).suffix.lower()
    if ext[1:] in FORMATS: return "audio",ext[1:]
    if ext in SIDE_EXT: return "evidence",None
    return None,None

def item(name,path,sha,size,kind,fmt,crc=None,parent=None):
    zip_intake.safe_name(name)
    return ({"name":name,"sha256":sha,"size":size,"kind":kind,"format":fmt,
             "crc32":crc,"parent_zip":parent},path)

def collect(vault,source,stage):
    """Stable snapshot and complete bounded ZIP expansion; no writes to catalogue."""
    path=safe_source(vault,source)
    entries=[];omitted=[];total=0
    with dir_fd(path.parent) as parent:
        mode=os.stat(path.name,dir_fd=parent,follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            if vault.root.is_relative_to(path): raise ValueError("directory contains vault")
            source_kind="directory"
            with dir_fd(path) as root:
                names=[]
                with os.scandir(root) as iterator:
                    for entry in iterator:
                        if len(names)>=MAX_DIRECTORY: raise ValueError("directory entry limit")
                        names.append(entry.name)
                keys=set()
                for n,name in enumerate(sorted(names)):
                    key=zip_intake.safe_name(name)
                    if key in keys: raise ValueError("normalized directory name collision")
                    keys.add(key)
                    st=os.stat(name,dir_fd=root,follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                        raise ValueError("unsafe directory entry")
                    kind,fmt=classification(name)
                    if not stat.S_ISREG(st.st_mode) or kind is None:
                        omitted.append(name);continue
                    limit=MAX_MEDIA if kind=="audio" else ledger.MAX_EVIDENCE
                    if st.st_size>min(limit,MAX_BATCH-total): raise ValueError("batch byte limit")
                    target=stage/("file-"+str(n))
                    sha,size=snapshot_file(root,name,target,min(limit,MAX_BATCH-total))
                    total+=size
                    entries.append(item(name,target,sha,size,kind,fmt))
        elif stat.S_ISREG(mode):
            name=path.name;zip_intake.safe_name(name)
            target=stage/"source"
            if path.suffix.lower()==".zip":
                source_kind="zip"
                sha,size=snapshot_file(parent,name,target,zip_intake.MAX_INPUT)
                entries.append(item(name,target,sha,size,"zip",None))
                try:
                    expanded=zip_intake.inspect_zip(target,size,stage)
                except (zipfile.BadZipFile,zlib.error,UnicodeError,struct.error):
                    raise ValueError("invalid ZIP structure or compressed data") from None
                for member,member_path,member_sha,length,crc in expanded:
                    kind,fmt=classification(member)
                    # Conservative complete-bundle policy; no nested archives or unknown executable content.
                    if kind is None: raise ValueError("unsupported ZIP member; no partial publication")
                    if kind=="evidence" and length>ledger.MAX_EVIDENCE: raise ValueError("sidecar size limit")
                    entries.append(item(member,member_path,member_sha,length,kind,fmt,crc,sha))
            else:
                source_kind="file"
                kind,fmt=classification(name)
                if kind is None: raise ValueError("unsupported local file")
                sha,size=snapshot_file(parent,name,target,MAX_MEDIA if kind=="audio" else ledger.MAX_EVIDENCE)
                entries.append(item(name,target,sha,size,kind,fmt))
        else: raise ValueError("unsafe source type")
    if not entries or (source_kind=="zip" and len(entries)<2): raise ValueError("no supported items")
    values=[]
    for ordinal,(entry,_) in enumerate(entries):
        entry["ordinal"]=ordinal;values.append(entry)
    plan={"schema":1,"source_kind":source_kind,"items":values,"omitted":omitted}
    return plan,entries

def plan(vault,source):
    with tempfile.TemporaryDirectory(prefix="handoff-plan-") as tmp:
        value,_=collect(vault,source,Path(tmp))
        with ledger.transaction(vault,write=False) as conn:
            require(conn); seen=set(); duplicates=[]
            for e in value["items"]:
                table="objects" if e["kind"]=="audio" else "evidence_objects"
                key=(table,e["sha256"])
                if key in seen or conn.execute("SELECT 1 FROM "+table+" WHERE digest=?",(e["sha256"],)).fetchone():
                    duplicates.append(e["ordinal"])
                seen.add(key)
        return {**value,"plan_id":digest(value),"duplicate_ordinals":duplicates,
                "network_operations":0,"credits_spent":0}

def binding_value(value):
    if not isinstance(value,dict): raise ValueError("invalid binding")
    if value.get("mode")=="local" and set(value)=={"mode","track_id"}:
        if value["track_id"] is not None: observatory.canonical_id(value["track_id"])
    elif value.get("mode")=="provider" and set(value)=={"mode","snapshot_id","song_id"}:
        hexhash(value["snapshot_id"]);observatory.canonical_id(value["song_id"])
    elif value.get("mode")=="evidence" and set(value)=={"mode","subject_kind","subject_id","role","sensitive"}:
        if (value["subject_kind"] not in ("track","release") or value["role"] not in ledger.ROLES
                or type(value["sensitive"]) is not bool):
            raise ValueError("invalid evidence binding")
        observatory.canonical_id(value["subject_id"])
    else: raise ValueError("invalid binding")
    return value

def allocation(value):
    if value is None: return None
    required={"before","after","observed_at_before","observed_at_after","confirmed","attribution"}
    if not isinstance(value,dict) or not required<=set(value) or set(value)-required-{"unit","confounded"}:
        raise ValueError("invalid allocation observation")
    for key in ("before","after"):
        if value[key] is not None and (type(value[key]) is not int or not 0<=value[key]<=10**9):
            raise ValueError("invalid allocation count")
    for key in ("observed_at_before","observed_at_after"): timestamp(value[key])
    if value["confirmed"] is not None and type(value["confirmed"]) is not bool:
        raise ValueError("invalid confirmation observation")
    if value["attribution"] not in ("host_reported","owner_reported","unknown"):
        raise ValueError("invalid allocation attribution")
    unit=value.get("unit","download_credit")
    confounded=value.get("confounded")
    if unit!="download_credit" or (confounded is not None and type(confounded) is not bool):
        raise ValueError("invalid allocation unit or attribution uncertainty")
    return {**value,"unit":unit,"confounded":confounded}

def observed_delta(value):
    if value is None or value["before"] is None or value["after"] is None: return None
    return value["before"]-value["after"]

def declaration(value,plan):
    if not isinstance(value,dict) or set(value)-{"source","acquired_at","download_permission","channel_permission",
                                               "allocation","host_receipt","claims"}:
        raise ValueError("invalid declaration fields")
    source=value.get("source")
    if source not in SOURCES: raise ValueError("invalid acquisition source")
    kind=plan["source_kind"]
    if (kind=="zip")!=(source in ("generic_zip","owner_declared_official_zip")):
        raise ValueError("ZIP source classification mismatch")
    if source=="mcp_host" and (kind!="file" or len(plan["items"])!=1 or plan["items"][0]["kind"]!="audio"):
        raise ValueError("MCP handoff requires one completed audio file")
    perms={k:value.get(k,"unknown") for k in ("download_permission","channel_permission")}
    if any(v not in PERMISSIONS for v in perms.values()): raise ValueError("invalid permission")
    claims=value.get("claims",{})
    if not isinstance(claims,dict): raise ValueError("invalid item claims")
    items={str(e["ordinal"]):e for e in plan["items"] if e["kind"]=="audio"}
    if set(claims)-set(items): raise ValueError("claim refers to non-audio or unknown item")
    normalized={}
    for key,claim in sorted(claims.items()):
        if not isinstance(claim,dict) or set(claim)-{"resource_id","requested_format","binding"}:
            raise ValueError("invalid item claim")
        resource=claim.get("resource_id");requested=claim.get("requested_format")
        if resource is not None: observatory.canonical_id(resource)
        if requested is not None and requested not in FORMATS: raise ValueError("invalid requested format")
        binding=claim.get("binding")
        if binding is not None:
            binding_value(binding)
            if binding["mode"]=="evidence": raise ValueError("audio claim cannot bind as evidence")
            if binding["mode"]=="provider" and resource is not None and binding["song_id"]!=resource:
                raise ValueError("declared resource and binding mismatch")
        normalized[key]={"resource_id":resource,"requested_format":requested,"binding":binding}
    host=value.get("host_receipt")
    if source=="mcp_host":
        if not isinstance(host,dict) or set(host)!={"schema","resource_id","requested_format","sha256","size","http_status"}:
            raise ValueError("invalid sanitized host receipt")
        entry=plan["items"][0]
        if (type(host["schema"]) is not int or host["schema"]!=1 or type(host["http_status"]) is not int
                or host["http_status"]!=200 or type(host["size"]) is not int or host["size"]!=entry["size"]
                or hexhash(host["sha256"])!=entry["sha256"] or host["requested_format"] not in ("mp3","wav")
                or host["requested_format"]!=entry["format"]):
            raise ValueError("host receipt contradicts actual bytes or format")
        observatory.canonical_id(host["resource_id"])
        claim=normalized.get("0",{"resource_id":None,"requested_format":None,"binding":None})
        if claim["resource_id"] not in (None,host["resource_id"]) or claim["requested_format"] not in (None,host["requested_format"]):
            raise ValueError("host receipt identity or request mismatch")
        if claim["binding"] and claim["binding"]["mode"]=="provider" and claim["binding"]["song_id"]!=host["resource_id"]:
            raise ValueError("host receipt binding mismatch")
        claim.update(resource_id=host["resource_id"],requested_format=host["requested_format"])
        normalized["0"]=claim
    elif host is not None: raise ValueError("host receipt only valid for host source")
    return {"source":source,"acquired_at":timestamp(value.get("acquired_at")),**perms,
            "allocation":allocation(value.get("allocation")),"host_receipt":host,"claims":normalized}

def hash_descriptor(fd,expected):
    with os.fdopen(os.dup(fd),"rb") as stream:
        stream.seek(0);h=hashlib.sha256();size=0
        while size<=expected:
            chunk=stream.read(min(CHUNK,expected-size+1))
            if not chunk: break
            h.update(chunk);size+=len(chunk)
        return h.hexdigest(),size

@contextmanager
def child_dir(parent,name,create=False):
    if create:
        try:
            os.mkdir(name,0o700,dir_fd=parent);os.fsync(parent)
        except FileExistsError: pass
    fd=os.open(name,DIR_FLAGS,dir_fd=parent)
    try: yield fd
    finally: os.close(fd)

def verify_at(folder,name,digest_,size):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size!=size or hash_descriptor(fd,size)!=(digest_,size):
            raise ValueError("existing object integrity failure")
        after=os.fstat(fd)
        if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise ValueError("object changed during verification")
        os.fsync(fd)
    finally: os.close(fd)

def publish_object(vault,conn,entry,source,metadata):
    """Use existing object/evidence stores, no-clobber link with held directory descriptors."""
    sha,size=entry["sha256"],entry["size"]
    audio=entry["kind"]=="audio"
    table="objects" if audio else "evidence_objects"
    store="objects" if audio else "evidence"
    prior=conn.execute("SELECT size FROM "+table+" WHERE digest=?",(sha,)).fetchone()
    if prior and prior[0]!=size: raise ValueError("catalogue object size mismatch")
    with dir_fd(vault.root) as root,child_dir(root,"staging") as staging,child_dir(root,store,not audio) as parent:
        with child_dir(parent,"sha256",not audio) as storage,child_dir(storage,sha[:2],True) as shard:
            try:
                verify_at(shard,sha,sha,size)
            except FileNotFoundError:
                if prior: raise ValueError("catalogued object missing; refusing repair") from None
                name="handoff-"+uuid.uuid4().hex
                fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=staging)
                try:
                    h=hashlib.sha256();total=0
                    with os.fdopen(fd,"wb") as out,open_regular(source) as inp:
                        while chunk:=inp.read(CHUNK):
                            total+=len(chunk)
                            if total>size or out.write(chunk)!=len(chunk): raise OSError("staging length or write failure")
                            h.update(chunk)
                        if total!=size or h.hexdigest()!=sha: raise ValueError("staged object changed")
                        out.flush();os.fsync(out.fileno())
                    os.link(name,sha,src_dir_fd=staging,dst_dir_fd=shard,follow_symlinks=False)
                    verify_at(shard,sha,sha,size);os.fsync(shard)
                finally:
                    os.unlink(name,dir_fd=staging);os.fsync(staging)
            else: os.fsync(shard)
    if not prior:
        if audio: conn.execute("INSERT INTO objects VALUES (?,?,?,?)",(sha,size,canonical_json(metadata),now()))
        else: conn.execute("INSERT INTO evidence_objects VALUES (?,?)",(sha,size))
    return bool(prior)

def check_binding(conn,value,claim):
    binding_value(value)
    if value["mode"]=="evidence": raise ValueError("audio binding required")
    if value["mode"]=="provider":
        if claim is not None and value["song_id"]!=claim: raise ValueError("declared resource mismatch")
        _,items=observatory.verify_snapshot(conn,value["snapshot_id"])
        if value["song_id"] not in items: raise ValueError("song not in selected inventory")
    elif value["track_id"] is not None:
        ledger.subject(conn,"track",value["track_id"])
        if conn.execute("SELECT 1 FROM provider_links WHERE track_id=?",(value["track_id"],)).fetchone():
            raise ValueError("use explicit provider binding for a provider-linked track")

def bind_conn(vault,conn,item_id,entry,claim,value):
    check_binding(conn,value,claim)
    if conn.execute("SELECT 1 FROM handoff_bindings WHERE item_id=?",(item_id,)).fetchone():
        raise ValueError("handoff item already bound")
    sha,size=entry["sha256"],entry["size"]
    with dir_fd(vault.root) as root,child_dir(root,"objects") as store,child_dir(store,"sha256") as storage,child_dir(storage,sha[:2]) as shard:
        verify_at(shard,sha,sha,size)
    snapshot=song=None
    if value["mode"]=="provider":
        snapshot,song=value["snapshot_id"],value["song_id"]
        linked=conn.execute("SELECT track_id FROM provider_links WHERE provider='suno' AND song_id=?",(song,)).fetchone()
        track=linked[0] if linked else None
    else: track=value["track_id"]
    if track is None:
        track=str(uuid.uuid4())
        conn.execute("INSERT INTO tracks VALUES (?,?,?)",(track,Path(entry["name"]).stem or "Local recording",now()))
        if song is not None:
            conn.execute("INSERT INTO provider_links VALUES (?,?,?,?,?)",("suno",song,track,snapshot,now()))
    imp=str(uuid.uuid4())
    conn.execute("INSERT INTO imports VALUES (?,?,?,?,?)",(imp,track,sha,"handoff:"+item_id,now()))
    record={"item_id":item_id,"import_id":imp,"track_id":track,"mode":value["mode"],
            "snapshot_id":snapshot,"song_id":song,"identity_evidence":"OWNER_ASSERTED","bound_at":now()}
    conn.execute("INSERT INTO handoff_bindings VALUES (?,?,NULL,?,?)",(item_id,imp,canonical_json(record),digest(record)))
    return record

def bind_evidence_conn(vault,conn,item_id,entry,value):
    binding_value(value)
    if value["mode"]!="evidence" or entry["kind"]!="evidence":
        raise ValueError("only inert sidecars may be attached as evidence")
    track,release=ledger.subject(conn,value["subject_kind"],value["subject_id"])
    if conn.execute("SELECT 1 FROM handoff_bindings WHERE item_id=?",(item_id,)).fetchone():
        raise ValueError("handoff item already bound")
    sha,size=entry["sha256"],entry["size"]
    with dir_fd(vault.root) as root,child_dir(root,"evidence") as store,child_dir(store,"sha256") as storage,child_dir(storage,sha[:2]) as shard:
        verify_at(shard,sha,sha,size)
    eid=str(uuid.uuid4());recorded=now()
    conn.execute("INSERT INTO evidence_links VALUES (?,?,?,?,?,?,?)",
                 (eid,sha,track,release,value["role"],recorded,int(value["sensitive"])))
    record={"item_id":item_id,"evidence_id":eid,"mode":"evidence","track_id":track,
            "release_id":release,"role":value["role"],"sensitive":value["sensitive"],"bound_at":recorded}
    conn.execute("INSERT INTO handoff_bindings VALUES (?,NULL,?,?,?)",(item_id,eid,canonical_json(record),digest(record)))
    return record

def apply(vault,source,plan_id,declared,*,approved=False):
    if approved is not True: raise ValueError("explicit owner authorization required")
    hexhash(plan_id)
    with tempfile.TemporaryDirectory(prefix="handoff-input-") as tmp:
        current,entries=collect(vault,source,Path(tmp))
        if digest(current)!=plan_id: raise ValueError("stale handoff plan")
        declared=declaration(declared,current)
        # Validate every audio member before any object publication.
        metadata={}
        for e,path in entries:
            if e["kind"]=="audio": metadata[e["ordinal"]]=validate_local(path,e["format"],e["size"])
        run=str(uuid.uuid4());created=now()
        identity={"id":run,"plan_id":plan_id,"plan":current,"declaration":declared,"created_at":created}
        with ledger.transaction(vault) as conn:
            require(conn)
            for claim in declared["claims"].values():
                if claim["binding"] is not None: check_binding(conn,claim["binding"],claim["resource_id"])
            conn.execute("INSERT INTO handoff_runs VALUES (?,?,?,?,?,'in_flight',?)",
                         (run,plan_id,canonical_json(current),canonical_json(declared),digest(identity),created))
        result=[]
        try:
            with ledger.transaction(vault) as conn:
                require(conn)
                check_free(vault.root,sum(e["size"] for e,_ in entries))
                for e,path in entries:
                    meta=metadata.get(e["ordinal"])
                    reused=publish_object(vault,conn,e,path,meta)
                    item_id=str(uuid.uuid4())
                    claim=declared["claims"].get(str(e["ordinal"]),{})
                    receipt={"schema":1,"id":item_id,"run_id":run,"entry":e,"adapter":declared["source"],
                             "adapter_version":__version__,"acquired_at":declared["acquired_at"],
                             "ingested_at":now(),"owner_authorized":True,"resource_id":claim.get("resource_id"),
                             "requested_format":claim.get("requested_format"),"observed":meta,
                             "provenance":"HOST_REPORTED" if declared["source"]=="mcp_host" else "OWNER_ASSERTED",
                             "download_permission":declared["download_permission"],
                             "channel_permission":declared["channel_permission"],
                             "ownership":"UNKNOWN","rights":"UNKNOWN","allocation":declared["allocation"],
                             "allocation_delta":observed_delta(declared["allocation"]),
                             "byte_integrity":"VERIFIED","object_reused":reused}
                    conn.execute("INSERT INTO handoff_items VALUES (?,?,?,?,?,?,?)",
                                 (item_id,run,e["ordinal"],e["sha256"] if meta else None,
                                  None if meta else e["sha256"],canonical_json(receipt),digest(receipt)))
                    binding=None
                    if claim.get("binding") is not None:
                        binding=bind_conn(vault,conn,item_id,e,claim.get("resource_id"),claim["binding"])
                    result.append({"receipt":receipt,"binding":binding})
                conn.execute("UPDATE handoff_runs SET state='preserved' WHERE id=?",(run,))
        except Exception:
            # A failed catalogue commit can leave orphan bytes; never silently delete them.
            with ledger.transaction(vault) as conn:
                conn.execute("UPDATE handoff_runs SET state='failed' WHERE id=? AND state='in_flight'",(run,))
            raise
        return {"run_id":run,"state":"preserved","items":result,"network_operations":0,"credits_spent":0}

def bind(vault,item_id,value,*,approved=False):
    if approved is not True: raise ValueError("explicit owner authorization required")
    observatory.canonical_id(item_id);binding_value(value)
    with ledger.transaction(vault) as conn:
        require(conn)
        row=conn.execute("SELECT i.*,r.state FROM handoff_items i JOIN handoff_runs r ON r.id=i.run_id WHERE i.id=?",(item_id,)).fetchone()
        if not row or row["state"]!="preserved":
            raise ValueError("unknown handoff item")
        receipt=json.loads(row["receipt"])
        if digest(receipt)!=row["checksum"] or receipt["entry"]["sha256"]!=(row["audio_digest"] or row["evidence_digest"]):
            raise ValueError("invalid handoff receipt")
        if row["audio_digest"]:
            return bind_conn(vault,conn,item_id,receipt["entry"],receipt["resource_id"],value)
        return bind_evidence_conn(vault,conn,item_id,receipt["entry"],value)

def history(vault,run=None,offset=0):
    if type(offset) is not int or not 0<=offset<=10**7: raise ValueError("invalid offset")
    with ledger.transaction(vault,write=False) as conn:
        require(conn)
        if run is None:
            rows=[dict(r) for r in conn.execute("SELECT id,plan_id,state,created_at FROM handoff_runs ORDER BY created_at DESC,id LIMIT 101 OFFSET ?",(offset,))]
            return {"runs":rows[:100],"more":len(rows)>100,
                    "unresolved_audio":conn.execute("SELECT count(*) FROM handoff_items i WHERE i.audio_digest IS NOT NULL AND NOT EXISTS(SELECT 1 FROM handoff_bindings b WHERE b.item_id=i.id)").fetchone()[0],
                    "official_zip":"DOCUMENTED_BUT_NOT_REPRODUCED"}
        observatory.canonical_id(run)
        row=conn.execute("SELECT * FROM handoff_runs WHERE id=?",(run,)).fetchone()
        if not row: raise ValueError("unknown run")
        items=[]
        for r in conn.execute("SELECT i.receipt,b.binding FROM handoff_items i LEFT JOIN handoff_bindings b ON b.item_id=i.id WHERE i.run_id=? ORDER BY i.ordinal LIMIT 101 OFFSET ?",(run,offset)):
            items.append({"receipt":json.loads(r[0]),"binding":json.loads(r[1]) if r[1] else None})
        return {"run_id":run,"state":row["state"],"declaration":json.loads(row["declaration"]),
                "plan":json.loads(row["plan"]),"items":items[:100],"more":len(items)>100}

def verify_receipts(conn):
    errors=[]
    for row in conn.execute("SELECT * FROM handoff_runs ORDER BY id"):
        try:
            plan=json.loads(row["plan"]);decl=json.loads(row["declaration"])
            identity={"id":row["id"],"plan_id":row["plan_id"],"plan":plan,"declaration":decl,"created_at":row["created_at"]}
            if digest(plan)!=row["plan_id"] or digest(identity)!=row["checksum"] or declaration(decl,plan)!=decl:
                raise ValueError("run checksum or declaration")
            items=list(conn.execute("SELECT * FROM handoff_items WHERE run_id=? ORDER BY ordinal",(row["id"],)))
            if row["state"]!="preserved":
                if items: raise ValueError("partial committed bundle")
                continue
            if len(items)!=len(plan["items"]): raise ValueError("bundle cardinality")
            for e,i in zip(plan["items"],items):
                receipt=json.loads(i["receipt"])
                if (digest(receipt)!=i["checksum"] or receipt["id"]!=i["id"] or receipt["run_id"]!=row["id"]
                        or receipt["entry"]!=e or i["ordinal"]!=e["ordinal"] or receipt["owner_authorized"] is not True):
                    raise ValueError("receipt projection")
                audio=e["kind"]=="audio";table="objects" if audio else "evidence_objects"
                if (i["audio_digest"],i["evidence_digest"])!=((e["sha256"],None) if audio else (None,e["sha256"])):
                    raise ValueError("object projection")
                obj=conn.execute("SELECT size FROM "+table+" WHERE digest=?",(e["sha256"],)).fetchone()
                if not obj or obj[0]!=e["size"]: raise ValueError("object size")
                claim=decl["claims"].get(str(e["ordinal"]),{})
                for key,value in (("adapter",decl["source"]),("resource_id",claim.get("resource_id")),
                                  ("requested_format",claim.get("requested_format")),("allocation",decl["allocation"]),
                                  ("allocation_delta",observed_delta(decl["allocation"])),
                                  ("download_permission",decl["download_permission"]),("channel_permission",decl["channel_permission"])):
                    if receipt[key]!=value: raise ValueError("declaration projection")
                b=conn.execute("SELECT * FROM handoff_bindings WHERE item_id=?",(i["id"],)).fetchone()
                if claim.get("binding") is not None and not b: raise ValueError("missing initial binding")
                if b:
                    value=json.loads(b["binding"])
                    if not audio:
                        link=conn.execute("SELECT * FROM evidence_links WHERE id=?",(b["evidence_id"],)).fetchone()
                        if (e["kind"]!="evidence" or digest(value)!=b["checksum"] or value["item_id"]!=i["id"]
                                or value["mode"]!="evidence" or value["evidence_id"]!=b["evidence_id"] or not link
                                or link["digest"]!=e["sha256"] or any(link[k]!=value[k] for k in ("track_id","release_id","role","sensitive"))
                                or link["acquired_at"]!=value["bound_at"]):
                            raise ValueError("evidence binding projection")
                        continue
                    imported=conn.execute("SELECT * FROM imports WHERE id=?",(b["import_id"],)).fetchone()
                    if (not audio or digest(value)!=b["checksum"] or value["item_id"]!=i["id"]
                            or value["import_id"]!=b["import_id"] or not imported
                            or imported["digest"]!=e["sha256"] or imported["track_id"]!=value["track_id"]
                            or imported["source_path"]!="handoff:"+i["id"]):
                        raise ValueError("binding projection")
                    initial=claim.get("binding")
                    if initial and (initial["mode"]!=value["mode"] or
                            (initial["mode"]=="provider" and any(initial[k]!=value[k] for k in ("snapshot_id","song_id"))) or
                            (initial["mode"]=="local" and initial["track_id"] is not None and initial["track_id"]!=value["track_id"])):
                        raise ValueError("initial binding projection")
                    if value["mode"]=="provider":
                        check_binding(conn,{"mode":"provider","snapshot_id":value["snapshot_id"],"song_id":value["song_id"]},receipt["resource_id"])
                        link=conn.execute("SELECT track_id FROM provider_links WHERE provider='suno' AND song_id=?",(value["song_id"],)).fetchone()
                        if not link or link[0]!=value["track_id"]: raise ValueError("provider binding projection")
                    elif value["mode"]!="local" or value["snapshot_id"] is not None or value["song_id"] is not None:
                        raise ValueError("invalid binding mode")
                    elif receipt["resource_id"] is not None and conn.execute(
                            "SELECT 1 FROM provider_links WHERE provider='suno' AND track_id=? AND song_id!=?",
                            (value["track_id"], receipt["resource_id"])).fetchone():
                        raise ValueError("linked song conflicts with declared handoff resource")
        except (ValueError,TypeError,KeyError,AttributeError,IndexError,RecursionError):
            errors.append({"kind":"handoff_ledger_integrity","run_id":row["id"]})
    return errors

def load_json(path):
    with open_regular(Path(path)) as stream: raw=stream.read(MAX_DECLARATION+1)
    if len(raw)>MAX_DECLARATION: raise ValueError("declaration too large")
    return json.loads(raw,object_pairs_hook=observatory.unique_keys,parse_constant=observatory.reject_constant)

def console_source(vault,root,name=""):
    if root is None: raise ValueError("handoff import root not configured")
    if not isinstance(name,str) or (name and (Path(name).name!=name or "/" in name or "\\" in name)):
        raise ValueError("select a direct child of the configured import root")
    if name: zip_intake.safe_name(name)
    return safe_source(vault,Path(root)/name)

COMMANDS={"handoff-plan","handoff-apply","handoff-list","handoff-bind"}
def add_commands(commands):
    commands.add_parser("handoff-plan").add_argument("source")
    a=commands.add_parser("handoff-apply")
    a.add_argument("source");a.add_argument("plan_id");a.add_argument("declaration")
    a.add_argument("--owner-authorized",action="store_true")
    a=commands.add_parser("handoff-list");a.add_argument("--run");a.add_argument("--offset",type=int,default=0)
    a=commands.add_parser("handoff-bind");a.add_argument("item");a.add_argument("binding")
    a.add_argument("--owner-authorized",action="store_true")

def dispatch(vault,args):
    try:
        if args.command=="handoff-plan": return plan(vault,args.source)
        if args.command=="handoff-apply": return apply(vault,args.source,args.plan_id,load_json(args.declaration),approved=args.owner_authorized)
        if args.command=="handoff-bind": return bind(vault,args.item,load_json(args.binding),approved=args.owner_authorized)
        return history(vault,args.run,args.offset)
    except (zipfile.BadZipFile,zlib.error,UnicodeError,TypeError,KeyError,RecursionError):
        raise ValueError("invalid handoff input") from None
