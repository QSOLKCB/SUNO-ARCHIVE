"""Offline append-only evidence and release catalogue. No legal determinations."""
from contextlib import contextmanager, closing
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import uuid

from .integrity import CHUNK, DIGEST, directory, regular, open_regular, hash_file, fsync_dir
from .vault import canonical_json, now
from .observatory import load_inventory

CLASSES = ("OWNER_ASSERTED", "IMPORTED_METADATA", "PROVIDER_OBSERVED",
           "DOCUMENT_SUPPORTED", "INFERRED", "UNKNOWN", "DISPUTED")
FIELDS = ("title", "alternate_titles", "composer", "songwriter", "performer", "production",
          "artist", "aliases", "creation_date", "publication_date", "recording_version",
          "release_version", "generation_platform", "generation_model", "prompt", "lyrics",
          "generation_history", "editing_history", "parent_composition", "derivative_relationship",
          "source_reference", "owner_notes", "label", "rights")
ROLES = ("lyrics", "artwork", "rights_document", "distribution_receipt",
         "release_metadata", "historical_document")
EVENTS = ("submission", "published", "takedown", "withdrawal", "re_release")
RIGHTS = ("composition", "sound_recording", "artwork", "lyrics")
MAX_EVIDENCE = 64 * 1024 * 1024

def text(value, *, nullable=False, limit=4096):
    if value is None and nullable:
        return value
    if not isinstance(value, str) or not value.strip() or len(value)>limit or "\x00" in value:
        raise ValueError("invalid text")
    return value

def day(value):
    if value is not None:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat()!=value:
            raise ValueError("invalid ISO date")
    return value

def checksum(value):
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()

@contextmanager
def transaction(vault, *, write=True):
    with closing(vault._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] < 4:
                raise ValueError("run migrate before using provenance")
            yield conn
            if write:
                conn.commit()
        finally:
            if conn.in_transaction:
                conn.rollback()

def subject(conn, kind, identity):
    if kind not in ("track", "release"):
        raise ValueError("invalid subject kind")
    table = "tracks" if kind=="track" else "releases"
    if not conn.execute("SELECT 1 FROM "+table+" WHERE id=?", (identity,)).fetchone():
        raise ValueError("unknown subject")
    return (identity,None) if kind=="track" else (None,identity)

def validate_assertion(field, classification, value):
    if field not in FIELDS or classification not in CLASSES:
        raise ValueError("invalid assertion field or classification")
    if len(canonical_json(value)) > 262144:
        raise ValueError("assertion too large")
    if classification=="UNKNOWN" and value is not None and field!="rights":
        raise ValueError("unknown value must be null")
    if field in ("creation_date","publication_date"):
        day(value)
    if field=="rights":
        if not isinstance(value,dict) or set(value)!={"domain","claim","holders","licence","licence_version",
                "attribution","commercial_use","distribution","effective_date"}:
            raise ValueError("invalid structured rights assertion")
        if value["domain"] not in RIGHTS:
            raise ValueError("invalid rights domain")
        for k in ("commercial_use","distribution"):
            if value[k] not in ("allowed","denied","unknown","disputed"):
                raise ValueError("invalid permission assertion")
        for k in ("claim","licence","licence_version","attribution"):
            text(value[k],nullable=True)
        holders=value["holders"]
        if holders is not None and (not isinstance(holders,list) or len(holders)>100):
            raise ValueError("invalid holder list")
        for holder in holders or []:
            text(holder)
        day(value["effective_date"])
        if classification=="UNKNOWN" and (value["commercial_use"]!="unknown" or value["distribution"]!="unknown"):
            raise ValueError("unknown rights cannot assert permission")

def current_ids(conn,kind,identity,field):
    column="track_id" if kind=="track" else "release_id"
    return [r[0] for r in conn.execute(
        "SELECT a.id FROM assertions a WHERE a."+column+"=? AND a.field=? "
        "AND NOT EXISTS(SELECT 1 FROM assertions b WHERE b.supersedes=a.id) ORDER BY a.id",
        (identity,field))]

def assertion_text(classification, value):
    if classification not in ("UNKNOWN", "DISPUTED", "INFERRED") and isinstance(value, str) and value.strip():
        return value
    return None

def effective_text(dossier,field,original):
    rows=[a for a in dossier["assertions"] if a["field"]==field]
    superseded={a["supersedes"] for a in rows if a["supersedes"]}
    active=[a for a in rows if a["id"] not in superseded]
    if len(active)==1:
        return assertion_text(active[0]["classification"], active[0]["value"]) or original
    return original

