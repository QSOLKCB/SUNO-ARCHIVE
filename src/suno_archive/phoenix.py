"""Portable snapshot directories; independent verification and no-clobber restore."""
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from . import __version__, ledger, foundry
from .database import SCHEMA_VERSION, SCHEMA, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7
from .integrity import DIGEST, directory, regular, hash_file, open_regular, fsync_dir
from .vault import Vault, canonical_json, now
from .observatory import unique_keys, reject_constant

FORMAT=1
MAX_MANIFEST=32*1024*1024
OBJECT=re.compile(r"(?:objects|evidence)/sha256/([0-9a-f]{2})/([0-9a-f]{64})")
META_KEYS={"format","vault_id","schema_version","application_version","snapshot_id","created_at",
           "referenced_objects","logical_bytes","physical_bytes","database_bytes","verification"}

def fail(message):
    raise ValueError(message)

def object_name(name):
    m=OBJECT.fullmatch(name)
    return bool(m and m[2].startswith(m[1]))

def root_path(path):
    p=Path(path).expanduser().absolute()
    if any(x.is_symlink() for x in (p,*p.parents)) or not directory(p):
        fail("unsafe backup directory")
    return p.resolve()

def scan(root):
    """Return regular files; never silently ignore an unreadable subtree."""
    files=set()
    def error(exc):
        raise ValueError("directory traversal failed") from exc
    for current,dirs,names in os.walk(root,followlinks=False,onerror=error):
        for name in dirs:
            p=Path(current)/name
            if not directory(p):
                fail("unsafe directory entry")
        for name in names:
            p=Path(current)/name
            if not regular(p):
                fail("unsafe file entry")
            files.add(p.relative_to(root).as_posix())
    return files

def manifest_bytes(entries):
    return "".join(digest+"  "+name+"\n" for name,digest in sorted(entries.items())).encode("ascii")

def parse_manifest(root):
    with open_regular(root/"SHA256SUMS") as stream:
        raw=stream.read(MAX_MANIFEST+1)
    if len(raw)>MAX_MANIFEST:
        fail("backup manifest exceeds limit")
    entries={}
    for line in raw.decode("ascii").splitlines():
        digest,sep,name=line.partition("  ")
        if (not sep or not DIGEST.fullmatch(digest) or name in entries
                or (name not in ("BACKUP.json","catalogue.sqlite3") and not object_name(name))):
            fail("invalid or duplicate backup manifest entry")
        entries[name]=digest
    if not {"BACKUP.json","catalogue.sqlite3"}<=entries.keys() or manifest_bytes(entries)!=raw:
        fail("noncanonical or incomplete backup manifest")
    return entries

def connect_read(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,isolation_level=None,timeout=30)

def schema_check(conn):
    version=conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (5,6,7,SCHEMA_VERSION):
        fail("unsupported backup schema; migrate source before backup")
    # Disallow unexpected schema objects before using catalogue queries.
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript({5:SCHEMA_V5,6:SCHEMA_V6,7:SCHEMA_V7,8:SCHEMA}[version])
        query="SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"
        if list(conn.execute(query))!=list(expected.execute(query)):
            # sqlite_master SQL can differ by IF NOT EXISTS on older migrations;
            # compare schema names/types and normalized SQL rather than whitespace.
            def normalize(rows):
                return [(r[0],r[1],r[2],re.sub(r"\s+","",re.sub(r"\bIF NOT EXISTS\b","",r[3] or "",flags=re.I))) for r in rows]
            if normalize(conn.execute(query))!=normalize(expected.execute(query)):
                fail("unexpected catalogue schema")
    return version

def projection(conn):
    version=schema_check(conn)
    ids=list(conn.execute("SELECT id FROM vault_identity WHERE singleton=1"))
    if len(ids)!=1 or not re.fullmatch("[0-9a-f]{32}",ids[0][0]):
        fail("invalid vault identity")
    objects={}
    for table,prefix in (("objects","objects"),("evidence_objects","evidence")):
        for digest,size in conn.execute("SELECT digest,size FROM "+table+" ORDER BY digest"):
            if not isinstance(digest,str) or not DIGEST.fullmatch(digest) or type(size) is not int or size<=0:
                fail("invalid catalogue object")
            objects[f"{prefix}/sha256/{digest[:2]}/{digest}"]=(digest,size)
    logical=conn.execute("SELECT coalesce(sum(o.size),0) FROM imports i JOIN objects o ON o.digest=i.digest").fetchone()[0]
    logical+=conn.execute("SELECT coalesce(sum(o.size),0) FROM evidence_links e JOIN evidence_objects o ON o.digest=e.digest").fetchone()[0]
    if version>=8:
        logical+=conn.execute("SELECT coalesce(sum(coalesce(a.size,e.size)),0) FROM handoff_items h "
                              "LEFT JOIN objects a ON a.digest=h.audio_digest LEFT JOIN evidence_objects e "
                              "ON e.digest=h.evidence_digest WHERE NOT EXISTS(SELECT 1 FROM handoff_bindings b WHERE b.item_id=h.id)").fetchone()[0]
    return {"vault_id":ids[0][0],"schema_version":version,"referenced_objects":len(objects),
            "logical_bytes":logical,"physical_bytes":sum(size for _,size in objects.values())},objects

