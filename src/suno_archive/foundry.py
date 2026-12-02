"""Deterministic offline release packages. Linux atomic no-replace publication."""
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import ledger
from .integrity import CHUNK, DIGEST, directory, regular, open_regular, hash_file, object_path, fsync_dir
from .media import validate_media
from .local_media import validate_local
from .vault import canonical_json

MODES=("private","distributor")
SAFE_PATH=re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9]+)?(?:/[a-z0-9_-]+(?:\.[a-z0-9]+)?)*")
ROOT_FILES={"RELEASE.json","README.md","SHA256SUMS"}
# Opaque private assertions are deliberately not automatically exported to distributor mode.
PUBLIC_FIELDS={"composer","songwriter","performer","production","artist","alternate_titles"}

def safe_text(value):
    """Conservative screening; cannot prove arbitrary owner text contains no secrets."""
    if not isinstance(value,str) or len(value)>4096 or any(ord(c)<32 for c in value):
        raise ValueError("unsafe public metadata")
    if re.search(r"https?://|bearer\s|authorization\s*:|token\s*[=:]|password\s*[=:]|x-amz-signature|api[_ -]?key\s*[=:]",value,re.I):
        raise ValueError("potential secret in public metadata")
    return value

def public_value(value):
    if value is None:
        return None
    if isinstance(value,str):
        return safe_text(value)
    if isinstance(value,list) and len(value)<=100:
        return [safe_text(x) for x in value]
    raise ValueError("unsupported public credit value")

def object_ok(vault,t):
    try:
        path=object_path(vault.root,t["digest"])
        return directory(path.parent) and regular(path) and hash_file(path)==(t["digest"],t["size"])
    except (OSError,ValueError):
        return False

def artwork_type(path):
    with open_regular(path) as stream:
        head=stream.read(12)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    raise ValueError("unsupported artwork signature")

def current_assertions(assertions):
    """Keep every unsuperseded assertion, including competing claims."""
    superseded={a["supersedes"] for a in assertions if a["supersedes"]}
    return [a for a in assertions if a["id"] not in superseded]

def rights_review(vault,dossiers):
    issues=[]
    checked={}
    reported=set()

    def report(subject,reason,**fields):
        issue={"subject_id":subject,"reason":reason,**fields}
        key=canonical_json(issue)
        if key not in reported:
            reported.add(key)
            issues.append(issue)

    def intact(e):
        key=(e["digest"],e["size"])
        if key not in checked:
            try:
                checked[key]=ledger.evidence_ok(vault,*key)
            except (OSError,ValueError):
                checked[key]=False
        return checked[key]

    for d in dossiers:
        required=("composition","sound_recording","lyrics") if d["subject_kind"]=="track" else ("artwork",)
        subject=d["subject_id"]
        evidence={e["id"]:e for e in d["evidence"]}
        rows=current_assertions([a for a in d["assertions"] if a["field"]=="rights"])
        for domain in required:
            current=[a for a in rows if isinstance(a["value"],dict)
                     and a["value"].get("domain")==domain]
            if not current or any(a["classification"] in ("UNKNOWN","DISPUTED","INFERRED")
                                  or a["value"].get("distribution")!="allowed"
                                  or not a["evidence_id"] for a in current):
                report(subject,"rights_or_evidence_review",domain=domain)
        # A supporting document's role does not establish its integrity.
        # Check every current rights reference, even if excluded from export.
        for a in rows:
            eid=a["evidence_id"]
            if eid is not None:
                e=evidence.get(eid)
                if e is None or not intact(e):
                    report(subject,"missing_or_corrupt_rights_evidence",evidence_id=eid)
        # Preserve the existing diagnostic for standalone rights documents.
        for e in evidence.values():
            if e["role"]=="rights_document" and not intact(e):
                report(subject,"missing_or_corrupt_rights_evidence",evidence_id=e["id"])
    return issues

