"use strict";
const main=document.getElementById("main");
let session=null, generation=0;
function el(tag,text,parent){const n=document.createElement(tag);if(text!==null)n.textContent=String(text);if(parent)parent.append(n);return n;}
function button(text,parent,action){const b=el("button",text,parent);b.type="button";b.addEventListener("click",()=>run(action));return b;}
function json(value,parent){el("pre",JSON.stringify(value,null,2),parent);}
function start(title){main.replaceChildren();el("h2",title,main);}
async function api(path,options){const r=await fetch(path,{cache:"no-store",...options});const v=await r.json();if(!r.ok)throw Error(v.error||"Request failed");return v;}
async function run(action){try{await action();}catch(e){el("p","Request failed: "+e.message,main).className="warn";}}
function query(path,values){return path+"?"+new URLSearchParams(values);}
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
 el("h3","Provenance history and lyrics assertions",main);json(d.assertions,main);el("h3","Evidence references",main);json(d.evidence,main);el("p",d.integrity_basis,main);
}
async function releases(page=1){
 const g=++generation;const d=await api(query("/api/releases",{page}));if(g!==generation)return;start("Release workspace");
 for(const r of d.releases){const a=el("article",null,main);el("h3",r.title,a);el("p",r.artist+" · "+r.edition+" · "+r.kind,a);button("Open release",a,()=>release(r.id));}
 button("Previous",main,()=>releases(page-1)).disabled=page===1;button("Next",main,()=>releases(page+1)).disabled=!d.more;
}
async function release(id){
 const g=++generation;const d=await api(query("/api/release",{id}));if(g!==generation)return;start(d.release.title);button("Back to releases",main,()=>releases());const a=el("article",null,main);
 for(const e of d.dossier.evidence)artwork(e,a);el("h3",d.release.artist,a);el("p",d.release.edition+" · "+(d.release.publication_date||"Unknown publication date"),a);
 for(const t of d.tracks){const line=el("p",t.disc+"."+t.position+" "+t.title,a);button("Details",line,()=>track(t.track_id));}
 el("h3","Edition, identifiers and distribution history",main);json({release:d.release,identifiers:d.dossier.identifiers,distribution:d.distribution,credits:d.track_dossiers.map(x=>({subject:x.subject_id,assertions:x.assertions,identifiers:x.identifiers}))},main);
 const box=el("article",null,main);button("Run reconstruction preflight",box,async()=>json(await api(query("/api/preflight",{id})),box));
 for(const mode of ["private","distributor"]){const b=button("Export "+mode+" package",box,async()=>{if(!window.confirm("Export original media and selected metadata to the configured private export directory? Review package before sharing."))return;json(await api("/api/export",{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":session.csrf},body:JSON.stringify({release:id,mode,approved:true})}),box);});b.disabled=session.read_only;}
}
async function preservation(){
 ++generation;start("Preservation workspace");el("p","LIVE_ACQUISITION_UNQUALIFIED — no provider download controls.",main).className="warn";
 const a=el("article",null,main);button("Verify vault",a,async()=>json(await api("/api/verify"),a));button("Inspect receipts",a,async()=>json(await api("/api/receipts"),a));
 const input=el("input",null,a);input.placeholder="Inventory snapshot SHA-256";input.setAttribute("aria-label","Snapshot SHA-256");button("Plan WAV preservation",a,async()=>json(await api(query("/api/plan",{snapshot:input.value,format:"wav"})),a));
 el("h3","Backup guidance",main);el("p","Stop all archive processes. Copy the entire private vault to an independent device. Verify the restored copy before relying on it. This is not a completed disaster-recovery qualification.",main);
}
const views={dashboard,catalogue,releases,preservation};
for(const b of document.querySelectorAll("nav button"))b.addEventListener("click",()=>{for(const other of document.querySelectorAll("nav button"))other.removeAttribute("aria-current");b.setAttribute("aria-current","true");run(()=>views[b.dataset.view]());});
run(async()=>{session=await api("/api/session");document.getElementById("mode").textContent=session.read_only?"Read-only · loopback":"Export-enabled · loopback";await dashboard();});