def layout(root):
    for name in ("objects/sha256","staging"):
        (root/name).mkdir(parents=True,exist_ok=True,mode=0o700)

def sync_tree(root):
    for current,dirs,files in os.walk(root,topdown=False,followlinks=False,
                                      onerror=lambda exc: fail("sync traversal failed")):
        fsync_dir(Path(current))

def copy_db(source,target):
    with closing(connect_read(source)) as reader, closing(sqlite3.connect(target)) as out:
        reader.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")
    os.chmod(target,0o600)
    with open_regular(target) as stream:
        os.fsync(stream.fileno())

def source_store(vault,objects):
    observed=set()
    for folder in ("objects","evidence"):
        path=vault.root/folder
        if path.exists() or path.is_symlink():
            if not directory(path):
                fail("unsafe source store")
            observed.update(folder+"/"+name for name in scan(path))
    if observed!=set(objects):
        fail("source has missing, unexpected or orphan objects")
    if any(vault.staging.iterdir()):
        fail("source staging residue; inspect before backup")

def metadata_id(entries):
    return hashlib.sha256(manifest_bytes({k:v for k,v in entries.items() if k!="BACKUP.json"})).hexdigest()

def verify_vault_copy(root,db):
    """Use a scratch database for verification; backup media remain read-only."""
    with tempfile.TemporaryDirectory(prefix="phoenix-check-") as tmp:
        scratch=Path(tmp)
        target=scratch/"catalogue.sqlite3"
        digest,size=hash_file(db)
        foundry.copy_checked(db,target,digest,size)
        with closing(connect_read(target)) as conn:
            info,objects=projection(conn)
        v=Vault(root)
        v.db=target
        v.staging=scratch/"staging"
        v.staging.mkdir()
        # Empty object stores need a real directory, even if the backup contains no audio.
        result=v.verify()
        if not result["ok"]:
            fail("backup catalogue/object integrity: "+canonical_json(result["errors"]))
        return info,objects

def inspect(root):
    root=root_path(root)
    with open_regular(root/"BACKUP.json") as stream:
        raw=stream.read(65537)
    if len(raw)>65536:
        fail("backup metadata exceeds limit")
    meta=json.loads(raw,object_pairs_hook=unique_keys,parse_constant=reject_constant)
    if not isinstance(meta,dict) or set(meta)!=META_KEYS or type(meta["format"]) is not int or meta["format"]!=FORMAT:
        fail("unsupported backup metadata")
    if not isinstance(meta["snapshot_id"],str) or not DIGEST.fullmatch(meta["snapshot_id"]):
        fail("invalid snapshot identity")
    if not isinstance(meta["vault_id"],str) or not re.fullmatch("[0-9a-f]{32}",meta["vault_id"]):
        fail("invalid vault identity")
    if not isinstance(meta["application_version"],str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",meta["application_version"]):
        fail("invalid application version")
    if not isinstance(meta["created_at"],str) or datetime.fromisoformat(meta["created_at"]).utcoffset() is None:
        fail("invalid backup time")
    if meta["verification"]!="verified_at_creation":
        fail("invalid creation verification status")
    return meta

def verify_backup(path):
    try:
        root=root_path(path)
        entries=parse_manifest(root)
        if scan(root)!=set(entries)|{"SHA256SUMS"}:
            fail("backup file set mismatch")
        for current,dirs,_files in os.walk(root,followlinks=False,
                                           onerror=lambda exc: fail("backup traversal failed")):
            for name in dirs:
                rel=(Path(current)/name).relative_to(root).as_posix()
                if rel not in ("objects","objects/sha256","evidence","evidence/sha256","staging") and not re.fullmatch(
                        r"(?:objects|evidence)/sha256/[0-9a-f]{2}",rel):
                    fail("unexpected backup directory")
        for name,digest in entries.items():
            if hash_file(root/name)[0]!=digest:
                fail("backup hash mismatch: "+name)
        meta=inspect(root)
        if meta["snapshot_id"]!=metadata_id(entries):
            fail("snapshot identity mismatch")
        info,objects=verify_vault_copy(root,root/"catalogue.sqlite3")
        if set(entries)-{"BACKUP.json","catalogue.sqlite3"}!=set(objects):
            fail("manifest/catalogue object set mismatch")
        for name,(digest,size) in objects.items():
            if entries[name]!=digest or (root/name).stat().st_size!=size:
                fail("object identity/size mismatch")
        for key,value in info.items():
            if meta[key]!=value or type(meta[key]) is not type(value):
                fail("backup metadata projection mismatch")
        if type(meta["database_bytes"]) is not int or meta["database_bytes"]!=(root/"catalogue.sqlite3").stat().st_size:
            fail("database size mismatch")
        return {"ok":True,"metadata":meta,"files":len(entries)}
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,RecursionError) as exc:
        return {"ok":False,"errors":[str(exc)]}

