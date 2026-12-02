"""Disposable synthetic qualification; never takes an existing vault as input."""
from contextlib import closing
import argparse
import base64
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import wave
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from suno_archive import __version__, ledger, foundry, phoenix, observatory, preservation, console, handoff
from suno_archive.integrity import object_path, hash_file
from suno_archive.vault import Vault, canonical_json

STAMP="2026-01-01T00:00:00+00:00"
PNG=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ9kAAAAASUVORK5CYII=")
LYRICS=b"Synthetic historical lyrics.\n"
DOC=b"Synthetic document; no legal conclusion.\n"
NAMESPACE=uuid.UUID("adf602ed-799e-4bd5-9c74-a253a1da7190")

def require(condition,message):
    if not condition: raise AssertionError(message)

def ident(seed,label):
    return str(uuid.uuid5(NAMESPACE,str(seed)+":"+label))

def wav_bytes(seed,rep=0):
    rng=random.Random(seed)
    out=io.BytesIO()
    with wave.open(out,"wb") as stream:
        stream.setparams((1,2,8000+rep*1000,0,"NONE","not compressed"))
        stream.writeframes(struct.pack("<800h",*(rng.randint(-500,500) for _ in range(800))))
    return out.getvalue()

def rights(domain,permission="unknown"):
    return {"domain":domain,"claim":None,"holders":None,"licence":None,"licence_version":None,
            "attribution":None,"commercial_use":permission,"distribution":permission,"effective_date":None}

def inventory_file(root,songs,seed):
    path=root/"inventory.json"
    pages=[]
    for start in range(0,len(songs),250):
        i=start//250
        pages.append({"request_cursor":None if i==0 else "p"+str(i),
                      "next_cursor":None if start+250>=len(songs) else "p"+str(i+1),
                      "items":[{"id":sid,"title":title} for sid,title in songs[start:start+250]]})
    if not pages: pages=[{"request_cursor":None,"next_cursor":None,"items":[]}]
    path.write_text(canonical_json({"schema":1,"provider":"suno","scope":"synthetic-"+str(seed),
                                    "observed_at":STAMP,"pages":pages}),encoding="ascii")
    return path

