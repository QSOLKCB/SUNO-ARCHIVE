"use strict";
const main=document.getElementById("main");
let session=null, generation=0, queue=[], queueIndex=0;
function el(tag,text,parent){const n=document.createElement(tag);if(text!==null)n.textContent=String(text);if(parent)parent.append(n);return n;}
function button(text,parent,action){const b=el("button",text,parent);b.type="button";b.addEventListener("click",()=>run(action));return b;}
function json(value,parent){el("pre",JSON.stringify(value,null,2),parent);}
function start(title){main.replaceChildren();el("h2",title,main);}
async function api(path,options){const r=await fetch(path,{cache:"no-store",...options});const v=await r.json();if(!r.ok)throw Error(v.error||"Request failed");return v;}
async function run(action){const status=document.getElementById("activity");status.textContent="Working…";try{await action();status.textContent="Ready";}catch(e){status.textContent="Request failed";el("p","Request failed: "+e.message,main).className="warn";}}
function query(path,values){return path+"?"+new URLSearchParams(values);}
function post(path,value){return api(path,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":session.csrf},body:JSON.stringify({...value,approved:true,request_id:crypto.randomUUID().replaceAll("-","")})});}
function field(parent,label,initial=""){const l=el("label",label,parent);const i=el("input",null,l);i.value=initial;return i;}
function choice(parent,label,values){const l=el("label",label,parent);const s=el("select",null,l);for(const v of values){const o=el("option",v,s);o.value=v;}return s;}
function editPanel(parent,kind,id){
 if(!session.can_edit)return;
 const a=el("article",null,parent);el("h3","Append provenance assertion",a);
 const f=choice(a,"Field",["title","alternate_titles","artist","composer","songwriter","performer","production","recording_version","release_version","publication_date","label","lyrics","owner_notes","rights"]);
 const c=choice(a,"Classification",["OWNER_ASSERTED","DOCUMENT_SUPPORTED","UNKNOWN","DISPUTED","IMPORTED_METADATA","PROVIDER_OBSERVED","INFERRED"]);
 const v=el("textarea",null,a);v.setAttribute("aria-label","Assertion JSON value");v.placeholder='JSON value, e.g. "Corrected title"';
 const prior=field(a,"Supersedes assertion ID (optional)"), evidence=field(a,"Evidence ID (optional)");
 let observed=null;
 button("Inspect current assertion IDs",a,async()=>{const d=await api(query("/api/dossier",{kind,id}));const rows=d.assertions.filter(x=>x.field===f.value);const replaced=new Set(rows.map(x=>x.supersedes));observed={field:f.value,ids:rows.filter(x=>!replaced.has(x.id)).map(x=>x.id).sort()};json(observed,a);});
 button("Record assertion",a,async()=>{if(!observed||observed.field!==f.value)throw Error("Inspect current assertions first");if(!confirm("Append this assertion without erasing history?"))return;json(await post("/api/edit",{operation:"assert",args:{kind,identity:id,field:f.value,classification:c.value,value:JSON.parse(v.value),supersedes:prior.value||null,evidence_id:evidence.value||null,expected_current:observed.ids}}),a);observed=null;});
 const scheme=kind==="track"?"ISRC":"GTIN";const ident=field(a,scheme+" (existing identifier)");
 button("Record "+scheme,a,async()=>{if(confirm("Record the existing identifier?"))json(await post("/api/edit",{operation:"identifier",args:{kind,identity:id,scheme,value:ident.value}}),a);});
}
function setQueue(items,index=0){queue=items;queueIndex=index;playQueue();}
function playQueue(){const player=document.getElementById("player");if(!queue.length)return;const item=queue[queueIndex];player.src="/media/"+encodeURIComponent(item.digest);document.getElementById("now-playing").textContent=item.title+" · "+(item.codec||item.format||"original");player.play().catch(()=>{document.getElementById("activity").textContent="Playback unavailable; select another original or use native controls.";});}
function stepQueue(delta){const next=queueIndex+delta;if(next>=0&&next<queue.length){queueIndex=next;playQueue();}}
document.getElementById("previous-track").addEventListener("click",()=>stepQueue(-1));
document.getElementById("next-track").addEventListener("click",()=>stepQueue(1));
document.getElementById("player").addEventListener("ended",()=>stepQueue(1));
document.getElementById("player").addEventListener("error",()=>{document.getElementById("activity").textContent="Playback failed: browser format support or media unavailable.";});
async function dashboard(){
 const g=++generation;const data=await api("/api/dashboard");if(g!==generation)return;
 start("Archive overview");const grid=el("section",null,main);grid.className="metrics";
 for(const [key,label] of [["recordings","Local recordings"],["audio_objects","Unique audio objects"],["evidence_objects","Evidence objects"],["physical_bytes","Stored bytes"],["known_provider_songs","Observed provider songs"],["releases","Releases"],["release_with_tracklist","Releases with tracklists"],["tracks_without_imports","Tracks without media records"],["distribution_events","Distribution events"],["rights_assertions_unknown_or_disputed","Unknown / disputed rights assertions"]]){
 const c=el("div",null,grid);c.className="metric";el("span",label,c);el("strong",Number(data[key]).toLocaleString(),c);}
 el("p","Coverage and integrity require explicit verification. A tracklist is not proof of a complete release.",main).className="warn";
 el("h3","Formats and acquisition states",main);json({formats:data.formats,acquisition_states:data.acquisition_states},main);
 el("h3","Observed inventory snapshots",main);
 for(const s of data.snapshots){const a=el("article",null,main);el("p",s.scope+" · "+s.item_count+" songs · "+s.observed_at,a);button("Verify reconciliation",a,async()=>{const r=await api(query("/api/reconcile",{snapshot:s.id}));json({counts:r.counts,verified_coverage_percent:r.verified_coverage_percent,coverage_basis:r.coverage_basis},a);});}
}
async function catalogue(page=1,filters={}){
 const g=++generation;const data=await api(query("/api/catalogue",{...filters,page}));if(g!==generation)return;start("Catalogue");
 const f=el("form",null,main);f.className="filters";
 for(const [name,label] of [["search","Title"],["artist","Release artist"],["album","Release"],["format","Container"]]){
 const l=el("label",label,f);const i=el("input",null,l);i.name=name;i.value=filters[name]||"";}
 const l=el("label","Rights assertions",f);const s=el("select",null,l);s.name="rights";
 for(const [v,t] of [["","Any"],["unknown","Unknown / absent"],["disputed","Disputed"],["asserted","Other asserted"]]){const o=el("option",t,s);o.value=v;o.selected=v===(filters.rights||"");}
 const ml=el("label","Missing media",f);const m=el("select",null,ml);m.name="missing";
 for(const [v,t] of [["","Any"],["1","Missing / unsafe"]]){const o=el("option",t,m);o.value=v;o.selected=v===(filters.missing||"");}
 const submit=el("button","Search",f);submit.type="submit";f.addEventListener("submit",e=>{e.preventDefault();run(()=>catalogue(1,Object.fromEntries(new FormData(f))));});
 for(const t of data.tracks){const a=el("article",null,main);el("h3",t.title,a);button("Track details",a,()=>track(t.id));}
 if(!data.tracks.length)el("p","No matching recordings.",main);
 const p=el("div",null,main);button("Previous",p,()=>catalogue(page-1,filters)).disabled=page===1;el("span"," Page "+page+" ",p);button("Next",p,()=>catalogue(page+1,filters)).disabled=!data.more;
}
function artwork(e,parent){if(e.role!=="artwork")return;const img=el("img",null,parent);img.src="/artwork/"+encodeURIComponent(e.id);img.alt="Archived cover artwork";}
async function track(id){
 const g=++generation;const d=await api(query("/api/track",{id}));if(g!==generation)return;start(d.track.title);
 button("Back to catalogue",main,()=>catalogue());
 for(const e of d.evidence)artwork(e,main);
 for(const m of d.media){const a=el("article",null,main);el("p",m.format+" · "+m.status,a);if(m.status==="present_length_matches"){const audio=el("audio",null,a);audio.controls=true;audio.preload="none";audio.src="/media/"+encodeURIComponent(m.digest);}el("p",m.digest,a).className="muted";}
 el("h3","Provenance history and lyrics assertions",main);json(d.assertions,main);el("h3","Evidence references",main);json(d.evidence,main);
 for(const e of d.evidence.filter(x=>x.role==="lyrics"))button("View archived lyrics",main,async()=>el("pre",(await api(query("/api/lyrics",{id:e.id}))).text,main));
 for(const m of d.media.filter(x=>x.status==="present_length_matches"))button("Play original "+m.format,main,()=>setQueue([{...m,title:d.track.title}]));
 el("p","Import IDs for release construction",main);json(d.imports,main);el("p",d.integrity_basis,main);editPanel(main,"track",id);
}
async function releases(page=1){
 const g=++generation;const d=await api(query("/api/releases",{page}));if(g!==generation)return;start("Release workspace");
 if(session.can_edit){const a=el("article",null,main);el("h3","Create release edition",a);const title=field(a,"Title"),edition=field(a,"Edition","Original"),artist=field(a,"Artist"),kind=choice(a,"Type",["single","ep","album"]),date=field(a,"Publication date (YYYY-MM-DD)"),label=field(a,"Label"),parent=field(a,"Parent edition ID (optional)");button("Create edition",a,async()=>{if(confirm("Create a new release edition?")){const r=await post("/api/edit",{operation:"release-create",args:{title:title.value,edition:edition.value,kind:kind.value,artist:artist.value,label:label.value||null,publication_date:date.value||null,parent_id:parent.value||null}});await release(r.release_id);}});}
 for(const r of d.releases){const a=el("article",null,main);el("h3",r.title,a);el("p",r.artist+" · "+r.edition+" · "+r.kind,a);button("Open release",a,()=>release(r.id));}
 button("Previous",main,()=>releases(page-1)).disabled=page===1;button("Next",main,()=>releases(page+1)).disabled=!d.more;
}
async function release(id){
 const g=++generation;const d=await api(query("/api/release",{id}));if(g!==generation)return;start(d.release.title);button("Back to releases",main,()=>releases());const a=el("article",null,main);
 for(const e of d.dossier.evidence)artwork(e,a);el("h3",d.release.artist,a);el("p",d.release.edition+" · "+(d.release.publication_date||"Unknown publication date"),a);
 for(const t of d.tracks){const line=el("p",t.disc+"."+t.position+" "+t.title,a);button("Details",line,()=>track(t.track_id));}
 el("h3","Edition, identifiers and distribution history",main);json({release:d.release,identifiers:d.dossier.identifiers,distribution:d.distribution,credits:d.track_dossiers.map(x=>({subject:x.subject_id,assertions:x.assertions,identifiers:x.identifiers}))},main);
 button("Play album in order",a,()=>setQueue(d.tracks.map(t=>({digest:t.digest,title:t.title,format:t.metadata.format?.format_name}))));
 editPanel(main,"release",id);
 if(session.can_edit){const e=el("article",null,main);el("h3","Assign original recording",e);const imp=field(e,"Import ID"),disc=field(e,"Disc","1"),position=field(e,"Position",String(d.tracks.length+1));button("Add recording",e,async()=>{if(confirm("Assign this recording at the specified position?")){await post("/api/edit",{operation:"release-track",args:{release:id,import_id:imp.value,disc:Number(disc.value),position:Number(position.value)}});await release(id);}});const event=choice(e,"Distribution event",["submission","published","takedown","withdrawal","re_release"]),dist=field(e,"Distributor"),date=field(e,"Date (YYYY-MM-DD)");button("Record distribution event",e,async()=>{if(confirm("Append distribution event?"))json(await post("/api/edit",{operation:"distribution",args:{release:id,event:event.value,distributor:dist.value,occurred_at:date.value||null,details:{}}}),e);});}
 const box=el("article",null,main);button("Run reconstruction preflight",box,async()=>json(await api(query("/api/preflight",{id})),box));
 for(const mode of ["private","distributor"]){const b=button("Export "+mode+" package",box,async()=>{if(!window.confirm("Export original media and selected metadata to the configured private export directory? Review package before sharing."))return;json(await post("/api/export",{release:id,mode}),box);});b.disabled=!session.can_export;}
}
async function preservation(){
 ++generation;start("Preservation workspace");el("p","LIVE_ACQUISITION_UNQUALIFIED — no provider download controls.",main).className="warn";
 const a=el("article",null,main);button("Verify vault",a,async()=>json(await api("/api/verify"),a));button("Inspect receipts",a,async()=>json(await api("/api/receipts"),a));
 const input=el("input",null,a);input.placeholder="Inventory snapshot SHA-256";input.setAttribute("aria-label","Snapshot SHA-256");button("Plan WAV preservation",a,async()=>json(await api(query("/api/plan",{snapshot:input.value,format:"wav"})),a));
 el("h3","Backup guidance",main);el("p","Stop all archive processes. Copy the entire private vault to an independent device. Verify the restored copy before relying on it. This is not a completed disaster-recovery qualification.",main);
}
function handoffClaims(declared = {}, controls) {
 if (!declared || typeof declared !== "object" || Array.isArray(declared)) throw Error("Claims must be an object");
 const claims = {...declared};
 for (const c of controls) {
  const updates = {};
  if (c.declared.value) updates.resource_id = c.declared.value;
  if (c.requested.value !== "unknown") updates.requested_format = c.requested.value;
  if (c.mode.value === "provider") updates.binding = {mode:"provider", snapshot_id:c.snapshot.value, song_id:c.song.value};
  if (c.mode.value === "local") updates.binding = {mode:"local", track_id:c.target.value || null};
  if (c.mode.value === "quarantine") updates.binding = null;
  if (!Object.keys(updates).length) continue;
  const ordinal = c.item.ordinal;
  const claim = Object.hasOwn(claims, ordinal) ? claims[ordinal] : {};
  if (!claim || typeof claim !== "object" || Array.isArray(claim)) throw Error("Invalid claim for item " + ordinal);
  for (const [field, value] of Object.entries(updates)) {
   const prior = claim[field];
   if (prior == null || prior === value) continue;
   if (field === "binding" && value && typeof prior === "object" &&
       Object.keys(prior).length === Object.keys(value).length &&
       Object.keys(value).every(key => prior[key] === value[key])) continue;
   throw Error("Conflicting " + field + " for item " + ordinal + ". Check the JSON declaration and item controls.");
  }
  claims[ordinal] = {...claim, ...updates};
 }
 return claims;
}

async function showHandoffHistory(panel, runId = null, offset = 0) {
 const page = el("div", null);
 panel.replaceChildren(page);
 const params = runId ? {run:runId, offset} : {offset};
 const history = await api(query("/api/handoff-history", params));
 json(history, page);
 const rows = runId ? history.items : history.runs;
 const label = runId ? "receipts" : "runs";
 if (offset > 0) button("Previous " + label, page, () => showHandoffHistory(panel, runId, Math.max(0, offset - 100)));
 if (history.more) button("Next " + label, page, () => showHandoffHistory(panel, runId, offset + rows.length));
 if (!runId) {
  const details = el("div", null);
  for (const run of rows) button("Inspect " + run.id, page, () => showHandoffHistory(details, run.id));
  page.append(details);
 }
}

async function workbench(){
 ++generation;start("Studio workbench");
 const h=el("article",null,main);el("h3","Acquisition-independent handoff",h);
 el("p","Completed local downloads only. No account login or network acquisition. Generic ZIP supported; official ZIP interoperability: DOCUMENTED_BUT_NOT_REPRODUCED.",h);
 if(session.can_import){
  const name=field(h,"Filename (direct child of import root; blank = directory)");
  const source=choice(h,"Owner-declared acquisition source",["authorized_local","official_browser","generic_zip","owner_declared_official_zip","mcp_host"]);
  const acquired=field(h,"Acquisition timestamp (ISO 8601; blank = unknown)");
  const download=choice(h,"Download permission",["unknown","allowed","denied"]);
  const channel=choice(h,"Delivery-channel permission",["unknown","allowed","denied"]);
  const extra=el("textarea",null,h);extra.setAttribute("aria-label","Optional sanitized host receipt, allocation and claims JSON");extra.placeholder='{"host_receipt":null,"allocation":null,"claims":{}}';
  button("Inspect files / ZIP and hash bytes",h,async()=>{
   const selectedName=name.value;
   const p=await api(query("/api/handoff-plan",{name:selectedName}));
   json(p,h);
   const picks=el("div",null,h);const controls=[];
   for(const item of p.items.filter(x=>x.kind==="audio")){
    const line=el("article",null,picks);el("p",item.ordinal+" · "+item.name+" · "+item.format,line);
    const declared=field(line,"Declared canonical resource UUID (optional)");
    const requested=choice(line,"Requested format",["unknown","mp3","wav","m4a","mp4"]);
    const mode=choice(line,"Identity binding",["use declaration (default: quarantine)","quarantine","local","provider"]);
    const target=field(line,"Existing local track UUID (optional)");
    const snapshot=field(line,"Inventory snapshot SHA-256");
    const song=field(line,"Canonical song UUID");
    controls.push({item,declared,requested,mode,target,snapshot,song});
   }
   button("Preserve complete planned bundle",picks,async()=>{
    const optional=extra.value.trim()?JSON.parse(extra.value):{};
    if(optional===null||Array.isArray(optional)||typeof optional!=="object"||Object.keys(optional).some(k=>!["host_receipt","allocation","claims"].includes(k)))throw Error("Use only sanitized host_receipt, allocation and claims");
    const claims=handoffClaims(optional.claims,controls);
    const declaration={source:source.value,acquired_at:acquired.value||null,download_permission:download.value,channel_permission:channel.value,allocation:optional.allocation||null,host_receipt:optional.host_receipt||null,claims};
    if(confirm("Preserve these authorized original bytes and private receipt records? Unbound audio remains outside the song catalogue.")){
      json(await post("/api/handoff-apply",{name:selectedName,plan_id:p.plan_id,declaration}),picks);
    }
   });
  });
 }else el("p","Handoff disabled. Configure --import-root.",h);
 const historyPanel=el("div",null);
 button("Inspect acquisition receipts and unresolved counts",h,()=>showHandoffHistory(historyPanel));
 h.append(historyPanel);
 if(session.can_edit){
  const id=field(h,"Unresolved audio receipt ID");
  const mode=choice(h,"Bind unresolved audio",["local","provider"]);
  const target=field(h,"Existing local track UUID (optional)");
  const snapshot=field(h,"Inventory snapshot SHA-256");
  const song=field(h,"Canonical song UUID");
  button("Confirm identity binding",h,async()=>{if(confirm("Bind this validated artifact to the explicitly selected identity? No provider lookup or rights inference."))json(await post("/api/handoff-bind",{item:id.value,binding:mode.value==="provider"?{mode:"provider",snapshot_id:snapshot.value,song_id:song.value}:{mode:"local",track_id:target.value||null}}),h);});
  const sidecar=field(h,"Unbound sidecar receipt ID");
  const subjectKind=choice(h,"Attach sidecar to",["track","release"]);
  const subjectId=field(h,"Subject UUID");
  const role=choice(h,"Evidence role",["lyrics","artwork","rights_document","distribution_receipt","release_metadata","historical_document"]);
  const sensitive=choice(h,"Evidence privacy",["private","non-sensitive"]);
  button("Confirm sidecar attachment",h,async()=>{if(confirm("Attach these exact archived evidence bytes to the selected subject?"))json(await post("/api/handoff-bind",{item:sidecar.value,binding:{mode:"evidence",subject_kind:subjectKind.value,subject_id:subjectId.value,role:role.value,sensitive:sensitive.value==="private"}}),h);});
 }
 el("p","Failed or in-flight runs: inspect history, run vault verification and preserve any reported orphan/staging evidence before manual recovery. Never retry provider acquisition.",h);
 const a=el("article",null,main);el("h3","Legacy batch import (probe-only audio)",a);
 if(session.can_import){button("Dry-run configured directory",a,async()=>{const p=await api("/api/batch-plan");json(p,a);const picks=el("div",null,a);const controls=[];for(const item of p.items.filter(x=>x.sha256)){const line=el("article",null,picks);const check=el("input",null,line);check.type="checkbox";check.setAttribute("aria-label","Select "+item.name);el("span",item.name+" · "+item.kind,line);if(item.kind==="audio"){const target=field(line,"Local track ID (blank: new or repeat source)");controls.push({item,check,decision:()=>({track_id:target.value||null})});}else{const kind=choice(line,"Subject",["track","release"]),target=field(line,"Subject ID"),role=choice(line,"Role",["lyrics","artwork","rights_document","distribution_receipt","release_metadata","historical_document"]);role.value=item.kind;const sensitive=el("input",null,line);sensitive.type="checkbox";sensitive.checked=true;sensitive.setAttribute("aria-label","Private evidence");controls.push({item,check,decision:()=>({subject_kind:kind.value,subject_id:target.value,role:role.value,sensitive:sensitive.checked})});}}button("Apply selected plan items",picks,async()=>{const decisions=Object.fromEntries(controls.filter(x=>x.check.checked).map(x=>[x.item.name,x.decision()]));if(!Object.keys(decisions).length)throw Error("Select items");if(confirm("Preserve selected authorized files exactly as planned?"))json(await post("/api/batch-apply",{plan_id:p.plan_id,decisions}),picks);});});}else el("p","Import disabled. Configure --import-root.",a);
 button("Batch history",a,async()=>json(await api("/api/batch-history"),a));
 const b=el("article",null,main);el("h3","Phoenix backups",b);
 if(session.can_backup){button("Create verified backup",b,async()=>{if(confirm("Create a new private verified backup?"))json(await post("/api/backup-create",{}),b);});button("Inspect backup history",b,async()=>{const r=await api("/api/backups");json(r,b);for(const x of r.backups)button("Verify "+x.name,b,async()=>json(await api(query("/api/backup-verify",{name:x.name})),b));});const before=field(b,"Earlier backup name"),after=field(b,"Later backup name");button("Compare verified backups",b,async()=>json(await api(query("/api/backup-compare",{before:before.value,after:after.value})),b));}else el("p","Backup root not configured.",b);
 el("p","Restore via CLI into a new destination after independent backup verification. Never overwrite the live vault.",b);
}
const views={dashboard,catalogue,releases,preservation,workbench};
for(const b of document.querySelectorAll("nav button"))b.addEventListener("click",()=>{for(const other of document.querySelectorAll("nav button"))other.removeAttribute("aria-current");b.setAttribute("aria-current","true");run(()=>views[b.dataset.view]());});
run(async()=>{session=await api("/api/session");document.getElementById("mode").textContent=session.read_only?"Read-only · loopback":"Export-enabled · loopback";await dashboard();});