def assess(vault, data, mode, selected):
    release=data["release"]
    issues=[]; warnings=[]; copies=[]; tracks=[]
    if mode not in MODES:
        raise ValueError("invalid export mode")
    if not release["publication_date"]:
        issues.append("missing_publication_date")
    if not data["tracks"]:
        issues.append("missing_recordings")
    positions={}
    for t in data["tracks"]:
        positions.setdefault(t["disc"],[]).append(t["position"])
    if sorted(positions)!=list(range(1,len(positions)+1)) or any(
            p!=list(range(1,len(p)+1)) for p in positions.values()):
        issues.append("noncontiguous_disc_or_track_positions")
    if release["kind"]=="single" and len(data["tracks"])!=1:
        warnings.append("single_track_count_requires_review")
    for t in data["tracks"]:
        fmt=t["metadata"].get("format",{}).get("format_name")
        name=f"audio/d{t['disc']:04d}-t{t['position']:04d}.{fmt}" if fmt in ("mp3","wav","m4a","mp4") else None
        if not name:
            issues.append("unsupported_audio:"+t["import_id"])
        elif not object_ok(vault,t):
            issues.append("missing_or_corrupt_audio:"+t["import_id"])
        else:
            try:
                validator = validate_local if t.get("handoff") or fmt in ("m4a","mp4") else validate_media
                meta = validator(object_path(vault.root,t["digest"]),fmt,t["size"])
                copies.append((name,object_path(vault.root,t["digest"]),t["digest"],t["size"]))
                tracks.append({"disc":t["disc"],"position":t["position"],"title":safe_text(t["title"]),
                               "track_id":t["track_id"],"path":name,"sha256":t["digest"],
                               "container":fmt,"codec":meta["streams"][0]["codec_name"]})
            except (OSError,ValueError,KeyError,TypeError):
                issues.append("audio_validation_failed:"+t["import_id"])
    dossiers=[data["dossier"],*data["track_dossiers"]]
    evidence={e["id"]:e for d in dossiers for e in d["evidence"]}
    if set(selected)-set(evidence):
        raise ValueError("selected evidence is not associated with this release")
    if mode=="distributor" and selected:
        raise ValueError("distributor mode cannot include private supporting documents")
    artwork=0; included=[]
    for eid,e in sorted(evidence.items()):
        if e["role"] not in ("artwork","lyrics") and eid not in selected:
            continue
        if e["sensitive"] and eid not in selected:
            continue
        try:
            if not ledger.evidence_ok(vault,e["digest"],e["size"]):
                raise ValueError("corrupt evidence")
            path=ledger.evidence_path(vault,e["digest"])
            if e["role"]=="artwork":
                ext=artwork_type(path)
                name=f"artwork/{eid}.{ext}"
                if e["release_id"]==release["id"]:
                    artwork+=1
            elif e["role"]=="lyrics":
                # Preserve bytes; require UTF-8 for this portable text profile.
                with open_regular(path) as stream:
                    stream.read().decode("utf-8")
                name=f"lyrics/{eid}.txt"
            else:
                name=f"provenance/{eid}.bin"
            copies.append((name,path,e["digest"],e["size"]))
            included.append({"evidence_id":eid,"role":e["role"],"path":name,"sha256":e["digest"],
                             "track_id":e["track_id"],"release_id":e["release_id"]})
        except (OSError,ValueError):
            issues.append("missing_or_invalid_evidence:"+eid)
    if not artwork:
        issues.append("missing_release_artwork")
    by_track={d["subject_id"]:d for d in data["track_dossiers"]}
    for t in tracks:
        ids=by_track[t["track_id"]]["identifiers"]
        t["isrc"]=next((x["value"] for x in ids if x["scheme"]=="ISRC"),None)
        if not t["isrc"]:
            warnings.append("missing_isrc:"+t["track_id"])
        elif ledger.normalize_identifier("ISRC",t["isrc"])!=t["isrc"]:
            issues.append("invalid_isrc:"+t["track_id"])
        t["credits"]=[{"field":a["field"],"classification":a["classification"],
                       "value":public_value(a["value"])}
                      for a in current_assertions(by_track[t["track_id"]]["assertions"])
                      if a["field"] in PUBLIC_FIELDS]
        if not any(e["track_id"]==t["track_id"] and e["role"]=="lyrics" for e in included):
            warnings.append("missing_lyrics:"+t["track_id"])
    gtin=next((x["value"] for x in data["dossier"]["identifiers"] if x["scheme"]=="GTIN"),None)
    if not gtin:
        warnings.append("missing_gtin")
    elif ledger.normalize_identifier("GTIN",gtin)!=gtin:
        issues.append("invalid_gtin")
    rights=rights_review(vault,dossiers)
    result={"release_id":release["id"],"mode":mode,"blocking":sorted(set(issues)),
            "warnings":sorted(set(warnings)),"rights_review":rights,
            "distributor_requirements":"DISTRIBUTOR_REQUIREMENTS_UNVERIFIED",
            "status":["RECONSTRUCTION_BLOCKED"] if issues else ["RELEASE_PACKAGE_COMPLETE"],
            "tracks":tracks,"evidence":included}
    if rights: result["status"].append("RIGHTS_REVIEW_REQUIRED")
    result["status"].append("DISTRIBUTOR_REQUIREMENTS_UNVERIFIED")
    metadata={"schema":1,"mode":mode,"release":{k:safe_text(release[k]) if release[k] is not None else None
                 for k in ("id","title","edition","kind","artist","label","publication_date","parent_id")},
              "gtin":gtin,"tracks":tracks,"evidence":included,"preflight":result}
    return result,metadata,copies