def seed_fixture(root,*,recordings=100,albums=5,editions=1,representations=1,seed=7,
                 metadata_only=False,duplicate_every=4,conflicts=2,missing=0,acquisition_states=3):
    """Direct deterministic fixture construction, explicitly not import throughput."""
    if (not 1<=recordings<=10000 or not 1<=albums<=min(recordings,1000)
            or not 1<=editions<=4 or not 1<=representations<=3 or not 1<=duplicate_every<=10000
            or not 0<=conflicts<=recordings or not 0<=missing<=recordings
            or not 0<=acquisition_states<=min(recordings,10)):
        raise ValueError("fixture parameters outside bounds")
    root=Path(root).absolute()
    Vault(root/"vault") # validate Git boundary before creating root
    root.mkdir(mode=0o700)
    vault=Vault(root/"vault");vault.initialize()
    tracks=[]; release_ids=[]; songs=[]; unique={}
    with ledger.transaction(vault) as conn:
        conn.execute("UPDATE vault_identity SET id=?",(uuid.UUID(ident(seed,"vault")).hex,))
        def evidence(data):
            digest=hashlib.sha256(data).hexdigest()
            path=ledger.evidence_path(vault,digest)
            if not path.exists():
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(data)
                conn.execute("INSERT INTO evidence_objects VALUES (?,?)",(digest,len(data)))
            return digest
        cover=evidence(PNG); lyric=evidence(LYRICS); document=evidence(DOC)
        def link_evidence(digest,kind,identity,role):
            eid=ident(seed,identity+role)
            conn.execute("INSERT INTO evidence_links VALUES (?,?,?,?,?,?,?)",
                         (eid,digest,identity if kind=="track" else None,identity if kind=="release" else None,
                          role,STAMP,int(role not in ("lyrics","artwork"))))
            return eid
        def assertion(kind,identity,field,value,classification,label,evidence_id=None):
            d={"id":ident(seed,identity+label),"track_id":identity if kind=="track" else None,
               "release_id":identity if kind=="release" else None,"field":field,"classification":classification,
               "value":value,"supersedes":None,"recorded_at":STAMP,"evidence_id":evidence_id,
               "source":None,"observed_at":"2026-01-01"}
            conn.execute("INSERT INTO assertions(id,track_id,release_id,field,classification,value,"
                         "supersedes,recorded_at,evidence_id,source,observed_at,checksum) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (d["id"],d["track_id"],d["release_id"],field,classification,canonical_json(value),
                          None,STAMP,evidence_id,None,d["observed_at"],ledger.checksum(d)))
        for i in range(recordings):
            tid=ident(seed,"track"+str(i));title=f"Synthetic Recording {i:05d}"
            conn.execute("INSERT INTO tracks VALUES (?,?,?)",(tid,title,STAMP))
            imp=[]
            for j in range(representations):
                group=0 if metadata_only else i//duplicate_every
                key=(group,j)
                if key not in unique:
                    data=wav_bytes(seed+group,j)
                    digest=hashlib.sha256(data).hexdigest();path=object_path(vault.root,digest)
                    if not path.exists():
                        path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
                        metadata={"format":{"format_name":"wav"},"streams":[{"codec_type":"audio",
                                  "codec_name":"pcm_s16le","sample_rate":8000+j*1000,"channels":1}]}
                        conn.execute("INSERT INTO objects VALUES (?,?,?,?)",(digest,len(data),canonical_json(metadata),STAMP))
                    unique[key]=digest
                digest=unique[key]
                iid=ident(seed,f"import{i}:{j}")
                conn.execute("INSERT INTO imports VALUES (?,?,?,?,?)",(iid,tid,digest,f"synthetic:{i}:{j}",STAMP))
                imp.append(iid)
            tracks.append((tid,imp))
            songs.append((ident(seed,"provider"+str(i)),title))
            link_evidence(lyric,"track",tid,"lyrics")
            eid=link_evidence(document,"track",tid,"historical_document")
            assertion("track",tid,"composer","Synthetic Composer","OWNER_ASSERTED","composer")
            assertion("track",tid,"rights",rights("composition"),"UNKNOWN","rights",eid)
            if i<conflicts:
                assertion("track",tid,"composer","Synthetic Competing Claim","DISPUTED","competing")
        for i in range(albums):
            parent=None
            for edition in range(editions):
                rid=ident(seed,f"release{i}:{edition}");release_ids.append(rid)
                conn.execute("INSERT INTO releases VALUES (?,?,?,?,?,?,?,?,?)",
                             (rid,f"Synthetic Album {i}",f"Edition {edition+1}","album","Synthetic Artist",
                              None,"2026-01-01",parent,STAMP))
                parent=rid
                for pos,idx in enumerate(range(i,min(i+4,recordings)),1):
                    conn.execute("INSERT INTO release_tracks VALUES (?,?,?,?)",(rid,1,pos,tracks[idx][1][edition%representations]))
                link_evidence(cover,"release",rid,"artwork")
                conn.execute("INSERT INTO distribution_events(release_id,event,distributor,occurred_at,details) VALUES (?,?,?,?,?)",
                             (rid,"published","Synthetic Distributor","2026-01-01",canonical_json({"fixture":True})))
    path=inventory_file(root,songs,seed)
    sid=observatory.import_inventory(vault,path)["snapshot_id"]
    with ledger.transaction(vault) as conn:
        conn.executemany("INSERT INTO provider_links VALUES (?,?,?,?,?)",
                         (("suno",song,track[0],sid,STAMP) for (song,_),track in zip(songs,tracks)))
    for (song,_),state in zip(songs[:acquisition_states],
                              ("processing","permission_denied","ambiguous")*4):
        plan=preservation.plan_one(vault,sid,song,"mp3",mode="synthetic")
        aid=preservation.claim(vault,plan,"synthetic")
        preservation.transition(vault,aid,"initial_in_flight",state)
    require(vault.verify()["ok"],"fixture integrity")
    if missing:
        paths=sorted(set(unique.values()))
        if missing>len(paths): raise ValueError("missing count exceeds unique objects")
        for digest in paths[:missing]: object_path(vault.root,digest).unlink()
    return vault,release_ids,sid