def assertion(vault, kind, identity, field, classification, value, *, supersedes=None,
              evidence_id=None, source=None, observed_at=None, expected_current=None):
    validate_assertion(field, classification, value)
    text(source,nullable=True)
    day(observed_at)
    with transaction(vault) as conn:
        track,release=subject(conn,kind,identity)
        if expected_current is not None:
            active=current_ids(conn,kind,identity,field)
            if (not isinstance(expected_current,list) or sorted(expected_current)!=active
                    or (supersedes is not None and supersedes not in active)):
                raise ValueError("stale assertion history")
        if supersedes:
            prior=conn.execute("SELECT * FROM assertions WHERE id=?", (supersedes,)).fetchone()
            if not prior or (prior["track_id"],prior["release_id"],prior["field"])!=(track,release,field):
                raise ValueError("correction must reference same subject and field")
            if field=="rights" and json.loads(prior["value"])["domain"]!=value["domain"]:
                raise ValueError("correction must reference same rights domain")
        if evidence_id:
            e=conn.execute("SELECT track_id,release_id FROM evidence_links WHERE id=?", (evidence_id,)).fetchone()
            if not e or tuple(e)!=(track,release):
                raise ValueError("evidence must belong to subject")
        if classification=="DOCUMENT_SUPPORTED" and not evidence_id:
            raise ValueError("document evidence required")
        data={"id":str(uuid.uuid4()),"track_id":track,"release_id":release,"field":field,
              "classification":classification,"value":value,"supersedes":supersedes,
              "recorded_at":now(),"evidence_id":evidence_id,"source":source,"observed_at":observed_at}
        conn.execute("INSERT INTO assertions(id,track_id,release_id,field,classification,value,"
                     "supersedes,recorded_at,evidence_id,source,observed_at,checksum) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (*[data[k] for k in ("id","track_id","release_id","field","classification")],
                      canonical_json(value),supersedes,data["recorded_at"],evidence_id,source,observed_at,checksum(data)))
        return data

def create_release(vault,title,edition,kind,artist,*,label=None,publication_date=None,parent_id=None):
    for value in (title,edition,artist):
        text(value)
    text(label,nullable=True)
    day(publication_date)
    if kind not in ("single","ep","album"):
        raise ValueError("invalid release kind")
    rid=str(uuid.uuid4())
    with transaction(vault) as conn:
        if parent_id:
            subject(conn,"release",parent_id)
        conn.execute("INSERT INTO releases VALUES (?,?,?,?,?,?,?,?,?)",
                     (rid,title,edition,kind,artist,label,publication_date,parent_id,now()))
    return {"release_id":rid}

def assign_track(vault, release, import_id, disc, position):
    if any(type(x) is not int or not 1<=x<=9999 for x in (disc,position)):
        raise ValueError("invalid disc or position")
    with transaction(vault) as conn:
        subject(conn,"release",release)
        conn.execute("INSERT INTO release_tracks VALUES (?,?,?,?)",(release,disc,position,import_id))
    return {"release_id":release,"disc":disc,"position":position,"import_id":import_id}

def normalize_identifier(scheme,value):
    if not isinstance(value,str):
        raise ValueError("invalid identifier")
    if scheme=="ISRC":
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}",value):
            raise ValueError("invalid ISRC")
        return value
    if scheme=="GTIN":
        if not re.fullmatch(r"(?:[0-9]{12}|[0-9]{13})",value):
            raise ValueError("expected UPC-A or EAN-13")
        if sum(int(c)*(3 if i%2 else 1) for i,c in enumerate(reversed(value)))%10:
            raise ValueError("invalid UPC/EAN checksum")
        return value.zfill(13)
    raise ValueError("unknown identifier scheme")

def identifier(vault,kind,identity,scheme,value):
    normalized=normalize_identifier(scheme,value)
    if (kind,scheme) not in (("track","ISRC"),("release","GTIN")):
        raise ValueError("identifier subject mismatch")
    with transaction(vault) as conn:
        track,release=subject(conn,kind,identity)
        conn.execute("INSERT INTO identifiers VALUES (?,?,?,?)",(scheme,normalized,track,release))
    return {"scheme":scheme,"value":normalized}

def distribution(vault,release,event,distributor,occurred_at,details):
    if event not in EVENTS or not isinstance(details,dict) or len(canonical_json(details))>262144:
        raise ValueError("invalid distribution event")
    text(distributor)
    day(occurred_at)
    with transaction(vault) as conn:
        subject(conn,"release",release)
        row=conn.execute("INSERT INTO distribution_events(release_id,event,distributor,occurred_at,details)"
                         " VALUES (?,?,?,?,?)",(release,event,distributor,occurred_at,canonical_json(details)))
        return {"sequence":row.lastrowid}