def create(vault,destination,*,approved=False):
    if approved is not True:
        fail("explicit backup approval required")
    dest=foundry.safe_destination(vault,destination)
    stage=Path(tempfile.mkdtemp(prefix=".phoenix-backup-",dir=dest.parent))
    try:
        layout(stage)
        with closing(vault._connect()) as guard:
            guard.execute("BEGIN IMMEDIATE")
            try:
                # A separate read connection can run sqlite3_backup while the
                # reservation prevents cooperating writers from publishing bytes.
                copy_db(vault.db,stage/"catalogue.sqlite3")
                with closing(connect_read(stage/"catalogue.sqlite3")) as conn:
                    info,objects=projection(conn)
                source_store(vault,objects)
                for name,(digest,size) in objects.items():
                    target=stage/name
                    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                    foundry.copy_checked(vault.root/name,target,digest,size)
                # Detect newly introduced source residue before releasing reservation.
                source_store(vault,objects)
            finally:
                guard.rollback()
        # Independently verify the staged catalogue and its copied objects.
        verify_vault_copy(stage,stage/"catalogue.sqlite3")
        entries={name:digest for name,(digest,_) in objects.items()}
        entries["catalogue.sqlite3"]=hash_file(stage/"catalogue.sqlite3")[0]
        meta={**info,"format":FORMAT,"application_version":__version__,"created_at":now(),
              "snapshot_id":metadata_id(entries),"database_bytes":(stage/"catalogue.sqlite3").stat().st_size,
              "verification":"verified_at_creation"}
        foundry.write_bytes(stage/"BACKUP.json",(canonical_json(meta)+"\n").encode("ascii"))
        entries["BACKUP.json"]=hash_file(stage/"BACKUP.json")[0]
        foundry.write_bytes(stage/"SHA256SUMS",manifest_bytes(entries))
        if not verify_backup(stage)["ok"]:
            fail("staged backup verification failed")
        sync_tree(stage)
        foundry.publish_directory(stage,dest)
        stage=None
        fsync_dir(dest.parent)
        return {"backup":str(dest),"metadata":meta,"ok":True}
    finally:
        if stage is not None:
            shutil.rmtree(stage)

def restore(source,destination,*,approved=False):
    if approved is not True:
        fail("explicit restore approval required")
    root=root_path(source)
    dest=foundry.safe_destination(Vault(root),destination)
    # Construct Vault now to enforce its normal path policy.
    Vault(dest)
    verification=verify_backup(root)
    if not verification["ok"]:
        fail("backup verification failed: "+canonical_json(verification["errors"]))
    entries=parse_manifest(root)
    if metadata_id(entries)!=verification["metadata"]["snapshot_id"]:
        fail("backup manifest changed before restoration")
    stage=Path(tempfile.mkdtemp(prefix=".phoenix-restore-",dir=dest.parent))
    try:
        layout(stage)
        for name,digest in entries.items():
            if name=="BACKUP.json":
                continue
            target=stage/name
            target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            foundry.copy_checked(root/name,target,digest,(root/name).stat().st_size)
        if not Vault(stage).verify()["ok"]:
            fail("restored vault verification failed")
        with closing(connect_read(stage/"catalogue.sqlite3")) as conn:
            restored_info,restored_objects=projection(conn)
        if any(restored_info[k]!=verification["metadata"][k] for k in restored_info):
            fail("restored catalogue identity mismatch")
        if set(restored_objects)!=set(entries)-{"BACKUP.json","catalogue.sqlite3"}:
            fail("restored object set mismatch")
        # Recheck original backup and identity to detect source changes during copying.
        again=verify_backup(root)
        if not again["ok"] or again["metadata"]!=verification["metadata"]:
            fail("backup changed during restore")
        sync_tree(stage)
        foundry.publish_directory(stage,dest)
        stage=None
        fsync_dir(dest.parent)
        return {"restored":str(dest),"vault_id":verification["metadata"]["vault_id"],
                "snapshot_id":verification["metadata"]["snapshot_id"],"ok":True}
    finally:
        if stage is not None:
            shutil.rmtree(stage)