def reference_album(root,seed=42,*,use_handoff=False):
    root.mkdir();vault=Vault(root/"vault");vault.initialize()
    inputs=root/"inputs";inputs.mkdir()
    songs=[(ident(seed,"song0"),"Synthetic One"),(ident(seed,"song1"),"Synthetic Two")]
    sid=observatory.import_inventory(vault,inventory_file(root,songs,seed))["snapshot_id"]
    tracks=[]
    for i,(song,title) in enumerate(songs):
        file=inputs/f"track{i}.wav";data=wav_bytes(seed+i);file.write_bytes(data)
        if use_handoff:
            source=file;kind="official_browser";ordinal="0"
            if i==1:
                source=inputs/"synthetic-local.zip";kind="generic_zip";ordinal="1"
                with zipfile.ZipFile(source,"w",compression=zipfile.ZIP_STORED) as archive:
                    archive.writestr("member.wav",data)
                    archive.writestr("member.txt",LYRICS)
            plan=handoff.plan(vault,source)
            result=handoff.apply(vault,source,plan["plan_id"],{"source":kind,"claims":{ordinal:{
                "resource_id":song,"requested_format":"wav",
                "binding":{"mode":"provider","snapshot_id":sid,"song_id":song}}}},approved=True)
            item=result["items"][int(ordinal)]
            receipt={**item["binding"],"sha256":item["receipt"]["entry"]["sha256"],"run_id":result["run_id"]}
        else:
            plan=preservation.plan_one(vault,sid,song,"wav")
            receipt=preservation.preserve_file(vault,plan,file,hashlib.sha256(data).hexdigest(),len(data),approved=True)
        tracks.append(receipt)
        lyric=inputs/f"lyric{i}.txt";lyric.write_bytes(LYRICS)
        ledger.attach(vault,"track",receipt["track_id"],"lyrics",lyric,sensitive=False)
        doc=inputs/f"rights{i}.txt";doc.write_bytes(DOC)
        eid=ledger.attach(vault,"track",receipt["track_id"],"rights_document",doc)["evidence_id"]
        ledger.assertion(vault,"track",receipt["track_id"],"composer","OWNER_ASSERTED","Synthetic Composer")
        for domain in ("composition","sound_recording","lyrics"):
            ledger.assertion(vault,"track",receipt["track_id"],"rights","DOCUMENT_SUPPORTED",
                             rights(domain,"allowed"),evidence_id=eid)
        ledger.identifier(vault,"track",receipt["track_id"],"ISRC",f"USABC260000{i+1}")
    rid=ledger.create_release(vault,"Synthetic Historical Album","Original","album","Synthetic Artist",
                              publication_date="2026-01-01")["release_id"]
    for i,t in enumerate(tracks,1): ledger.assign_track(vault,rid,t["import_id"],1,i)
    cover=inputs/"cover.png";cover.write_bytes(PNG)
    ledger.attach(vault,"release",rid,"artwork",cover,sensitive=False)
    doc=inputs/"release-rights.txt";doc.write_bytes(DOC)
    eid=ledger.attach(vault,"release",rid,"rights_document",doc)["evidence_id"]
    ledger.assertion(vault,"release",rid,"rights","DOCUMENT_SUPPORTED",rights("artwork","allowed"),evidence_id=eid)
    ledger.identifier(vault,"release",rid,"GTIN","012345678905")
    ledger.distribution(vault,rid,"published","Synthetic Distributor","2026-01-01",{"fixture":True})
    ledger.distribution(vault,rid,"withdrawal","Synthetic Distributor","2026-02-01",{})
    return vault,rid,sid,tracks