def evidence_path(vault,digest):
    if not isinstance(digest,str) or not DIGEST.fullmatch(digest):
        raise ValueError("invalid evidence digest")
    return vault.root/"evidence"/"sha256"/digest[:2]/digest

def evidence_ok(vault,digest,size):
    path=evidence_path(vault,digest)
    return (all(directory(p) for p in (path.parent,path.parent.parent,path.parent.parent.parent))
            and regular(path) and hash_file(path)==(digest,size))

def attach(vault,kind,identity,role,source,*,sensitive=True,expected_digest=None,expected_size=None,idempotent=False):
    if role not in ROLES or type(sensitive) is not bool:
        raise ValueError("invalid evidence role")
    source=Path(source).expanduser().absolute()
    if source.resolve().is_relative_to(vault.root):
        raise ValueError("source must be outside vault")
    with transaction(vault) as conn:
        track,release=subject(conn,kind,identity)
        stage=None
        try:
            with open_regular(source) as inp, tempfile.NamedTemporaryFile(dir=vault.staging,delete=False) as out:
                stage=Path(out.name)
                before=os.fstat(inp.fileno())
                if not 0<before.st_size<=MAX_EVIDENCE:
                    raise ValueError("evidence size outside bounds")
                h=hashlib.sha256()
                total=0
                while chunk:=inp.read(CHUNK):
                    total+=len(chunk)
                    if total>MAX_EVIDENCE or out.write(chunk)!=len(chunk):
                        raise ValueError("evidence write failed")
                    h.update(chunk)
                after=os.fstat(inp.fileno())
                if total!=before.st_size or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(
                        after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                    raise ValueError("evidence changed during copy")
                out.flush()
                os.fsync(out.fileno())
            digest=h.hexdigest()
            if ((expected_digest is not None and digest!=expected_digest)
                    or (expected_size is not None and total!=expected_size)):
                raise ValueError("planned evidence bytes changed")
            dest=evidence_path(vault,digest)
            for folder in (dest.parent.parent.parent,dest.parent.parent,dest.parent):
                if not folder.exists() and not folder.is_symlink():
                    folder.mkdir(mode=0o700)
                    fsync_dir(folder.parent)
                if not directory(folder):
                    raise ValueError("unsafe evidence directory")
            existing=conn.execute("SELECT size FROM evidence_objects WHERE digest=?",(digest,)).fetchone()
            if dest.exists() or dest.is_symlink():
                if not evidence_ok(vault,digest,total):
                    raise ValueError("evidence integrity failure")
            elif existing:
                raise ValueError("catalogued evidence missing")
            else:
                os.link(stage,dest,follow_symlinks=False)
            if existing and existing[0]!=total:
                raise ValueError("evidence catalogue size mismatch")
            with open_regular(dest) as published:
                os.fsync(published.fileno())
            fsync_dir(dest.parent)
            if not existing:
                conn.execute("INSERT INTO evidence_objects VALUES (?,?)",(digest,total))
            if idempotent:
                prior=conn.execute("SELECT id FROM evidence_links WHERE digest=? AND track_id IS ? "
                                   "AND release_id IS ? AND role=? AND sensitive=? ORDER BY id LIMIT 1",
                                   (digest,track,release,role,int(sensitive))).fetchone()
                if prior:
                    return {"evidence_id":prior[0],"sha256":digest,"size":total,"already_attached":True}
            eid=str(uuid.uuid4())
            conn.execute("INSERT INTO evidence_links VALUES (?,?,?,?,?,?,?)",
                         (eid,digest,track,release,role,now(),int(sensitive)))
            stage.unlink()
            stage=None
            fsync_dir(vault.staging)
            return {"evidence_id":eid,"sha256":digest,"size":total}
        finally:
            if stage is not None:
                stage.unlink(missing_ok=True)

def dossier_conn(conn,kind,identity):
    track,release=subject(conn,kind,identity)
    column="track_id" if track else "release_id"
    assertions=[]
    for row in conn.execute("SELECT * FROM assertions WHERE "+column+"=? ORDER BY seq",(identity,)):
        data=dict(row)
        data["value"]=json.loads(data["value"])
        assertions.append(data)
    return {"subject_kind":kind,"subject_id":identity,"assertions":assertions,
            "evidence":[dict(r) for r in conn.execute(
                "SELECT e.*,o.size FROM evidence_links e JOIN evidence_objects o ON o.digest=e.digest "
                "WHERE "+column+"=? ORDER BY e.id",(identity,))],
            "identifiers":[dict(r) for r in conn.execute("SELECT * FROM identifiers WHERE "+column+"=? ORDER BY scheme",(identity,))]}

def dossier(vault,kind,identity):
    with transaction(vault,write=False) as conn:
        return dossier_conn(conn,kind,identity)

def release_conn(conn,rid,*,public_titles=False):
    subject(conn,"release",rid)
    release=dict(conn.execute("SELECT * FROM releases WHERE id=?",(rid,)).fetchone())
    tracks=[dict(r) for r in conn.execute(
        "SELECT rt.disc,rt.position,i.id AS import_id,i.track_id,i.digest,t.title,o.size,o.metadata "
        "FROM release_tracks rt JOIN imports i ON i.id=rt.import_id JOIN tracks t ON t.id=i.track_id "
        "JOIN objects o ON o.digest=i.digest WHERE rt.release_id=? ORDER BY rt.disc,rt.position",(rid,))]
    has_handoffs = conn.execute("PRAGMA user_version").fetchone()[0] >= 8
    for t in tracks:
        t["metadata"]=json.loads(t["metadata"])
        if has_handoffs:
            if public_titles:
                # A handoff-created track uses the private source basename as its
                # catalogue title, even when a later import is selected for export.
                first = conn.execute(
                    "SELECT source_path FROM imports WHERE track_id=? ORDER BY rowid LIMIT 1",
                    (t["track_id"],)).fetchone()
                if first[0].startswith("handoff:"):
                    t["title"] = "Local recording"
            handoff=conn.execute("SELECT h.receipt,h.checksum FROM handoff_bindings b JOIN handoff_items h "
                                 "ON h.id=b.item_id WHERE b.import_id=?",(t["import_id"],)).fetchone()
            if handoff:
                from .handoff import digest
                receipt=json.loads(handoff["receipt"])
                if digest(receipt)!=handoff["checksum"] or receipt["entry"]["sha256"]!=t["digest"]:
                    raise ValueError("invalid handoff representation receipt")
                t["metadata"]=receipt["observed"]
                t["handoff"]=True
    events=[dict(r) for r in conn.execute("SELECT * FROM distribution_events WHERE release_id=? ORDER BY seq",(rid,))]
    for e in events:
        e["details"]=json.loads(e["details"])
    rd=dossier_conn(conn,"release",rid)
    td=[dossier_conn(conn,"track",t["track_id"]) for t in tracks]
    # Preserve original fields in the catalogue; project unambiguous corrections.
    for field,assertion_field in (("title","title"),("artist","artist"),("label","label"),
                                 ("publication_date","publication_date"),("edition","release_version")):
        release[field]=effective_text(rd,assertion_field,release[field])
    for t,d in zip(tracks,td):
        t["title"]=effective_text(d,"title",t["title"])
    return {"release":release,"tracks":tracks,"dossier":rd,
            "distribution":events,"track_dossiers":td}

def release_detail(vault,rid):
    with transaction(vault,write=False) as conn:
        return release_conn(conn,rid)

def verify_ledger(vault,conn):
    errors=[]
    def fail(kind,identity):
        errors.append({"kind":kind,"id":identity})
    for row in conn.execute("SELECT * FROM assertions ORDER BY seq"):
        try:
            data=dict(row)
            data.pop("seq")
            expected=data.pop("checksum")
            data["value"]=json.loads(data["value"])
            validate_assertion(data["field"],data["classification"],data["value"])
            if checksum(data)!=expected:
                raise ValueError("checksum")
            if row["supersedes"]:
                prior=conn.execute("SELECT * FROM assertions WHERE id=?",(row["supersedes"],)).fetchone()
                if not prior or prior["seq"]>=row["seq"] or any(prior[k]!=row[k] for k in ("track_id","release_id","field")):
                    raise ValueError("correction")
                if row["field"]=="rights" and json.loads(prior["value"])["domain"]!=data["value"]["domain"]:
                    raise ValueError("rights domain")
            if row["evidence_id"]:
                e=conn.execute("SELECT track_id,release_id FROM evidence_links WHERE id=?",(row["evidence_id"],)).fetchone()
                if not e or tuple(e)!=(row["track_id"],row["release_id"]):
                    raise ValueError("evidence subject")
            elif row["classification"]=="DOCUMENT_SUPPORTED":
                raise ValueError("missing evidence")
        except (ValueError,TypeError,KeyError,RecursionError):
            fail("provenance_assertion_integrity",row["id"])
    for row in conn.execute("SELECT * FROM identifiers"):
        try:
            if normalize_identifier(row["scheme"],row["value"])!=row["value"]:
                raise ValueError("identifier")
        except ValueError:
            fail("identifier_integrity",row["value"])
    expected=set()
    for digest,size in conn.execute("SELECT digest,size FROM evidence_objects"):
        expected.add(digest)
        try:
            if not evidence_ok(vault,digest,size):
                fail("evidence_integrity",digest)
        except (ValueError,OSError):
            fail("evidence_integrity",digest)
    for row in conn.execute("SELECT id,role FROM evidence_links"):
        if row["role"] not in ROLES:
            fail("evidence_role",row["id"])
    handoff_refs=(" AND NOT EXISTS (SELECT 1 FROM handoff_items h WHERE h.evidence_digest=evidence_objects.digest)"
                  if conn.execute("PRAGMA user_version").fetchone()[0]>=8 else "")
    for row in conn.execute("SELECT digest FROM evidence_objects WHERE NOT EXISTS "
                            "(SELECT 1 FROM evidence_links WHERE evidence_links.digest=evidence_objects.digest)"+handoff_refs):
        fail("unreferenced_evidence",row[0])
    root=vault.root/"evidence"
    if root.exists() or root.is_symlink():
        store=root/"sha256"
        if not directory(root) or not directory(store):
            fail("unsafe_evidence_store","evidence")
        else:
            for shard in store.iterdir():
                if not directory(shard) or not re.fullmatch("[0-9a-f]{2}",shard.name):
                    fail("unexpected_evidence_entry",shard.name)
                    continue
                for f in shard.iterdir():
                    if not regular(f) or not DIGEST.fullmatch(f.name) or f.name[:2]!=shard.name or f.name not in expected:
                        fail("unexpected_evidence_entry",f.name)
    return errors

COMMANDS={"assert","attach-evidence","release-create","release-track","identifier","distribution-event","dossier","release-show"}
def add_commands(commands):
    a=commands.add_parser("assert")
    a.add_argument("kind",choices=("track","release")); a.add_argument("identity")
    a.add_argument("field",choices=FIELDS); a.add_argument("classification",choices=CLASSES)
    a.add_argument("value_file"); a.add_argument("--supersedes"); a.add_argument("--evidence-id")
    a.add_argument("--source"); a.add_argument("--observed-at")
    e=commands.add_parser("attach-evidence")
    e.add_argument("kind",choices=("track","release")); e.add_argument("identity")
    e.add_argument("role",choices=ROLES); e.add_argument("source"); e.add_argument("--non-sensitive",action="store_true")
    r=commands.add_parser("release-create")
    for name in ("title","edition","kind","artist"): r.add_argument(name)
    r.add_argument("--label"); r.add_argument("--publication-date"); r.add_argument("--parent-id")
    t=commands.add_parser("release-track")
    t.add_argument("release"); t.add_argument("import_id"); t.add_argument("disc",type=int); t.add_argument("position",type=int)
    i=commands.add_parser("identifier")
    for name in ("kind","identity","scheme","value"): i.add_argument(name)
    d=commands.add_parser("distribution-event")
    for name in ("release","event","distributor","details_file"): d.add_argument(name)
    d.add_argument("--occurred-at")
    s=commands.add_parser("dossier"); s.add_argument("kind"); s.add_argument("identity")
    commands.add_parser("release-show").add_argument("release")

def dispatch(vault,a):
    if a.command=="assert":
        return assertion(vault,a.kind,a.identity,a.field,a.classification,load_inventory(a.value_file),
                         supersedes=a.supersedes,evidence_id=a.evidence_id,source=a.source,observed_at=a.observed_at)
    if a.command=="attach-evidence":
        return attach(vault,a.kind,a.identity,a.role,a.source,sensitive=not a.non_sensitive)
    if a.command=="release-create":
        return create_release(vault,a.title,a.edition,a.kind,a.artist,label=a.label,
                              publication_date=a.publication_date,parent_id=a.parent_id)
    if a.command=="release-track":
        return assign_track(vault,a.release,a.import_id,a.disc,a.position)
    if a.command=="identifier":
        return identifier(vault,a.kind,a.identity,a.scheme,a.value)
    if a.command=="distribution-event":
        return distribution(vault,a.release,a.event,a.distributor,a.occurred_at,load_inventory(a.details_file))
    if a.command=="dossier":
        return dossier(vault,a.kind,a.identity)
    return release_detail(vault,a.release)