def preflight(vault,rid,mode="private",selected=()):
    with ledger.transaction(vault,write=False) as conn:
        data = ledger.release_conn(conn, rid, public_titles=(mode == "distributor"))
        return assess(vault,data,mode,selected)[0]

def safe_destination(vault,destination):
    dest=Path(destination).expanduser().absolute()
    if any(p.is_symlink() for p in (dest,*dest.parents)) or not directory(dest.parent):
        raise ValueError("unsafe export destination")
    dest=dest.resolve()
    if dest.is_relative_to(vault.root) or any((p/".git").exists() or (p/".git").is_symlink()
                                              for p in (dest,*dest.parents)):
        raise ValueError("export outside vault and Git")
    if dest.exists() or dest.is_symlink():
        raise FileExistsError("destination exists")
    return dest

def publish_directory(stage,dest):
    # Linux renameat2 RENAME_NOREPLACE: atomic and never replaces even an empty directory.
    libc=ctypes.CDLL(None,use_errno=True)
    rename=getattr(libc,"renameat2",None)
    if rename is None:
        raise OSError("atomic no-replace directory publication unavailable")
    rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    rename.restype=ctypes.c_int
    if rename(-100,os.fsencode(stage),-100,os.fsencode(dest),1)!=0:
        code=ctypes.get_errno()
        raise OSError(code,os.strerror(code))

def copy_checked(source,target,digest,size):
    h=hashlib.sha256(); total=0
    with open_regular(source) as src,target.open("xb") as out:
        while chunk:=src.read(CHUNK):
            total+=len(chunk)
            if total>size or out.write(chunk)!=len(chunk):
                raise ValueError("copy length mismatch")
            h.update(chunk)
        if total!=size or h.hexdigest()!=digest:
            raise ValueError("source changed during export")
        out.flush(); os.fsync(out.fileno())

def write_bytes(path,data):
    with path.open("xb") as stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())

def rights_projection(value):
    """Only enumerated permissions/domain and validated date; never arbitrary text."""
    if not isinstance(value,dict):
        raise ValueError("invalid rights assertion")
    domain=value.get("domain")
    if domain not in ledger.RIGHTS:
        raise ValueError("invalid rights domain")
    result={"domain":domain}
    for key in ("commercial_use","distribution"):
        permission=value.get(key)
        if permission not in ("allowed","denied","unknown","disputed"):
            raise ValueError("invalid rights permission")
        result[key]=permission
    result["effective_date"]=ledger.day(value.get("effective_date"))
    return result

def private_projection(data):
    # No raw source paths, probe tags, account identifiers or distribution details.
    # Arbitrary assertion values/notes are retained only in local dossier CLI.
    def project(d):
        return {"subject_kind":d["subject_kind"],"subject_id":d["subject_id"],
                "assertions":[{k:a[k] for k in ("id","field","classification","supersedes","evidence_id",
                                               "recorded_at","observed_at")} |
                              ({"value":rights_projection(a["value"])} if a["field"]=="rights" else {})
                              for a in d["assertions"]],
                "evidence":[{k:e[k] for k in ("id","digest","role","size","sensitive","acquired_at")}
                            for e in d["evidence"]],"identifiers":d["identifiers"]}
    return {"release":project(data["dossier"]),"tracks":[project(d) for d in data["track_dossiers"]],
            "distribution":[{k:e[k] for k in ("seq","event","distributor","occurred_at")} for e in data["distribution"]]}