def scale_trial(root,count,seed,result):
    times={}
    result.update(recordings=count, workload="metadata_scale_shared_tiny_wav_objects", seconds=times)
    def measure(name,fn):
        start=time.perf_counter()
        try:
            return fn()
        finally:
            times[name]=round(time.perf_counter()-start,6)
    vault,releases,sid=measure("metadata_fixture_creation",lambda:seed_fixture(root,recordings=count,
                       albums=min(10,count),seed=seed,metadata_only=True))
    result["metadata_rows_per_second"]=round(count/max(times["metadata_fixture_creation"],0.000001),2)
    require(len(measure("search",lambda:console.catalogue(vault,{"search":"Synthetic"}))["tracks"])==min(count,50),"search")
    require(measure("pagination",lambda:console.catalogue(vault,{"page":"2"}))["page"]==2,"page")
    measure("release_inspection",lambda:ledger.release_detail(vault,releases[0]))
    require(measure("reconciliation",lambda:observatory.reconcile(vault,sid))["verified_coverage_percent"]==100,"reconcile")
    require(measure("verification",vault.verify)["ok"],"verify")
    backup=root/"backup"
    meta=measure("backup",lambda:phoenix.create(vault,backup,approved=True))["metadata"]
    result.update(database_bytes=meta["database_bytes"], physical_object_bytes=meta["physical_bytes"],
                  logical_reference_bytes=meta["logical_bytes"], referenced_objects=meta["referenced_objects"])
    require(measure("backup_verify",lambda:phoenix.verify_backup(backup))["ok"],"backup verify")
    require(measure("restore",lambda:phoenix.restore(backup,root/"restored",approved=True))["ok"],"restore")
    measure("release_export",lambda:foundry.export_package(vault,releases[0],root/"package",approved=True))
    require(foundry.verify_package(root/"package")["ok"],"package verify")
    result["release_export_tracks"]=min(4,count)

def mixed_trial(root,result):
    operations={}; seconds={}
    result.update(attempted=0, completed=0, expected_failures=0, unexpected_failures=0,
                  invariant_violations=0, operations=operations, seconds_by_operation=seconds)
    vault,rid,sid,tracks=reference_album(root)
    releases=[]; backups=[]
    def invariant(condition,message):
        if not condition:
            result["invariant_violations"]+=1
            raise AssertionError(message)
    def execute(name,fn,expected_error=None):
        result["attempted"]+=1
        operations[name]=operations.get(name,0)+1
        start=time.perf_counter()
        try:
            value=fn()
            invariant(expected_error is None,"expected failure not observed")
            result["completed"]+=1
            return value
        except Exception as exc:
            if expected_error and isinstance(exc,expected_error):
                result["expected_failures"]+=1
                return None
            result["unexpected_failures"]+=1
            raise
        finally:
            seconds[name]=seconds.get(name,0)+time.perf_counter()-start
    inputs=root/"mixed-inputs";inputs.mkdir()
    for i in range(20):
        (inputs/f"{i}.wav").write_bytes(wav_bytes(900+i))
    for i in range(100): execute("import",lambda i=i:vault.import_file(inputs/f"{i%20}.wav"))
    for i in range(400): execute("assertion",lambda i=i:ledger.assertion(vault,"track",
        tracks[i%2]["track_id"],"owner_notes","OWNER_ASSERTED",f"Synthetic note {i}"))
    for i in range(340): execute("catalogue_query",lambda i=i:console.catalogue(vault,{"search":str(i%10)}))
    for i in range(30):
        r=execute("release_create",lambda i=i:ledger.create_release(vault,f"Synthetic edition {i}","New","single","Synthetic Artist",
                  publication_date="2026-01-01"))["release_id"];releases.append(r)
        execute("release_assign",lambda r=r:ledger.assign_track(vault,r,tracks[0]["import_id"],1,1))
    for _ in range(10): execute("expected_duplicate_position",lambda:ledger.assign_track(vault,rid,tracks[0]["import_id"],1,1),sqlite3.IntegrityError)
    for _ in range(50): execute("reconciliation",lambda:invariant(observatory.reconcile(vault,sid)["verified_coverage_percent"]==100,"mixed reconciliation"))
    for _ in range(32): execute("verify",lambda:invariant(vault.verify()["ok"],"mixed verification"))
    for i in range(3): execute("export",lambda i=i:foundry.export_package(vault,rid,root/f"export{i}",approved=True))
    for i in range(3):
        backup=root/f"backup{i}";execute("backup",lambda backup=backup:phoenix.create(vault,backup,approved=True));backups.append(backup)
    for i in range(2):
        dest=root/f"restore{i}"
        def restore():
            phoenix.restore(backups[-1],dest,approved=True)
            invariant(Vault(dest).verify()["ok"],"restored mixed vault")
        execute("restore",restore)
    invariant(result["attempted"]==1000 and result["completed"]+result["expected_failures"]==1000,
              "mixed operation accounting")
    result["final_integrity"]=vault.verify()
    invariant(result["final_integrity"]["ok"],"mixed final integrity")
    result["actual_import_operations_per_second"]=round(100/max(seconds["import"],0.000001),2)
    result["seconds_by_operation"]={k:round(v,6) for k,v in seconds.items()}