def compare(before,after):
    a,b=verify_backup(before),verify_backup(after)
    if not a["ok"] or not b["ok"]:
        fail("both backups must verify before comparison")
    if a["metadata"]["vault_id"]!=b["metadata"]["vault_id"]:
        fail("backups have different vault identities")
    def catalog(path):
        root=root_path(path)
        with closing(connect_read(root/"catalogue.sqlite3")) as conn:
            conn.row_factory=sqlite3.Row
            releases={}
            for row in conn.execute("SELECT * FROM releases ORDER BY id"):
                rid=row["id"]
                releases[rid]=canonical_json({"release":dict(row),
                    "tracks":[dict(x) for x in conn.execute("SELECT * FROM release_tracks WHERE release_id=? ORDER BY disc,position",(rid,))],
                    "assertions":[x[0] for x in conn.execute("SELECT id FROM assertions WHERE release_id=? ORDER BY seq",(rid,))],
                    "identifiers":[dict(x) for x in conn.execute("SELECT * FROM identifiers WHERE release_id=? ORDER BY scheme",(rid,))],
                    "evidence":[dict(x) for x in conn.execute(
                        "SELECT * FROM evidence_links WHERE release_id=? ORDER BY id",(rid,))]})
            metadata,objects=projection(conn)
            receipts={("acquisition",r[0]) for r in conn.execute("SELECT attempt_id FROM acquisition_receipts")}
            if metadata["schema_version"]>=8:
                receipts.update(("handoff",r[0]) for r in conn.execute("SELECT id FROM handoff_items"))
            return {"tracks":{r[0] for r in conn.execute("SELECT id FROM tracks")},
                    "objects":set(objects),"assertions":{r[0] for r in conn.execute("SELECT id FROM assertions")},
                    "distribution":{canonical_json(dict(r)) for r in conn.execute("SELECT * FROM distribution_events")},
                    "receipts":receipts,
                    "releases":releases}
    x,y=catalog(before),catalog(after)
    return {"vault_id":a["metadata"]["vault_id"],"added_recordings":sorted(y["tracks"]-x["tracks"]),
            "missing_recordings":sorted(x["tracks"]-y["tracks"]),
            "added_objects":sorted(y["objects"]-x["objects"]),"missing_objects":sorted(x["objects"]-y["objects"]),
            "new_assertions":sorted(y["assertions"]-x["assertions"]),
            "new_distribution_events":[json.loads(v) for v in sorted(y["distribution"]-x["distribution"])],
            "new_acquisition_receipts":sorted(receipt_id for _,receipt_id in y["receipts"]-x["receipts"]),
            "changed_release_editions":sorted(k for k in x["releases"].keys()|y["releases"].keys()
                                             if x["releases"].get(k)!=y["releases"].get(k)),
            "physical_bytes_delta":b["metadata"]["physical_bytes"]-a["metadata"]["physical_bytes"]}

COMMANDS={"backup-create","backup-inspect","backup-verify","backup-compare","restore"}
def add_commands(commands):
    a=commands.add_parser("backup-create"); a.add_argument("destination"); a.add_argument("--owner-authorized",action="store_true")
    for name in ("backup-inspect","backup-verify"):
        commands.add_parser(name).add_argument("backup")
    a=commands.add_parser("backup-compare"); a.add_argument("before"); a.add_argument("after")
    a=commands.add_parser("restore"); a.add_argument("backup"); a.add_argument("--owner-authorized",action="store_true")

def dispatch(vault,args):
    if args.command=="backup-create":
        return create(vault,args.destination,approved=args.owner_authorized)
    if args.command=="backup-inspect":
        return {"metadata":inspect(args.backup),"verified":False}
    if args.command=="backup-verify":
        return verify_backup(args.backup)
    if args.command=="backup-compare":
        return compare(args.before,args.after)
    return restore(args.backup,vault.root,approved=args.owner_authorized)