def export_package(vault,rid,destination,*,mode="private",selected=(),approved=False):
    if approved is not True:
        raise ValueError("explicit export approval required")
    dest=safe_destination(vault,destination)
    stage=None
    try:
        with ledger.transaction(vault) as conn:
            data=ledger.release_conn(conn,rid,public_titles=(mode == "distributor"))
            report,meta,copies=assess(vault,data,mode,selected)
            if report["blocking"]:
                raise ValueError("reconstruction blocked: "+", ".join(report["blocking"]))
            stage=Path(tempfile.mkdtemp(prefix=".release-stage-",dir=dest.parent))
            for folder in ("audio","artwork","lyrics","metadata","provenance"):
                (stage/folder).mkdir(mode=0o700)
            for name,source,digest,size in copies:
                if not SAFE_PATH.fullmatch(name):
                    raise ValueError("unsafe generated filename")
                copy_checked(source,stage/name,digest,size)
            write_bytes(stage/"RELEASE.json",(canonical_json(meta)+"\n").encode("ascii"))
            write_bytes(stage/"README.md",("# Release preparation package\n\n"
                "Original archived audio, not certified masters. Review rights and distributor requirements separately.\n"
                "See RELEASE.json for track order, metadata and diagnostics.\n").encode())
            if mode=="private":
                write_bytes(stage/"provenance"/"ledger.json",
                            (canonical_json(private_projection(data))+"\n").encode("ascii"))
            entries=[]
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    digest,_=hash_file(path)
                    entries.append(digest+"  "+path.relative_to(stage).as_posix()+"\n")
            manifest="".join(entries).encode("ascii")
            write_bytes(stage/"SHA256SUMS",manifest)
            if not verify_package(stage)["ok"]:
                raise ValueError("staged package verification failed")
            for folder in sorted((p for p in stage.iterdir() if p.is_dir())):
                fsync_dir(folder)
            fsync_dir(stage)
            publish_directory(stage,dest)
            stage=None
            fsync_dir(dest.parent)
        return {"package":str(dest),"package_id":hashlib.sha256(manifest).hexdigest(),
                "status":report["status"],"files":len(entries)}
    finally:
        if stage is not None:
            shutil.rmtree(stage)

def verify_package(root):
    root=Path(root).absolute()
    if not directory(root) or any(p.is_symlink() for p in root.parents):
        raise ValueError("unsafe package root")
    with open_regular(root/"SHA256SUMS") as stream:
        raw=stream.read(8*1024*1024+1)
    if len(raw)>8*1024*1024:
        raise ValueError("manifest too large")
    expected={}; errors=[]
    for line in raw.decode("ascii").splitlines():
        digest,sep,name=line.partition("  ")
        if (not sep or not DIGEST.fullmatch(digest) or name=="SHA256SUMS" or
                (name not in ROOT_FILES and not SAFE_PATH.fullmatch(name)) or name in expected):
            raise ValueError("invalid manifest entry")
        expected[name]=digest
    if not {"RELEASE.json","README.md"}<=set(expected):
        errors.append("missing_required_manifest_entries")
    actual=set()
    def traversal_error(_exc):
        errors.append("directory_traversal_failed")

    for current,dirs,files in os.walk(root,followlinks=False,onerror=traversal_error):
        for name in dirs:
            if not directory(Path(current)/name):
                errors.append("unsafe_directory")
        for name in files:
            path=Path(current)/name
            rel=path.relative_to(root).as_posix()
            if rel=="SHA256SUMS": continue
            actual.add(rel)
            try:
                if not regular(path) or rel not in expected or hash_file(path)[0]!=expected[rel]:
                    errors.append("invalid_file:"+rel)
            except (OSError,ValueError):
                errors.append("unreadable_file:"+rel)
    if actual!=set(expected):
        errors.append("manifest_file_set_mismatch")
    return {"ok":not errors,"errors":errors,"files":len(expected),
            "package_id":hashlib.sha256(raw).hexdigest()}

COMMANDS={"release-preflight","release-export","package-verify"}
def add_commands(commands):
    a=commands.add_parser("release-preflight"); a.add_argument("release")
    a.add_argument("--mode",choices=MODES,default="private")
    a=commands.add_parser("release-export"); a.add_argument("release"); a.add_argument("destination")
    a.add_argument("--mode",choices=MODES,default="private")
    a.add_argument("--include-evidence",action="append",default=[])
    a.add_argument("--owner-authorized",action="store_true")
    commands.add_parser("package-verify").add_argument("destination")

def dispatch(vault,args):
    if args.command=="release-preflight": return preflight(vault,args.release,args.mode)
    if args.command=="package-verify": return verify_package(args.destination)
    return export_package(vault,args.release,args.destination,mode=args.mode,selected=args.include_evidence,
                          approved=args.owner_authorized)