def adversarial_trial(root,tests):
    vault,rid,sid,tracks=reference_album(root)
    backup=root/"backup";phoenix.create(vault,backup,approved=True)
    def fault(name,fn):
        target=root/("fault-"+name);shutil.copytree(backup,target)
        fn(target)
        tests[name]=not phoenix.verify_backup(target)["ok"]
        require(tests[name],"accepted corrupt backup "+name)
    fault("modified_media",lambda p:object_path(p,tracks[0]["sha256"]).write_bytes(b"changed"))
    fault("missing_object",lambda p:object_path(p,tracks[0]["sha256"]).unlink())
    fault("unexpected_file",lambda p:(p/"unmanifested").write_bytes(b"x"))
    fault("unsafe_symlink",lambda p:(p/"unsafe").symlink_to(p/"BACKUP.json"))
    fault("manifest_traversal",lambda p:(p/"SHA256SUMS").write_bytes((p/"SHA256SUMS").read_bytes()+b"0"*64+b"  ../escape\n"))
    def rehash(p):
        entries=phoenix.parse_manifest(p)
        entries["catalogue.sqlite3"]=hash_file(p/"catalogue.sqlite3")[0]
        meta=phoenix.inspect(p);meta["snapshot_id"]=phoenix.metadata_id(entries)
        meta["database_bytes"]=(p/"catalogue.sqlite3").stat().st_size
        (p/"BACKUP.json").write_text(canonical_json(meta)+"\n",encoding="ascii")
        entries["BACKUP.json"]=hash_file(p/"BACKUP.json")[0]
        (p/"SHA256SUMS").write_bytes(phoenix.manifest_bytes(entries))
    def db_fault(sql):
        def apply(p):
            with closing(sqlite3.connect(p/"catalogue.sqlite3")) as conn:
                conn.execute(sql);conn.commit()
            rehash(p)
        return apply
    fault("corrupt_receipt_rehashed",db_fault("UPDATE acquisition_receipts SET receipt='{}'"))
    fault("broken_foreign_key_rehashed",db_fault("UPDATE release_tracks SET import_id='missing'"))
    fault("invalid_schema_rehashed",db_fault("PRAGMA user_version=99"))

def inspect_console(vault,rid):
    with console.Console(vault,0) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=10)
            try:
                conn.request("GET","/api/release?id="+rid,headers={"Host":server.host})
                response=conn.getresponse();data=json.loads(response.read())
                require(response.status==200 and len(data["tracks"])==2,"console release inspection")
            finally: conn.close()
        finally: server.shutdown();thread.join(timeout=5)
    return "HTTP_CONTRACT_PASS_BROWSER_NOT_RUN"

def rehearsal(root,isolation=None):
    vault,rid,sid,tracks=reference_album(root/"original",use_handoff=True)
    handoff_before=[handoff.history(vault,t["run_id"]) for t in tracks]
    require(vault.verify()["ok"],"reference vault")
    original=frozenset(t["sha256"] for t in tracks)
    backup=root/"independent-backup";phoenix.create(vault,backup,approved=True)
    require(phoenix.verify_backup(backup)["ok"],"independent backup")
    reference=foundry.export_package(vault,rid,root/"reference-package",approved=True)
    shutil.rmtree(root/"original") # exclusively created disposable test fixture
    require(not vault.root.exists(),"original vault still present")
    restored=Vault(root/"restored")
    phoenix.restore(backup,restored.root,approved=True)
    require(restored.verify()["ok"],"restored vault")
    require([handoff.history(restored,t["run_id"]) for t in tracks]==handoff_before,"handoff provenance changed")
    zip_receipt=handoff_before[1]["items"][0]["receipt"]["entry"]
    require(hash_file(ledger.evidence_path(restored,zip_receipt["sha256"]))==(zip_receipt["sha256"],zip_receipt["size"]),"original ZIP changed")
    require(all(hash_file(object_path(restored.root,d))[0]==d for d in original),"restored media")
    result=foundry.export_package(restored,rid,root/"reconstructed",approved=True)
    require(reference["package_id"]==result["package_id"],"deterministic package identity")
    require((root/"reference-package/SHA256SUMS").read_bytes()==(root/"reconstructed/SHA256SUMS").read_bytes(),"manifest equality")
    require(foundry.verify_package(root/"reconstructed")["ok"],"independent package verification")
    inspected=inspect_console(restored,rid)
    return {"disposition":"CREATOR_INDEPENDENCE_SYNTHETIC_PASS" if isolation else
            "SYNTHETIC_REHEARSAL_WITHOUT_OS_ISOLATION","original_deleted":True,
            "backup_verified":True,"restored_verified":True,"media_sha256_preserved":True,
            "handoff_provenance_preserved":True,"generic_zip_preserved":True,
            "package_id":result["package_id"],"payload_manifests_equal":True,
            "console":inspected,"isolation":isolation,"owner_acceptance":False,"legal_clearance":False}

def isolated_child(parent_ns,drop_uid=None,drop_gid=None,evidence_dir=None):
    # Bring up only loopback in the new namespace, then drop privileges if required.
    current=os.readlink("/proc/self/ns/net")
    if current==parent_ns or {n for _,n in socket.if_nameindex()}!={"lo"}:
        raise RuntimeError("not an isolated loopback-only namespace")
    subprocess.run(["ip","link","set","lo","up"],check=True,capture_output=True)
    routes={family:subprocess.check_output(["ip",family,"route","show","default"],text=True).strip()
            for family in ("-4","-6")}
    require(not any(routes.values()),"default route in isolated namespace")
    if drop_uid is not None:
        os.setgroups([]);os.setgid(drop_gid);os.setuid(drop_uid)
    home=Path(os.environ["HOME"])
    require(not any(home.iterdir()),"clean home required")
    require(set(os.environ)<= {"PATH","HOME","LANG","LC_CTYPE"},"unexpected environment")
    evidence={"parent_netns":parent_ns,"child_netns":current,"interfaces":[n for _,n in socket.if_nameindex()],
              "default_routes":routes,"clean_home":True,"environment_keys":sorted(os.environ),
              "effective_uid":os.geteuid(),"provider_credentials_available":False}
    root=Path(tempfile.mkdtemp(prefix="sovereignty-isolated-",dir=evidence_dir))
    result=rehearsal(root,evidence)
    shutil.rmtree(root)
    print("ISOLATED_RESULT "+canonical_json(result),flush=True)

def try_isolation(root):
    if not all(shutil.which(x) for x in ("unshare","ip")) or not Path("/proc/self/ns/net").exists():
        return {"disposition":"ENVIRONMENT_BLOCKED","reason":"Linux unshare/ip/net namespace unavailable"}
    root.mkdir()
    parent=os.readlink("/proc/self/ns/net")
    with tempfile.TemporaryDirectory(prefix="sovereignty-empty-home-") as home:
        env={"PATH":os.environ["PATH"],"HOME":home,"LANG":"C.UTF-8"}
        child=[sys.executable,str(Path(__file__).resolve()),"--isolated-child",parent,"--evidence-dir",str(root)]
        commands=[["unshare","--user","--map-root-user","--net",*child]]
        # Ephemeral CI only, if runner permits sudo; drop back to runner UID before fixture work.
        if os.environ.get("GITHUB_ACTIONS")=="true" and shutil.which("sudo") and os.getuid()!=0:
            commands.append(["sudo","-n","unshare","--net","env","-i",
                             *[k+"="+v for k,v in env.items()],*child,
                             "--drop-uid",str(os.getuid()),"--drop-gid",str(os.getgid())])
        blocked=[]
        for attempt,cmd in enumerate(commands,1):
            stdout=root/f"attempt-{attempt}.stdout"
            stderr=root/f"attempt-{attempt}.stderr"
            with stdout.open("w") as out, stderr.open("w") as err:
                result=subprocess.run(cmd,env=env,stdout=out,stderr=err,timeout=180)
            error=stderr.read_text(errors="replace")
            for line in stdout.read_text().splitlines():
                if line.startswith("ISOLATED_RESULT "):
                    require(result.returncode==0,"isolated child failed")
                    return json.loads(line[len("ISOLATED_RESULT "):])
            # Do not downgrade a workload assertion failure to an environmental blocker.
            if result.returncode!=0 and ("unshare:" in error or "sudo:" in error or
                                        "RTNETLINK" in error or "ip', 'link', 'set'" in error):
                blocked.append(error.strip()[-400:]);continue
            raise RuntimeError("isolated rehearsal failed: "+error[-1000:])
        return {"disposition":"ENVIRONMENT_BLOCKED","reason":"; ".join(blocked)}

def version_command(args):
    try: return subprocess.check_output(args,cwd=ROOT,text=True,stderr=subprocess.DEVNULL,timeout=10).splitlines()[0]
    except (OSError,subprocess.SubprocessError,IndexError): return None

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--generate",type=Path)
    parser.add_argument("--recordings",type=int,default=100);parser.add_argument("--albums",type=int,default=5)
    parser.add_argument("--editions",type=int,default=1);parser.add_argument("--representations",type=int,default=1)
    parser.add_argument("--seed",type=int,default=7);parser.add_argument("--metadata-only",action="store_true")
    parser.add_argument("--duplicate-every",type=int,default=4);parser.add_argument("--conflicts",type=int,default=2)
    parser.add_argument("--missing",type=int,default=0);parser.add_argument("--acquisition-states",type=int,default=3)
    parser.add_argument("--isolated-child");parser.add_argument("--drop-uid",type=int);parser.add_argument("--drop-gid",type=int)
    parser.add_argument("--evidence-dir",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.isolated_child:
        isolated_child(args.isolated_child,args.drop_uid,args.drop_gid,args.evidence_dir);return
    if args.generate:
        vault,releases,sid=seed_fixture(args.generate,recordings=args.recordings,albums=args.albums,
                    editions=args.editions,representations=args.representations,seed=args.seed,
                    metadata_only=args.metadata_only,duplicate_every=args.duplicate_every,
                    conflicts=args.conflicts,missing=args.missing,acquisition_states=args.acquisition_states)
        print(canonical_json({"vault":str(vault.root),"releases":releases,"snapshot":sid,"integrity":vault.verify()}));return
    root=Path(tempfile.mkdtemp(prefix="sovereignty-trials-"))
    report={"schema":1,"application_version":__version__,"head":version_command(["git","rev-parse","HEAD"]),
            "tree":version_command(["git","rev-parse","HEAD^{tree}"]),"seed":args.seed,
            "environment":{"python":platform.python_version(),"sqlite":sqlite3.sqlite_version,
                           "platform":platform.platform(),"ffmpeg":version_command(["ffmpeg","-version"]),
                           "ffprobe":version_command(["ffprobe","-version"]),"uv":version_command(["uv","--version"])},
            "scale":[]}
    try:
        for count in (100,1000,10000):
            stage=f"scale-{count}"
            result={}
            report["scale"].append(result)
            scale_trial(root/stage,count,args.seed,result)
        stage="mixed"
        report[stage]={}
        mixed_trial(root/stage,report[stage])
        stage="faults"
        report[stage]={}
        adversarial_trial(root/stage,report[stage])
        stage="rehearsal"
        rehearsal_root=root/stage
        rehearsal_root.mkdir()
        report[stage]=rehearsal(rehearsal_root)
        stage="network_isolation"
        report[stage]=try_isolation(root/stage)
    except (Exception, KeyboardInterrupt) as exc:
        report.update(status="failed", evidence_dir=str(root),
                      failure={"stage":stage,"type":type(exc).__name__,"message":str(exc)})
        raise
    else:
        report["status"]="passed"
    finally:
        report["peak_rss_kib_process"]=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        receipt=canonical_json(report)
        print("SOVEREIGNTY_TRIALS "+receipt,flush=True)
        if "failure" in report:
            (root/"receipt.json").write_text(receipt+"\n",encoding="utf-8")
            (root/"traceback.txt").write_text(traceback.format_exc(),encoding="utf-8")
    shutil.rmtree(root)

if __name__=="__main__": main()
