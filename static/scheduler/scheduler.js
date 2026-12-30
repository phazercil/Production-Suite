"use strict";
/* Scheduler front end.
 * The scheduling engine runs in Django (scheduler/engine.py). This script draws the board from the
 * server's results, lets planners drag stages onto lines, and posts every change back. Saving a
 * change also rebuilds the Stage 1 queues the Operator Kiosk shows as "Up next".
 */
const MIN=6e4, HOUR=36e5, DAY=864e5;
const STAGES={
  s1:{name:"Stage 1 · Pleating",short:"Stage 1",tag:"S1"},
  eb:{name:"Stage 2 · End Bands",short:"End Band",tag:"EB"},
  ac:{name:"Arts & Crafts",short:"Arts & Crafts",tag:"A&C"},
  gb:{name:"Glue Bead",short:"Glue Bead",tag:"GB"},
  pk:{name:"Packaging",short:"Packaging",tag:"PK"}};
const STAGE_ORDER=["s1","eb","ac","gb","pk"];
/* An S2K order (plant/mofamily.py) has one MO per stage: the stage's own S2K number, and what that stage makes. */
const stageMo=(mo,o)=>(mo.stageMos||{})[o];
const stageQty=(mo,o)=>((mo.stageQty||{})[o])||mo.qty;
const noS1=mo=>!(mo.ops&&mo.ops.s1);
const stageDone=(mo,o)=>o==="s1"?mo.status!=="OPEN"||(mo.net??mo.produced??0)>=mo.qty:!!(((S.jobs[mo.id+"__"+o]||{}).wip||{}).done);

const $=(s,r=document)=>r.querySelector(s);
const $$=(s,r=document)=>Array.from(r.querySelectorAll(s));
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const clone=o=>JSON.parse(JSON.stringify(o));
const fmtN=n=>Math.round(n).toLocaleString("en-US");
const fmtS=n=>n>=1000?(n/1000).toFixed(n>=10000?0:1).replace(/\.0$/,"")+"k":String(Math.round(n));
const fmtK=n=>n>=100000?Math.round(n/1000)+"k":n>=10000?(n/1000).toFixed(1).replace(/\.0$/,"")+"k":fmtN(n);
/* Plant time: the board's days, shift hours, due dates and typed times are the plant's (Django's TIME_ZONE, sent as
   the page's data-tz), not the time zone this computer happens to be set to. */
const PTZ=(()=>{const z=document.querySelector(".planner")?.dataset.tz;try{new Intl.DateTimeFormat("en-US",{timeZone:z});return z}catch(e){return undefined}})();
const TZF=new Intl.DateTimeFormat("en-US",{timeZone:PTZ,hourCycle:"h23",year:"numeric",month:"numeric",day:"numeric",hour:"numeric",minute:"numeric"});
const OFFS=new Map();   // the plant's offset from UTC, by hour
function tzOff(t){const k=Math.floor(t/HOUR);let o=OFFS.get(k);
  if(o===undefined){const p={};for(const x of TZF.formatToParts(new Date(k*HOUR)))p[x.type]=+x.value;o=Date.UTC(p.year,p.month-1,p.day,p.hour%24,p.minute)-k*HOUR;OFFS.set(k,o)}return o}
/* a time as the plant's clock and calendar show it (m is 1-12) */
const P=t=>{const d=new Date(t+tzOff(t));return {y:d.getUTCFullYear(),m:d.getUTCMonth()+1,d:d.getUTCDate(),h:d.getUTCHours(),mi:d.getUTCMinutes(),dow:d.getUTCDay()}};
/* the time of a plant clock reading (a day or month past the end rolls over, as Date.UTC does) */
const wall=(y,m,d,h=0,mi=0)=>{const u=Date.UTC(y,m-1,d,h,mi);return u-tzOff(u-tzOff(u))};
const fromInput=v=>{const [dt,tm]=String(v).split("T"),[y,m,d]=dt.split("-").map(Number),[h,mi]=(tm||"0:0").split(":").map(Number);return wall(y,m,d,h||0,mi||0)};
const sod=t=>{const p=P(t);return wall(p.y,p.m,p.d)};
const addDays=(t,n)=>{const p=P(t);return wall(p.y,p.m,p.d+n,p.h,p.mi)};
const hm=s=>{const [h,m]=String(s||"0:0").split(":").map(Number);return (h||0)*60+(m||0)};
const DOW=["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
const fmtDT=t=>{const d=P(t);return `${DOW[d.dow]} ${d.m}/${d.d} ${String(d.h).padStart(2,"0")}:${String(d.mi).padStart(2,"0")}`};
const fmtD=t=>{const d=P(t);return `${d.m}/${d.d}/${String(d.y).slice(2)}`};
const fmtDur=m=>{m=Math.round(m);const h=Math.floor(m/60),mm=m%60;return h?`${h}h ${String(mm).padStart(2,"0")}m`:`${mm}m`};
const toLocalInput=t=>{const d=P(t);const p=n=>String(n).padStart(2,"0");return `${d.y}-${p(d.m)}-${p(d.d)}T${p(d.h)}:${p(d.mi)}`};
const isoDay=t=>toLocalInput(t).slice(0,10);
const lsGet=k=>{try{return JSON.parse(localStorage.getItem(k))}catch(e){return null}};
const lsSet=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}};
const jobKey=(moId,op)=>`${moId}__${op}`;

/* ---------- server ---------- */
function csrf(){const m=document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);return m?decodeURIComponent(m[1]):""}
async function api(path,body,isForm){
  try{
    const r=await fetch(path,body===undefined?{credentials:"same-origin",cache:"no-store"}:{method:"POST",credentials:"same-origin",
      headers:isForm?{"X-CSRFToken":csrf()}:{"Content-Type":"application/json","X-CSRFToken":csrf()},
      body:isForm?body:JSON.stringify(S.bv&&path.startsWith("/api/scheduler/")&&path!=="/api/scheduler/config"?{bv:S.bv,...body}:body)});
    const j=await r.json();
    if(j.login){S.me=null;S.editLocked=true;renderWho();openLogin(j.error);return j}
    if(j.stale){toast(j.error);closeDialog();await load(true);return j}   /* someone else changed the board first */
    if(!j.ok&&j.error)toast(j.error);
    setSync(true);return j;
  }catch(e){setSync(false);toast("The server is not answering. Check the network and try again.");return {ok:false}}
}

/* ---------- state ---------- */
/* The Schedule Board viewer (/scheduler/viewer/, a TV or a locked kiosk): the same board, to look at only. It keeps to now by itself */
const VIEW=!!document.querySelector(".planner.view");
const S={cfg:null,modes:{},mos:{},pending:[],jobs:{},res:{},byM:{},work:{},catalog:{},v:null,loaded:false,
  view:Object.assign({scale:"week",anchor:Date.now(),q:"",show:(lsGet("plp.view")||{}).showDone===false?"off":"all"},VIEW?{scale:new URLSearchParams(location.search).get("scale")==="day"?"day":"week"}:lsGet("plp.view")||{})};
let LAST=null;
async function load(force){
  const {a,b}=viewWindow();
  const j=await api(`/api/scheduler/state?from=${a}&to=${b}`);
  if(!j.ok)return;
  S.me=j.me;S.editLocked=VIEW||j.editLocked;renderWho();
  if(!saveTimer&&!CFG_SAVING){S.cfg=j.cfg;S.cfgSig=j.cfgSig}   /* (an edit on Lines & Shifts not saved yet stays) */
  S.modes=j.modes;S.mos={};j.mos.forEach(m=>S.mos[m.id]=m);S.jobs=j.jobs;S.res=j.res;S.byM=j.byM;S.work=j.work;S.hist=j.hist||[];S.closed=j.closed||[];S.onHold=j.onHold||[];S.bv=j.bv||null;S.conflicts=j.conflicts||{items:[],counts:{}};S.tooling=j.tooling||{sets:{},needs:{},kinds:[]};S.shiftOn=j.shiftOn||[];S.stageTags=j.stageTags||{};S.labor=j.labor||{on:false,lines:{},days:{}};S.catalog=j.catalog;S.v=j.v;S.loaded=true;S.pending=j.pending||[];
  LAST={res:S.res,byM:S.byM};
  requestRender(force);showPending();
}
/* Pending MOs whose real MO came in from S2K: the server finds the matches, this asks whether to merge */
let PEND_SEEN="";
function showPending(force){
  if(VIEW)return;
  const sig=S.pending.map(p=>p.id+":"+p.mos.map(m=>m.id).join(",")).join(";");
  if(!S.pending.length){if($("#pdlg"))closeDialog();return}
  if(!force&&(sig===PEND_SEEN||$("#layer").firstChild))return;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="pdt" id="pdlg" style="width:min(620px,100%)">
    <div class="hd"><h2 id="pdt">New MOs from S2K for your Pending MOs</h2><button type="button" class="btn ghost" id="px" aria-label="Close">✕</button></div>
    <p class="small" style="margin:0">Review each one. <b>Merge</b> moves the Pending MO's count, runs and place on the board to the S2K MO, and removes the Pending MO.</p>
    ${S.pending.map(p=>`<div class="card stack" style="padding:10px"><b>Pending MO ${esc(p.number)} · ${esc(p.part)} × ${fmtN(p.qty)}${p.made?` · ${fmtN(p.made)} made so far`:""}</b>
      ${p.mos.map(m=>`<div class="fieldrow" style="align-items:center"><span class="grow">MO <b class="mono">${esc(m.number)}</b> · ${esc(m.part)} × ${fmtN(m.qty)}${m.due?` · due ${esc(m.due)}`:""}</span>
        <button class="btn ghost" data-pskip="${p.id}:${m.id}">Not this one</button><button class="btn primary" data-pmerge="${p.id}:${m.id}">Merge</button></div>`).join("")}</div>`).join("")}
    <div class="foot"><span style="flex:1"></span><button type="button" class="btn" id="plater">Later</button></div></div></div>`;
  const later=()=>{PEND_SEEN=sig;closeDialog()};
  $("#px").onclick=later;$("#plater").onclick=later;
  $("#pdlg").onclick=async e=>{const b=e.target.closest("[data-pmerge],[data-pskip]");if(!b)return;
    const merge=!!b.dataset.pmerge,[id,mo]=(b.dataset.pmerge||b.dataset.pskip).split(":").map(Number);
    if(merge&&!b.dataset.sure){b.dataset.sure="1";b.textContent="Click again to merge";return}
    b.disabled=true;const j=await guard(api("/api/scheduler/mo/pending",{do:merge?"merge":"skip",id,mo}));
    if(j.ok){toast(j.msg);closeDialog();PEND_SEEN="";await load(true)}else{b.disabled=false;if(j.login)openLogin(j.error,"schedule.edit")}}}
let pollT=null;
function poll(){clearTimeout(pollT);pollT=setTimeout(async()=>{
  if(!document.hidden&&!$("#layer").firstChild&&!saveTimer&&!DRAG&&!PICK){const j=await api(`/api/scheduler/state?from=0&to=0`);if(j.ok&&j.v!==S.v)await load()}
  poll()},8000)}
function setSync(ok){const d=$("#syncdot"),t=$("#synctext");if(!d)return;d.className="dot "+(ok?"live":"local");t.textContent=ok?(S.saving?"Saving…":"Shared plan · live"):"Server not answering"}
async function guard(p){S.saving=true;setSync(true);const r=await p;S.saving=false;setSync(r.ok!==false);return r}
let saveTimer=null,CFG_SAVING=false;
/* one save at a time; an edit made while one is under way is kept and saved next, not replaced by the answer */
function saveCfg(){clearTimeout(saveTimer);saveTimer=setTimeout(async()=>{
  if(CFG_SAVING){saveCfg();return}
  saveTimer=null;CFG_SAVING=true;
  const r=await guard(api("/api/scheduler/config",Object.assign({},S.cfg,{cfgSig:S.cfgSig})));CFG_SAVING=false;
  if(r.ok&&r.cfgSig)S.cfgSig=r.cfgSig;
  if(!saveTimer)await load()},600)}
async function putJob(j){const r=await guard(api("/api/scheduler/job",j));await load();return r}
async function delJob(key,cascade){const r=await guard(api("/api/scheduler/job/delete",{key,cascade:!!cascade}));await load();return r}
async function putMO(mo){const r=await guard(api("/api/scheduler/mo",mo));await load();return r}
async function delMO(id){await guard(api("/api/scheduler/mo/delete",{id}));await load()}

/* ---------- shift lead login (changes to the plan need a shift lead PIN) ---------- */
function renderWho(){
  const box=$("#who");if(!box)return;
  box.innerHTML=S.me&&S.me.lead?($(".suiteuser")?`<span class="muted small">Editing</span>`:`<span class="muted small">Editing as <b style="color:var(--fg)">${esc(S.me.name)}</b></span><button class="btn sm ghost" id="logoutBtn">Log out</button>`)
    :S.editLocked?`<span class="muted small">View only</span><button class="btn sm primary" id="loginBtn">Log in to edit</button>`:"";
  const li=$("#loginBtn"),lo=$("#logoutBtn");
  if(li)li.onclick=()=>openLogin();
  if(lo)lo.onclick=async()=>{await api("/api/hmi/logout",{});await load(true);toast("Logged out.")};
}
let AFTER_LOGIN=null;   // what to open again once logged in (a dialog with the choices made in it)
function openLogin(msg,perm,after){
  if(after)AFTER_LOGIN=after;
  if($("#pinIn"))return;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" role="dialog" aria-modal="true" aria-labelledby="lgt" id="lgform" style="width:min(380px,100%)">
    <div class="hd"><h2 id="lgt">Shift lead PIN</h2><button type="button" class="btn ghost" id="lgx" aria-label="Close">✕</button></div>
    <p class="muted small" style="margin:0">${esc(msg||"Changing the schedule needs a shift lead PIN. It's the same PIN used on the Operator Kiosk.")}</p>
    <label class="small muted" style="display:flex;flex-direction:column;gap:4px">PIN<input type="password" id="pinIn" autocomplete="off" inputmode="numeric"></label>
    <div class="note bad" id="lgerr" hidden></div>
    <div class="foot"><button type="button" class="btn" id="lgc">Cancel</button><button class="btn primary">Log in</button></div></form></div>`;
  const close=()=>closeDialog();$("#lgx").onclick=$("#lgc").onclick=()=>{AFTER_LOGIN=null;close()};
  $("#lgform").onsubmit=async e=>{e.preventDefault();
    const r=await fetch("/api/hmi/login",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRFToken":csrf()},body:JSON.stringify({pin:$("#pinIn").value.trim(),perm:perm||"schedule.edit"})}).then(x=>x.json()).catch(()=>({ok:false,error:"The server is not answering."}));
    if(!r.ok){const er=$("#lgerr");er.textContent=r.error||"That is not a shift lead PIN.";er.hidden=false;$("#pinIn").select();return}
    const after=AFTER_LOGIN;AFTER_LOGIN=null;close();await load(true);toast(perm==="orders.close"?"Logged in. Click Close on the order again.":"Logged in. You can change the schedule now.");if(after)after()};
  $("#pinIn").focus();
}

/* ---------- render loop ---------- */
let rq=false,HELD=false;
/* A redraw waits while someone is in a field (on the board, only its search box), and happens once they leave it */
function requestRender(force){
  if(rq)return;rq=true;
  requestAnimationFrame(()=>{rq=false;
    if(DRAG){HELD=true;return}   /* never redraw the board under a block being dragged */
    const ae=document.activeElement;
    if(!force&&ae&&$("#main").contains(ae)&&/INPUT|TEXTAREA|SELECT/.test(ae.tagName)&&(currentRoute()!=="schedule"||ae.id==="q")){HELD=true;return}
    HELD=false;render();
  });
}
// (not while a mouse button or finger is down: the click that moved focus would land on a redrawn page)
let PDOWN=false;const heldRender=()=>setTimeout(()=>{if(HELD&&!PDOWN)requestRender()},0);
document.addEventListener("focusout",()=>{if(HELD)heldRender()});
document.addEventListener("pointerdown",()=>{PDOWN=true},true);
document.addEventListener("pointerup",()=>{PDOWN=false;if(HELD)heldRender()},true);
document.addEventListener("pointercancel",()=>{PDOWN=false},true);
const ROUTES=["schedule","lines","orders","parts","changes"];
function currentRoute(){const m=location.pathname.match(/^\/scheduler\/([\w-]+)\/?$/),h=location.hash.replace("#","");const r=(m&&m[1])||h;return ROUTES.includes(r)?r:"schedule"}
function routePath(r){return r==="schedule"?"/scheduler/":`/scheduler/${r}/`}
// each page has its own address (/scheduler/orders/); old #orders links still work and are moved to it
function fixHash(){const h=location.hash.replace("#","");if(ROUTES.includes(h))history.replaceState(history.state,"",routePath(h)+location.search)}
fixHash();
document.addEventListener("click",e=>{
  const a=e.target.closest&&e.target.closest("a[href]");if(!a||e.defaultPrevented||e.button||e.metaKey||e.ctrlKey||e.shiftKey||a.target)return;
  const u=new URL(a.href,location.href);if(u.origin!==location.origin)return;
  const m=u.pathname.match(/^\/scheduler\/(?:([\w-]+)\/)?$/),h=u.hash.replace("#","");
  let r=null;if(m&&(!m[1]||ROUTES.includes(m[1])))r=m[1]||(ROUTES.includes(h)&&u.pathname===location.pathname?h:"schedule");
  else if(u.pathname===location.pathname&&ROUTES.includes(h))r=h;
  if(!r)return;
  e.preventDefault();if(r!==currentRoute()||location.hash){history.pushState(null,"",routePath(r));closeDialog();render()}
});
window.addEventListener("popstate",()=>{closeDialog();render()});
function render(){
  const r=currentRoute();
  $$("nav.tabs a").forEach(a=>a.setAttribute("aria-current",a.dataset.r===r?"page":"false"));
  if(!S.loaded){$("#main").innerHTML=`<div class="empty"><b>Loading the plan…</b></div>`;return}
  ({schedule:renderSchedule,lines:renderLines,orders:renderOrders,parts:renderParts,changes:renderChanges})[r]();
}
/* the screw and helix sets an order's filter names (the server reads them from the 3D library: scheduler/tooling.py) */
const toolLine=mo=>{const n=((S.tooling||{}).needs||{})[mo.id];if(!n)return "";
  const t=(S.tooling.kinds||[]).filter(k=>n[k.key]).map(k=>`${k.name} ${n[k.key]}`).join(" · ");return t?"\nTooling: "+t:""};
/* Lines & Shifts › Tooling sets: how many of each set there are (blank = not limited) */
function toolingSection(c){
  const T=S.tooling||{sets:{},kinds:[]},have=c.toolSets||{};
  const rows=(T.kinds||[]).flatMap(k=>((T.sets||{})[k.key]||[]).map(x=>`<tr><td>${esc(k.name)} set</td><td class="mono">${esc(x.name)}</td><td class="n">${x.filters}</td>
    <td class="n"><input type="number" min="0" max="99" step="1" data-tool="${esc(k.key)}" data-set="${esc(x.name)}" value="${esc((have[k.key]||{})[x.name]??"")}" placeholder="not limited" style="width:140px" aria-label="How many ${esc(k.name)} sets ${esc(x.name)} there are" ${S.editLocked?"disabled":""}></td></tr>`)).join("");
  return `<div class="page-head"><div><h3>Tooling sets</h3><p class="sub">How many of each screw set and helix set the plant has. When more Stage 1 runs need a set at the same time than there are, those runs turn red on the board and show in the conflict list. Nothing is blocked. Leave a count blank for a set that isn't limited. Which set a filter needs is the Screw # and Helix # on its information sheet (Quality › Filter catalog).</p></div></div>
  ${rows?`<div class="tablewrap" style="margin-bottom:22px;max-width:560px"><table><thead><tr><th>Kind</th><th>Set</th><th class="n">Filters that use it</th><th class="n">Sets on hand</th></tr></thead><tbody>${rows}</tbody></table></div>`
    :`<p class="small muted" style="margin:0 0 22px">No filter in the 3D library has a Screw # or Helix # on its information sheet yet, so there is nothing to count.</p>`}`;
}
/* a run's issues, each with the level the server gave it (scheduler/conflicts.py) */
const issueLines=r=>(r.issues||[]).map(x=>`\n${x.level==="info"?"ⓘ":"⚠"} ${x.levelName}: ${x.text}`).join("");
const issueNotes=r=>(r.issues||[]).map(x=>`<div class="note lv-${esc(x.level)}"><b>${esc(x.levelName)}:</b> ${esc(x.text)}</div>`).join("");
/* Scheduler › Changes: who moved what, from where to where (the server writes the sentences) */
let CH_Q="";
async function renderChanges(){
  $("#main").innerHTML=`<div class="row" style="align-items:center;gap:10px;margin-bottom:4px"><h2 style="margin:0">Schedule changes</h2><span class="spacer"></span>
    <label class="small" for="chq">MO or part</label> <input type="search" id="chq" value="${esc(CH_Q)}" placeholder="All" style="width:160px"></div>
    <p class="small muted" style="margin:6px 0 10px">Every change to a run's line, start or split, newest first: from the board, Suggest order, and the kiosk when an MO is run on another line.</p>
    <div id="chlist"><div class="empty"><b>Loading…</b></div></div>`;
  $("#chq").onchange=e=>{CH_Q=e.target.value.trim();renderChanges()};
  const j=await api("/api/scheduler/changes?limit=300&mo="+encodeURIComponent(CH_Q));
  if(!j.ok||!$("#chlist"))return;
  $("#chlist").innerHTML=j.changes.length?`<div class="tablewrap"><table><thead><tr><th>When</th><th>Who</th><th>MO</th><th>Part</th><th>Stage</th><th>What changed</th><th>Why</th></tr></thead><tbody>${
    j.changes.map(c=>`<tr><td class="mono">${esc(fmtDT(c.t))}</td><td>${esc(c.by)}</td><td class="mono">${esc(c.mo)}</td><td>${esc(c.item)}</td><td>${esc(c.stage)}</td><td>${esc(c.text)}</td><td>${esc(c.why)}</td></tr>`).join("")
  }</tbody></table></div>`:`<div class="empty"><b>No schedule changes${CH_Q?" for "+esc(CH_Q):" recorded yet"}.</b><br><span class="small muted">Changes are recorded from version 1.9.75 on.</span></div>`;
}
/* the conflict list: every issue on the board, errors first; a row opens its run */
function openConflicts(){
  const c=S.conflicts||{items:[]};
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="cft" style="width:min(820px,100%)">
    <div class="hd"><h2 id="cft">Conflicts on the board</h2><button type="button" class="btn ghost" id="cfx" aria-label="Close">✕</button></div>
    <p class="small" style="margin:0 0 8px">Nothing here blocks a change. An error stays red until it is fixed; a warning is a guess or a risk; information says why a run sits where it does.</p>
    ${c.items.length?`<div class="tablewrap" style="max-height:60vh;overflow:auto"><table><thead><tr><th>Level</th><th>MO</th><th>Part</th><th>Line</th><th>Starts</th><th>What</th></tr></thead><tbody>${
      c.items.map((x,i)=>`<tr class="cfrow" data-cf="${i}" tabindex="0"><td><span class="lvtag lv-${esc(x.level)}">${esc(x.levelName)}</span></td><td class="mono">${esc(x.mo)}</td><td>${esc(x.part)}</td><td>${esc(x.line)}</td><td class="mono">${esc(fmtDT(x.start))}</td><td>${esc(x.text)}</td></tr>`).join("")
    }</tbody></table></div>`:`<div class="empty"><b>No conflicts.</b></div>`}</div></div>`;
  $("#cfx").onclick=closeDialog;$("#scrim").onclick=e=>{if(e.target.id==="scrim")closeDialog()};
  const go=el=>{const x=c.items[+el.dataset.cf];if(!x)return;closeDialog();S.view.anchor=x.start;HL=String(x.mo);saveView();load(true).then(()=>setTimeout(focusHL,60))};
  $$(".cfrow").forEach(el=>{el.onclick=()=>go(el);el.onkeydown=e=>{if(e.key==="Enter")go(el)}});
  $("#cfx").focus();
}
window.addEventListener("hashchange",()=>{fixHash();closeDialog();render()});
/* machine rows share the board's height, so a few lines don't leave the bottom of the board empty (52–120 px a row) */
function fitRows(){const gw=$(".gwrap");if(!gw)return;
  const rows=gw.querySelectorAll(".g-row:not(.group)").length;if(!rows)return;
  const fixed=(gw.querySelector(".g-head")?.offsetHeight||46)+[...gw.querySelectorAll(".g-row.group")].reduce((t,r)=>t+r.offsetHeight,0)+2;
  const room=Math.max(320,innerHeight-gw.getBoundingClientRect().top-24)-fixed;
  gw.style.setProperty("--trackh",Math.max(76,Math.min(VIEW?240:120,Math.floor(room/rows)-1))+"px")}
let resizeT;window.addEventListener("resize",()=>{clearTimeout(resizeT);resizeT=setTimeout(()=>{if($(".gwrap")&&!$("#layer").firstChild)render()},250)});
/* the block on the line is what shows while a bar is dragged, not the browser's own picture of the whole bar */
const DRAG_IMG=new Image();DRAG_IMG.src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
const endDrag=()=>{if(DRAG&&DRAG.frame)cancelAnimationFrame(DRAG.frame);DRAG=null;if(HELD)heldRender();$$(".ghost-line:not(.placed)").forEach(g=>g.remove());$$(".drop-ok,.drop-no").forEach(t=>t.classList.remove("drop-ok","drop-no"))};
document.addEventListener("dragend",endDrag);
document.addEventListener("pointerdown",()=>{if(DRAG)endDrag()});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&$("#layer").firstChild){if($("#plater"))$("#plater").click();else closeDialog()}});
let toastT;
function toast(msg,act){let t=$(".toast");if(!t){t=document.createElement("div");t.className="toast";t.setAttribute("role","status");$(".planner").appendChild(t)}t.textContent=msg;clearTimeout(toastT);
  if(act){const b=document.createElement("button");b.type="button";b.className="btn sm";b.textContent=act.text;b.style.marginLeft="10px";b.onclick=()=>{t.remove();act.go()};t.append(b)}
  toastT=setTimeout(()=>t.remove(),act?15000:4200)}
function saveView(){if(VIEW)return;lsSet("plp.view",{scale:S.view.scale,anchor:S.view.anchor,show:S.view.show,by:S.view.by,lateOff:!!S.view.lateOff})}

/* ---------- schedule page ---------- */
const SCALES={
  day:{px:64,start:t=>sod(t),end:s=>addDays(s,1),step:1,snap:15*MIN},
  week:{px:9,start:t=>{const s=sod(t),d=P(s).dow;return addDays(s,-((d+6)%7))},end:s=>addDays(s,7),step:7,snap:30*MIN},
  month:{px:2,start:t=>{const d=P(t);return wall(d.y,d.m,1)},end:s=>{const d=P(s);return wall(d.y,d.m+1,1)},step:"m",snap:2*HOUR}};
/* The board scrolls on forever: it holds the page in view (a day, week or month, which fills the screen) and BUF more
   on each side; scrolling near an end loads the board again around where you are. S.view.anchor is the time at the
   board's left edge. */
// Day view holds just the day picked (‹ › and the date move a day at a time); week and month scroll on
const BUF={day:0,week:2,month:2};
function addPages(s,n){const sc=SCALES[S.view.scale];if(sc.step==="m"){const d=P(s);return wall(d.y,d.m+n,1)}return addDays(s,n*sc.step)}
function viewWindow(){const sc=SCALES[S.view.scale],a0=sc.start(S.view.anchor),b0=sc.end(a0),n=BUF[S.view.scale];return {sc,a0,b0,a:addPages(a0,-n),b:addPages(a0,n+1)}}
/* Hours no shift covers (e.g. midnight to 6 am) are left off the board: every day shows only the hours from the
   earliest shift start to the latest shift end of all the plant's shifts (also a shift no line is crewed for yet,
   so a planner sees the whole working day). A shift past midnight shows whole days. */
/* A shift as worked on the day starting at d: its seasonal variant (Planning › Plant Calendar) when one covers the day. */
function shiftOn(sh,d){const iso=isoDay(d);for(const v of sh.variants||[])if(v.from<=iso&&iso<=v.to)return {...sh,start:v.start,end:v.end,days:v.days,breaks:v.breaks,variant:v.name||"Seasonal variant"};return sh}
/* Each shift's stretch of every day in view, shaded on the board: 1st shift lightest, 2nd darker, 3rd darker still. */
function shiftBands(a,b){
  const sh=S.cfg.shifts.filter(s=>(s.days||[]).length).slice().sort((x,y)=>hm(x.start)-hm(y.start));
  const out=[];
  for(let d=addDays(a,-1);d<b;d=addDays(d,1)){const dow=P(d).dow;
    sh.forEach((s0_,i)=>{const s=shiftOn(s0_,d);if(!(s.days||[]).includes(dow))return;const s0=hm(s.start),L=(hm(s.end)-s0+1440)%1440||1440;
      const st=d+s0*MIN,en=st+L*MIN;if(en>a&&st<b)out.push({s:Math.max(st,a),e:Math.min(en,b),n:i+1,name:s.name})})}
  return out;
}
function bandHtml(bands,a,px){return bands.map(x=>`<div class="sband n${Math.min(x.n,3)}" style="left:${X(x.s,a,px)}px;width:${Math.max(0,X(x.e,a,px)-X(x.s,a,px))}px" title="${esc(x.name)}"></div>`).join("")}
let TMAP=null;   // time <-> board position for the view on screen
/* A day no line works (a weekend or holiday with no shift crewed, and nothing scheduled) shrinks to a thin strip,
   so the board is mostly production time. Its hours still map onto the strip, so nothing on it is lost. */
const CLOSED_W={week:30,month:8};
/* The stretches of a day some shift covers (an overnight shift's end included), plus any crewed or scheduled time
   outside them: the board shows only these, so a night with no shift doesn't take up room. */
function daySegs(d){
  const out=[],e0=addDays(d,1),clip=(x,y)=>{x=Math.max(x,d);y=Math.min(y,e0);if(y>x)out.push([x,y])};
  for(const sh0 of S.cfg.shifts||[])for(const k of [-1,0]){const day=addDays(d,k),sh=shiftOn(sh0,day),days=sh.days||[];if(!days.includes(P(day).dow))continue;
    const s0=hm(sh.start),L=(hm(sh.end)-s0+1440)%1440||1440;clip(day+s0*MIN,day+(s0+L)*MIN)}
  for(const segs of Object.values(S.work||{}))for(const [x,y] of segs)clip(x,y);
  for(const r of Object.values(S.res||{}))if(r&&r.end>d&&r.start<e0)for(const [x,y] of (r.runSegs&&r.runSegs.length?r.runSegs:[[r.start,r.end]]))clip(x,y);
  out.sort((x,y)=>x[0]-y[0]);const m=[];
  for(const g of out){const l=m[m.length-1];if(l&&g[0]<=l[1]+MIN)l[1]=Math.max(l[1],g[1]);else m.push([g[0],g[1]])}
  return m;
}
function makeMap(a,b,px){
  const days=[];let off=0;
  const cw=CLOSED_W[S.view.scale];const all=[];for(let d=a;d<b;d=addDays(d,1))all.push([d,daySegs(d)]);
  const any=all.some(([,g])=>g.length);
  for(const [d,g] of all){
    const closed=!!(cw&&any&&!g.length),segs=[];let w=0;
    if(closed){segs.push({s:d,e:addDays(d,1),off,w:cw});w=cw}
    else for(const [x,y] of (g.length?g:[[d,addDays(d,1)]])){const sw=(y-x)/HOUR*px;segs.push({s:x,e:y,off:off+w,w:sw});w+=sw}
    days.push({d,s:segs[0].s,e:segs[segs.length-1].e,off,w,closed,segs});off+=w}
  return {a,b,px,days,W:off,
    x(t){if(t<=a)return 0;if(t>=b)return off;let k=days.length-1;while(k>0&&t<days[k].d)k--;const D=days[k];
      for(const g of D.segs){if(t<=g.e)return g.off+(Math.max(t,g.s)-g.s)/(g.e-g.s)*g.w}return D.off+D.w},
    t(x){let k=days.length-1;while(k>0&&x<days[k].off)k--;const D=days[k];let g=D.segs[0];
      for(const q of D.segs)if(x>=q.off)g=q;return Math.min(g.e,g.s+Math.max(0,x-g.off)/g.w*(g.e-g.s))}};
}
/* the hours shown on a day, as text ("07:00 – 24:00", two stretches joined by ·) */
const segLabel=D=>D.segs.map(g=>{const f=t=>{const x=P(t),h=t===addDays(D.d,1)?24:x.h;return String(h).padStart(2,"0")+":"+String(x.mi).padStart(2,"0")};return f(g.s)+"–"+f(g.e)}).join(" · ");
const dayClosed=t=>!!(TMAP&&TMAP.days.find(D=>D.d===t)?.closed);
const X=(t,a,px)=>TMAP&&TMAP.a===a&&TMAP.px===px?TMAP.x(t):(t-a)/HOUR*px;
function dayHours(D){const out=[];for(const g of D.segs)for(let t=Math.floor(g.s/HOUR)*HOUR;t<g.e;t+=HOUR)out.push([Math.max(t,g.s),Math.min(t+HOUR,g.e)]);return out}
function buckets(a,b){const out=[];if(S.view.scale==="day"){if(TMAP)for(const D of TMAP.days)out.push(...dayHours(D));else for(let t=a;t<b;t+=HOUR)out.push([t,t+HOUR])}else{for(let t=a;t<b;t=addDays(t,1))out.push([t,addDays(t,1)])}return out}
/* the dates on screen, as the heading */
/* " · Today" / Tomorrow / Yesterday beside the day being looked at */
function dayTag(t){const n=Math.round((sod(t)-sod(Date.now()))/864e5);return n===0?" · Today":n===1?" · Tomorrow":n===-1?" · Yesterday":""}
function visibleLabel(t0,t1){
  const d0=new Date(t0),d1=new Date(Math.max(t0,t1-1)),p0=P(t0),p1=P(Math.max(t0,t1-1)),y=p1.y;
  if(sod(t0)===sod(t1-1))return d0.toLocaleDateString("en-US",{weekday:"long",month:"short",day:"numeric",year:"numeric",timeZone:PTZ});
  if(S.view.scale==="month"&&p0.d===1&&addDays(sod(t1-1),1)===wall(p1.y,p1.m+1,1)&&p0.m===p1.m)
    return `${d0.toLocaleString("en-US",{month:"long",timeZone:PTZ})} ${y}`;
  const f=d=>d.toLocaleDateString("en-US",{month:"short",day:"numeric",timeZone:PTZ});
  return `${f(d0)} – ${f(d1)}, ${y}`;
}
function rangeLabel(a,b){
  const d=new Date(a),mon=d.toLocaleString("en-US",{month:"long",timeZone:PTZ});
  if(S.view.scale==="day")return d.toLocaleDateString("en-US",{weekday:"long",month:"short",day:"numeric",year:"numeric",timeZone:PTZ})+dayTag(a);
  if(S.view.scale==="month")return `${mon} ${P(a).y}`;
  const e=new Date(addDays(b,-1));return `${d.toLocaleDateString("en-US",{month:"short",day:"numeric",timeZone:PTZ})} – ${e.toLocaleDateString("en-US",{month:"short",day:"numeric",year:"numeric",timeZone:PTZ})}`;
}
const machineById=id=>S.cfg.machines.find(m=>m.id===id);
function qtyIn(r,a,b){const tot=r.runSegs.reduce((s,[x,y])=>s+(y-x),0);if(!tot)return 0;let ov=0;for(const [x,y] of r.runSegs){const o=Math.min(y,b)-Math.max(x,a);if(o>0)ov+=o}return r.qty*ov/tot}
/* time saved (+) or lost (−) against the plan's speed */
function paceTxt(min){min=Math.round(min||0);return min>=0?`${fmtDur(min)} saved`:`${fmtDur(-min)} lost`}
function paceBadge(min){min=Math.round(min||0);if(Math.abs(min)<1)return "";return `<span class="pace ${min>=0?"ahead":"behind"}" title="${esc(paceTxt(min))} against the planned speed">${min>=0?"+":"−"}${fmtDur(Math.abs(min))}</span>`}
function paceLines(p){if(!p)return "";const pct=Math.round((p.eff/p.planEff-1)*100);
  return `\nRunning ${pct>=0?pct+"% faster":(-pct)+"% slower"} than planned (${fmtN(Math.round(p.eff))}/hr against ${fmtN(Math.round(p.planEff))}/hr over ${fmtDur(p.workMin)} of run time)\n${paceTxt(p.savedMin)} so far · with ${p.share}% of the run behind it, the rest is planned at ${fmtN(Math.round(p.planAt))}/hr, so it finishes ${p.finishMin>=0?fmtDur(p.finishMin)+" sooner":fmtDur(-p.finishMin)+" later"}`}
/* a filter as the plant goes by it: MG4128, with its AQ number small after it (the server names it: scheduler/views.py part_names) */
const partHtml=x=>`${esc(x.no||x.part)}${x.aq?` <small class="aq">(${esc(x.aq)})</small>`:""}`;
const partTxt=x=>`${x.no||x.part}${x.aq?` (${x.aq})`:""}`;
function resultsFor(mid){return (S.byM[mid]||[]).map(k=>S.res[k]).filter(Boolean)}
function renderSchedule(){
  const main=$("#main");
  const vTop=$(".gwrap")?$(".gwrap").scrollTop:0;
  const railScroll=$(".rail-list")?$(".rail-list").scrollTop:0;
  const {sc,a0,b0,a,b}=viewWindow();let px=sc.px;
  /* week and month: one week or month fills the screen (working days stretch, the thin strips for closed days keep
     their width); the board holds more of them on each side to scroll to */
  if(S.view.scale!=="day"){const labw=parseFloat(getComputedStyle($(".planner")||document.body).getPropertyValue("--labw"))||200;
    const pm=makeMap(a0,b0,px);
    const avail=(main.clientWidth||1200)-(($(".rail")?.offsetWidth)||300)-labw-80,fixed=pm.days.filter(D=>D.closed).reduce((s,D)=>s+D.w,0);
    if(pm.W-fixed>0&&avail>pm.W)px=px*(avail-fixed)/(pm.W-fixed)}
  TMAP=makeMap(a,b,px);
  const W=Math.round(X(b,a,px));
  const mos=Object.values(S.mos);
  const late=new Set(),waiting=new Set();let scheduled=0;
  for(const mo of mos){const ops=STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]&&!stageDone(mo,o));const rs=ops.map(o=>S.res[jobKey(mo.id,o)]).filter(Boolean);
    if(rs.length===ops.length&&ops.length)scheduled++;if(rs.some(r=>r.late))late.add(mo.id);if(rs.some(r=>r.waiting))waiting.add(mo.id)}
  const unsched=mos.length-scheduled;
  /* a KPI chip clicked: which orders it means (the rail shows only them, the board dims the rest) */
  const pick=FILTER==="unsched"?(mo=>{const ops=STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]&&!stageDone(mo,o));return ops.some(o=>!S.res[jobKey(mo.id,o)])})
    :FILTER==="late"?(mo=>late.has(mo.id)):FILTER==="waiting"?(mo=>waiting.has(mo.id))
    :FILTER==="passed"?(mo=>Object.values(S.res).some(r=>r.moId===mo.id&&r.passed))
    :FILTER==="behind"?(mo=>Object.values(S.res).some(r=>r.moId===mo.id&&r.pace&&r.pace.savedMin<0)):null;
  let axis="";const now=Date.now();
  if(S.view.scale==="day"){for(const D of TMAP.days){if(D.closed)continue;dayHours(D).forEach(([t,e],i)=>{const d=P(t),h=d.h,td=sod(now)===D.d;
    axis+=`<div class="tick ${i===0?"major dstart":h%6===0?"major":""} ${td&&i===0?"today":""}" style="left:${X(t,a,px)}px;width:${X(e,a,px)-X(t,a,px)}px">${i===0?`<span class="dlab">${DOW[d.dow]} ${d.m}/${d.d}</span>`:""}<span class="big">${String(h).padStart(2,"0")}:${String(d.mi).padStart(2,"0")}</span></div>`})}}
  else{for(let t=a;t<b;t=addDays(t,1)){const d=P(t),w=X(addDays(t,1),a,px)-X(t,a,px),we=d.dow===0||d.dow===6,td=sod(now)===t;
    if(dayClosed(t)){axis+=`<div class="tick closed ${td?"today":""}" style="left:${X(t,a,px)}px;width:${w}px" title="${DOW[d.dow]} ${d.m}/${d.d}: no shift on any line"><span class="big">${S.view.scale==="week"?DOW[d.dow].slice(0,2):""}</span>${S.view.scale==="week"?d.d:""}</div>`;continue}
    const sp=(S.labor.days||{})[isoDay(t)],spT=sp?` title="${sp==="WORK"?"Extra work day":sp==="HOLIDAY"?"Plant closed":sp==="NOPROD"?"No production":"Day off"} on the plant calendar (Schedule)"`:"",spL=sp==="HOLIDAY"?"Closed":sp==="OFF"?"Off":sp==="NOPROD"?"No prod.":sp==="WORK"?"Work day":"";
    axis+=S.view.scale==="week"?`<div class="tick major ${we?"wkend":""} ${td?"today":""} ${sp&&sp!=="WORK"?"hol":""}" style="left:${X(t,a,px)}px;width:${w}px"${spT}><span class="big">${DOW[d.dow]} ${d.m}/${d.d}</span>${spL||segLabel(TMAP.days.find(D=>D.d===t))}</div>`
      :`<div class="tick ${d.dow===1?"major":""} ${we?"wkend":""} ${td?"today":""} ${sp&&sp!=="WORK"?"hol":""}" style="left:${X(t,a,px)}px;width:${w}px"${spT}><span class="big">${d.d}</span>${sp==="HOLIDAY"?"H":DOW[d.dow][0]}</div>`}}
  const bk=buckets(a,b);
  const closedHtml=TMAP.days.filter(D=>D.closed).map(D=>`<div class="closedday" style="left:${D.off}px;width:${D.w}px"></div>`).join("")
    +TMAP.days.filter(D=>!D.closed).flatMap(D=>D.segs.slice(1).map(g=>`<div class="segcut" style="left:${g.off}px" title="Hours with no shift left out"></div>`)).join("");
  const bands=bandHtml(shiftBands(a,b),a,px)+closedHtml;
  const nowX=(now>=a&&now<b)?`<div class="nowline" style="left:${X(now,a,px)}px"></div>`:"";
  let rows="";
  for(const st of STAGE_ORDER){
    const ms=S.cfg.machines.filter(m=>m.stage===st);if(!ms.length)continue;
    const all=ms.flatMap(m=>resultsFor(m.id));
    const gTot=all.reduce((s,r)=>s+qtyIn(r,a0,b0),0);
    const gcells=bk.map(([x,y])=>{const q=all.reduce((s,r)=>s+qtyIn(r,x,y),0),cw=X(y,a,px)-X(x,a,px);if(cw<20||!q&&x>now)return "";
      return `<div class="qcell has" data-st="${st}" data-x="${x}" data-y="${y}" data-q="${Math.round(q)}" style="left:${X(x,a,px)}px;width:${cw}px" title="${fmtN(Math.round(q))} pcs ${S.view.scale==="day"?"this hour":"on "+fmtD(x)}">${q?cw<60?fmtS(q):fmtK(q):""}</div>`}).join("");
    rows+=`<div class="g-row group"><div class="g-lab"><span class="nm"><span class="swatch" style="background:var(--${st==="s1"?"st1":st})"></span>${esc(STAGES[st].name)}</span><span class="tot" data-stage="${st}">${fmtN(Math.round(gTot))} pcs</span></div><div class="g-track" style="width:${W}px">${bands}${gcells}</div></div>`;
    for(const m of ms){
      const rs=resultsFor(m.id);
      const work=S.work[m.id]||[];let off="",cur=a;
      /* week and month leave out breaks too short to see (lunch, start-up); the day view shows them all */
      const minGap={day:0,week:45*MIN,month:3*HOUR}[S.view.scale]||0;
      for(const [s,e] of work){if(s>cur&&(s-cur>=minGap||cur===a))off+=`<div class="off" style="left:${X(cur,a,px)}px;width:${X(s,a,px)-X(cur,a,px)}px"></div>`;cur=e}
      if(cur<b)off+=`<div class="off" style="left:${X(cur,a,px)}px;width:${X(b,a,px)-X(cur,a,px)}px"></div>`;
      const grid=S.view.scale==="day"?"":bk.map(([x])=>`<div class="gridline" style="left:${X(x,a,px)}px"></div>`).join("");
      const bars=rs.filter(r=>r.end>a&&r.start<b).map(r=>{
        const mo=S.mos[r.moId];if(!mo)return "";
        const l=X(r.start,a,px),w=r.rest?Math.max(96,X(r.end,a,px)-l):Math.max(18,X(r.end,a,px)-l),cw=r.coMin?Math.min(w,X(r.runStart,a,px)-l):0;
        const pl=r.parts>1?` · ${r.part}/${r.parts}`:"",sp=r.parts>1&&r.part===1?r.split:null;
        const spTxt=sp?(sp.mode==="qty"?`Part 1 stops after ${fmtN(sp.qty)}`:sp.mode==="time"?`Part 1 stops at ${fmtDT(sp.at)}`:"Part 1 runs until the operator ends the MO"):"";
        const tip=`${partTxt(mo)} · MO ${mo.mo}${pl} · ${r.rest?"the rest once the operator ends part 1":fmtN(r.qty)+" pcs"}${r.running?" · RUNNING at the kiosk now":""}${paceLines(r.pace)}${spTxt?"\n"+spTxt:""}\n${fmtDT(r.start)} → ${fmtDT(r.end)}${r.coMin?`\n${r.inkjet?"Inkjet-only changeover":"Changeover"} ${fmtDur(r.coMin)}: ${fmtDT(r.start)} → ${fmtDT(r.runStart)}`:r.inkjet?"\nInkjet-only changeover (same base part): no changeover time":""}\nRunning ${fmtDT(r.runStart)} → ${fmtDT(r.end)}\n${r.basis}${r.laborCost!=null?`\nCrew wages ${fmtMoney(r.laborCost)}${r.qty?` (${fmtMoney(r.laborCost/r.qty,3)} / pc)`:""}`:""}${r.op==="s1"?toolLine(mo):""}${issueLines(r)}`;
        const canSplit=!S.editLocked&&!r.unplanned&&(r.parts<2||r.part===1);
        const dim=pick&&!pick(mo);
        return `<div class="bar ${r.op} ${r.late?"late":""} ${r.level==="error"?"err":""} ${r.waiting?"waiting":""} ${r.running?"running":""} ${r.passed?"passed":""} ${r.rest?"rest":""} ${r.parts>1?"split":""} ${dim?"dim":""} ${w<44?"narrow":""} ${HL&&String(mo.mo)===HL?"hl":""}" draggable="${S.editLocked?"false":"true"}" data-job="${esc(r.id)}" style="left:${l}px;width:${w}px" data-tip="${esc(tip)}">${cw>0?`<div class="co" style="width:${cw}px">${cw>=34?`<span><i>CO ${Math.round(r.coMin)}m</i></span>`:""}</div>`:""}<div class="run"><b>${partHtml(mo)}</b><span>${esc(mo.mo)}${pl} · ${r.rest?"rest · when part 1 ends":fmtK(r.qty)}</span></div>${r.pace&&w>=170?paceBadge(r.pace.savedMin):""}${(r.waiting||r.level)?`<span class="flag lv-${r.level||"warning"}">${r.level==="info"?"i":"!"}</span>`:""}${canSplit&&w>=40?`<button type="button" class="splitbtn" data-split="${esc(jobKey(r.moId,r.op))}" title="${r.parts>1?"Change or undo the split":"Split this run: stop at a time, when the operator ends it, or after a quantity"}" aria-label="Split ${esc(mo.mo)}">${r.parts>1?"⇄":"✂"}</button>`:""}</div>`}).join("");
      /* due dates: a marker on the line at each scheduled MO's due date (red when the run finishes after it) */
      const seenDue=new Set();
      const dues=rs.filter(r=>{const mo=S.mos[r.moId];return mo&&mo.due&&mo.due>=a&&mo.due<b&&(r.parts<2||r.part===r.parts)&&!seenDue.has(r.moId)&&seenDue.add(r.moId)})
        .map(r=>{const mo=S.mos[r.moId];return `<div class="duemark ${r.late?"late":""}" style="left:${X(mo.due,a,px)}px" title="${esc(`${mo.mo} · ${mo.part} due ${fmtD(mo.due)}${r.late?`\n⚠ This run finishes ${fmtDT(r.end)}, after the due date`:""}`)}" aria-label="${esc(mo.mo)} due ${esc(fmtD(mo.due))}"><span>${esc(mo.no||mo.part)}</span></div>`}).join("");
      /* what already ran on this line (from the kiosks), behind the plan */
      const hbars=(S.hist||[]).filter(h=>h.machineId===m.id&&h.end>a&&h.start<b).map(h=>{
        const l=X(Math.max(h.start,a),a,px),w=Math.max(3,X(Math.min(h.end,b),a,px)-l);
        const nums=h.net!=null?`Gross ${fmtN(h.gross)} · Net ${fmtN(h.net)} · Scrap ${fmtN(h.scrap)}`:`${fmtN(h.gross)} counted so far`;
        const tip=`${h.now?"Running now":"Ran"}: ${partTxt(h)} · MO ${h.mo}\n${fmtDT(h.start)} → ${h.now?"now":fmtDT(h.end)}\n${nums}${h.planMin!=null?`\nPlanned speed ${fmtDur(h.planMin)} for that many · took ${fmtDur(h.workMin)} of shift time · ${paceTxt(h.savedMin)}`:""}`;
        return `<div class="hbar ${m.stage} ${h.now?"now":""}" role="button" tabindex="0" data-ran="${esc(h.key)}" aria-label="MO ${esc(h.mo)}, ${fmtN(h.gross)} made: details" style="left:${l}px;width:${w}px" title="${esc(tip)}"><b>${partHtml(h)}</b><span>${fmtK(h.net!=null?h.net:h.gross)} · ${esc(h.mo)}</span></div>`}).join("");
      /* the time each run gained or lost, under its block: from the block's left edge, on a second line when the one before takes the room,
         and never under the plan that comes after */
      const ends=[-1e9,-1e9],plan=rs.filter(r=>!r.passed&&r.end>a&&r.start<b).map(r=>X(r.start,a,px));
      const paces=(S.hist||[]).filter(h=>h.machineId===m.id&&h.end>a&&h.start<b&&h.savedMin!=null&&Math.abs(Math.round(h.savedMin))>=1).sort((p,q)=>p.start-q.start).map(h=>{
        const from=X(Math.max(h.start,a),a,px),wide=(fmtDur(Math.abs(h.savedMin)).length+1)*6+10,stop=Math.min(W,...plan.filter(x=>x>from));
        const l=Math.max(0,Math.min(from,stop-wide-2)),lane=l>=ends[0]?0:l>=ends[1]?1:-1;
        if(lane<0)return "";   // (no room on either line: it's in the block's own note)
        ends[lane]=l+wide+2;return `<div class="hpace l${lane}" style="left:${l}px">${paceBadge(h.savedMin)}</div>`}).join("");
      const tot=rs.reduce((s,r)=>s+qtyIn(r,a0,b0),0);
      const cells="";
      const U={ppm:"PPM",mms:"mm/s",pcs:"parts/min"}[m.unit]||"PPM";
      const sp=m.stage==="s1"?`${m.mode==="fixed"||m.unit&&m.unit!=="ppm"?m.ppm+" "+U:m.mode==="new"?"New-machine PPM":"Sheet PPM"}`:`${(S.modes[m.stage]||[]).find(x=>x[0]===m.mode)?.[1].split(" (")[0]||"Fixed"}`;
      const lab=(S.labor.lines||{})[m.id];
      const crewTxt=lab?Object.values(lab.shifts).sort((x,y)=>x.n-y.n).map(c=>c.staffed?`${ordinal(c.n)} ${c.crew}`:`${ordinal(c.n)} no crew`).join(" · "):"";
      const labTip=`${m.name}\n${sp} · ${m.scrap}% scrap · ${m.downtime}% down${lab?"\nCrew: "+crewTxt:""}\n${fmtN(Math.round(tot))} pcs in view`;
      rows+=`<div class="g-row ${rs.some(r=>r.end>a&&r.start<b)?"":"idle"}"><div class="g-lab" title="${esc(labTip)}"><span class="nm">${esc(m.name)}${m.stage==="s1"&&!S.editLocked&&rs.length>2?`<button type="button" class="sugg" data-sugg="${esc(m.id)}" title="Suggest a run order that saves changeovers (nothing changes until you apply it)">⇅</button>`:""}</span><span class="ds"><span class="ltot" data-mid="${esc(m.id)}">${tot?`<b>${fmtK(Math.round(tot))}</b> pcs · `:""}</span>${esc(sp)}</span></div><div class="g-track" data-m="${esc(m.id)}" style="width:${W}px">${bands}${off}${grid}${hbars}${paces}${bars}${dues}${cells}</div></div>`;
    }
  }
  /* Orders by stage: an MO with several stages is listed once in each stage it still needs, so each section is the
     work waiting for that kind of line. A card drags (or opens) its own stage. */
  const q=S.view.q.trim().toLowerCase();
  const moList=mos.filter(mo=>(!q||`${mo.mo} ${mo.part} ${mo.aq||""} ${mo.ordered||""}`.toLowerCase().includes(q))&&(!pick||pick(mo)))
    .sort((x,y)=>(x.due||9e15)-(y.due||9e15)||String(x.mo).localeCompare(String(y.mo)));
  const card=(mo,o)=>{
    const item=mo.item,k=jobKey(mo.id,o),r=S.res[k],j=S.jobs[k];
    const s1Done=noS1(mo)||mo.status!=="OPEN"||(mo.net??mo.produced??0)>=mo.qty;
    const blocked=false,noS1Yet=o!=="s1"&&!s1Done&&!S.jobs[jobKey(mo.id,"s1")];   // a later stage can go on before Stage 1 (planned as if its parts are ready)
    const smo=stageMo(mo,o);
    /* every stage of the order, colored by where it stands (scheduler/stagetags.py): green on the board or finished, yellow not scheduled, red no MO found */
    const others=(S.stageTags[mo.id]||[]).map(t=>`<span class="chip mini stg-${esc(t.state)}" title="${esc(t.text)}" aria-label="${esc(t.text)}">${STAGES[t.st].tag}${t.state==="done"?" ✓":t.state==="missing"?" !":""}</span>`).join("");
    const dn=o!=="s1"&&stageDone(mo,o),undoable=dn&&!j.wip.started&&!S.editLocked;
    const where=dn?`<span class="on">Finished · ${fmtN(j.wip.qty)} made</span>${undoable?`<button type="button" class="btn ghost sm" data-unmade="${esc(mo.id)}" data-op="${o}" title="It was marked as already made: take that back">Take it back</button>`:""}`:r?`<span class="on">${esc(machineById(r.machineId)?.name||"")} · ${fmtDT(r.start)} → ${fmtDT(r.end).slice(4)}</span>`:noS1Yet?`<span class="muted">Not on the board yet · Stage 1 isn't either</span>`:`<span class="muted">Not on the board yet</span>`;
    return `<div class="mo ${o} ${blocked?"blocked":"grab"} ${j?"placed":""}" ${blocked?"":`draggable="true"`} data-mo="${esc(mo.id)}" data-op="${o}" tabindex="0" role="button" title="${blocked?"Schedule Stage 1 for this order first":`Drag onto a ${esc(STAGES[o].short)} line, or click to set a start time`}">
      <div class="mo-top"><span class="mo-id"><b>${partHtml(mo)}</b> <span class="mo-no">${esc(mo.mo)}</span>${mo.example?' <span class="pill">example</span>':""}${o!=="s1"&&mo.status!=="OPEN"?' <span class="pill" title="Closed at the pleater">S1 closed</span>':""}</span><span class="mo-qty">${fmtN(stageQty(mo,o))}</span></div>
      ${smo&&smo.mo!==mo.mo?`<div class="mo-meta"><span title="The S2K MO for this stage">${STAGES[o].tag} MO ${esc(smo.mo)} · ${esc(smo.part)}</span></div>`:""}
      <div class="mo-meta"><span>${item?`${esc(item.cat)}${item.pleats?` · ${item.pleats} pl`:""}`:mo.pleats?`${mo.pleats} pl`:`<span class="late">not in cost sheet</span>`}</span>${mo.due?`<span class="${late.has(mo.id)?"late":""}">Due ${fmtD(mo.due)}</span>`:""}</div>
      ${mo.produced||mo.scrapped?`<div class="mo-nums" title="Counted at the pleater: gross is every filter made, scrap what was scrapped, net the good ones"><span>Gross <b>${fmtN(mo.produced||0)}</b></span><span>Net <b>${fmtN(mo.net||0)}</b></span><span class="${mo.scrapped?"sc":""}">Scrap <b>${fmtN(mo.scrapped||0)}</b></span></div>`:""}
      ${r&&r.pace?`<div class="mo-pace ${r.pace.savedMin>=0?"ahead":"behind"}">${r.pace.eff>=r.pace.planEff?"Faster":"Slower"} than planned · ${paceTxt(r.pace.savedMin)} · finish moved ${r.pace.finishMin>=0?fmtDur(r.pace.finishMin)+" earlier":fmtDur(-r.pace.finishMin)+" later"}</div>`:""}
      ${heldRow(mo,o)}<div class="mo-where">${where}${others?`<span class="others">${others}</span>`:""}</div>
      ${!blocked&&!j&&!S.editLocked?`${PRE[k]?`<div class="mo-pre small">Split: ${fmtN(PRE[k].qty)} now · the rest ${PRE[k].rest==="hold"?"on hold":"right after"} <button type="button" class="btn ghost sm" data-unpre="${esc(k)}" aria-label="Don't split ${esc(mo.mo)}">✕</button></div>`:""}<div class="row mo-acts"><button type="button" class="btn sm plus" data-plus="${esc(mo.id)}" data-op="${o}" title="Put it on a line without dragging">＋ Schedule</button><button type="button" class="btn sm" data-pre="${esc(mo.id)}" data-op="${o}" title="Make only part of it now: set how many before you drag it onto a line">✂ Split first</button><button type="button" class="btn sm" data-made="${esc(mo.id)}" data-op="${o}" title="It ran before and doesn't need to go on the schedule">Already made</button></div>`:""}</div>`};
  const held=(mo,o)=>(S.onHold||[]).some(x=>x.moId===mo.id&&x.op===o);   // its rest isn't on the board
  /* By part: one card for the whole order, a line for each stage; it drags onto any line of a stage it still needs */
  const ops=mo=>STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]);
  const partCard=mo=>{
    const can=dragOps(mo),mine=ops(mo),smo=o=>stageMo(mo,o);
    const row=t=>{const o=t.st,k=jobKey(mo.id,o),r=S.res[k],j=S.jobs[k],done=stageDone(mo,o)||t.state==="done",has=mine.includes(o),lines=S.cfg.machines.some(m=>m.stage===o),id=esc(mo.id);
      const what=!has?`<span class="late">No MO found</span>`:done?`<span class="on">Finished</span>`:r?`<span class="on">${esc(machineById(r.machineId)?.name||"")} · ${fmtDT(r.start)} → ${fmtDT(r.end).slice(4)}</span>`
        :j?"":!lines?`<span class="muted">No ${esc(STAGES[o].short)} lines set up</span>`
        :PRE[k]?`<span>${fmtN(PRE[k].qty)} now, rest ${PRE[k].rest==="hold"?"on hold":"right after"}</span><button type="button" class="btn ghost sm" data-unpre="${esc(k)}" aria-label="Don't split ${esc(STAGES[o].name)}">✕</button>`:`<span class="muted">Not on the board</span>`;
      const acts=has&&!done&&!j&&lines&&!S.editLocked?`<span class="ps-acts"><button type="button" class="btn sm" data-plus="${id}" data-op="${o}" title="Put ${esc(STAGES[o].name)} on a line without dragging" aria-label="Schedule ${esc(STAGES[o].name)}">＋</button><button type="button" class="btn sm" data-pre="${id}" data-op="${o}" title="Split ${esc(STAGES[o].name)} first: make only part of it now" aria-label="Split ${esc(STAGES[o].name)} first">✂</button><button type="button" class="btn sm" data-made="${id}" data-op="${o}" title="${esc(STAGES[o].name)} was already made: it doesn't need to go on the schedule" aria-label="${esc(STAGES[o].name)} was already made">✓</button></span>`:"";
      return `<div class="ps ${o}" ${has&&!done&&lines?`data-stage="${o}"`:""}><span class="chip mini stg-${esc(t.state)}" title="${esc(t.text)}">${STAGES[o].tag}${t.state==="done"?" ✓":t.state==="missing"?" !":""}</span>
        <span class="ps-body">${has?`<span class="ps-no">${esc((smo(o)||{}).mo||mo.mo)} · ${fmtN(stageQty(mo,o))}</span>`:""}${what}${heldRow(mo,o)}</span>${acts}</div>`};
    const tags=S.stageTags[mo.id]||mine.map(st=>({st,state:"open",text:STAGES[st].name}));
    return `<div class="mo part ${can.length?"grab":""}" ${can.length?`draggable="true"`:""} data-mo="${esc(mo.id)}" data-ops="${can.join(",")}" title="${can.length?`Drag onto a ${esc(can.map(o=>STAGES[o].short).join(", "))} line`:"Every stage is finished"}">
      <div class="mo-top"><span class="mo-id"><b>${partHtml(mo)}</b> <span class="mo-no">${esc(mo.mo)}</span>${mo.example?' <span class="pill">example</span>':""}</span><span class="mo-qty">${fmtN(mo.qty)}</span></div>
      <div class="mo-meta"><span>${mo.item?`${esc(mo.item.cat)}${mo.item.pleats?` · ${mo.item.pleats} pl`:""}`:mo.pleats?`${mo.pleats} pl`:`<span class="late">not in cost sheet</span>`}</span>${mo.due?`<span class="${late.has(mo.id)?"late":""}">Due ${fmtD(mo.due)}</span>`:""}</div>
      ${mo.produced||mo.scrapped?`<div class="mo-nums" title="Counted at the pleater: gross is every filter made, scrap what was scrapped, net the good ones"><span>Gross <b>${fmtN(mo.produced||0)}</b></span><span>Net <b>${fmtN(mo.net||0)}</b></span><span class="${mo.scrapped?"sc":""}">Scrap <b>${fmtN(mo.scrapped||0)}</b></span></div>`:""}
      <div class="ps-list">${tags.map(row).join("")}</div></div>`};
  const byPart=()=>{
    const on=(mo,o)=>!!S.jobs[jobKey(mo.id,o)]&&!stageDone(mo,o);
    const list=moList.filter(mo=>S.view.show==="all"||(S.view.show==="on"?ops(mo).some(o=>on(mo,o)):ops(mo).some(o=>held(mo,o)||!S.jobs[jobKey(mo.id,o)]&&!stageDone(mo,o))));
    if(S.view.show==="on"){const at=mo=>Math.min(9e15,...ops(mo).map(o=>(S.res[jobKey(mo.id,o)]||{}).start||9e15));list.sort((x,y)=>at(x)-at(y))}
    return list.map(partCard).join("")||`<p class="muted small" style="padding:6px 12px">${S.view.show==="on"?"Nothing is on the board.":"Every stage of every order is on the board."}</p>`};
  const sections=()=>STAGE_ORDER.map(o=>{
    const list=moList.filter(mo=>{if(!(mo.ops&&mo.ops[o]))return false;const s1Done=noS1(mo)||mo.status!=="OPEN"||(mo.net??mo.produced??0)>=mo.qty;
      if(o==="s1"&&s1Done)return false;
      return S.view.show==="all"||(S.view.show==="on")===!!S.jobs[jobKey(mo.id,o)]||S.view.show==="off"&&held(mo,o)});
    if(S.view.show==="on"){const at=mo=>(S.res[jobKey(mo.id,o)]||{}).start||9e15;list.sort((x,y)=>at(x)-at(y))}   /* in the order they run */
    if(!list.length&&!S.cfg.machines.some(m=>m.stage===o))return "";
    const open=!(S.view.closed||{})[o];
    return `<section class="rail-sec ${o}"><button type="button" class="rail-sec-h" data-sec="${o}" aria-expanded="${open}"><span class="swatch" style="background:var(--${o==="s1"?"st1":o})"></span>${esc(STAGES[o].name)}<span class="n">${list.length}</span></button>
      ${open?(list.map(mo=>card(mo,o)).join("")||`<p class="muted small" style="padding:6px 12px">${{all:"No orders for this stage.",off:"Everything for this stage is on the board.",on:"Nothing for this stage is on the board."}[S.view.show]}</p>`):""}</section>`}).join("");
  const rail=moList.length?S.view.by==="part"?byPart():sections():"";
  main.innerHTML=`
  <div class="toolbar">
    <div class="seg" role="group" aria-label="Scale">${["day","week","month"].map(s=>`<button data-scale="${s}" aria-pressed="${S.view.scale===s}">${s}</button>`).join("")}</div>
    <button class="btn" id="prev" aria-label="${S.view.scale==="day"?"Previous day":"Previous"}" title="${S.view.scale==="day"?"Previous day":"Back a screen"}">‹</button><button class="btn" id="today">Today</button><button class="btn" id="next" aria-label="${S.view.scale==="day"?"Next day":"Next"}" title="${S.view.scale==="day"?"Next day":"On a screen"}">›</button>
    <input type="date" id="jump" aria-label="Jump to date" value="${isoDay(S.view.anchor)}">
    <span class="range${S.view.scale==="day"?" day":""}${S.view.scale==="day"&&sod(a0)===sod(Date.now())?" is-today":""}" id="range">${esc(rangeLabel(a0,b0))}</span>
    <span class="spacer"></span>
    <div class="legend"><span><i style="background:var(--st1)"></i>Stage 1</span><span><i style="background:var(--eb)"></i>End Band</span><span><i style="background:var(--ac)"></i>Arts &amp; Crafts</span><span><i style="background:var(--gb)"></i>Glue Bead</span><span><i class="hatch"></i>Changeover</span><span><i class="rxkey"></i>Recipe changed</span>${S.cfg.shifts.filter(s=>(s.days||[]).length).slice().sort((x,y)=>hm(x.start)-hm(y.start)).slice(0,3).map((s,i)=>`<span><i class="sband-key n${i+1}"></i>${esc(s.name)}</span>`).join("")}<span><i class="offkey"></i>Off shift / break</span><label class="latetog" title="Red outline on runs that finish after their order's due date (this screen only)"><input type="checkbox" id="latetog" ${S.view.lateOff?"":"checked"}> Late warnings</label></div>
  </div>
  <div class="kpis">
    <span class="kpi"><b>${mos.length}</b> orders</span><span class="kpi"><b>${scheduled}</b> fully scheduled</span>
    <button type="button" class="kpi ${unsched?"warn":""}" data-filter="unsched" aria-pressed="${FILTER==="unsched"}" title="Show only the orders not fully on the board"><b>${unsched}</b> need scheduling</button>
    <button type="button" class="kpi ${late.size?"bad":""}" data-filter="late" aria-pressed="${FILTER==="late"}" title="Show only the orders that finish after their due date"><b>${late.size}</b> finish after due date</button>
    ${(()=>{const n=(S.conflicts||{}).counts||{};const e=n.error||0,w=n.warning||0;
      return `<button type="button" class="kpi ${e?"bad":w?"warn":""}" id="cfbtn" title="Every error, warning and note on the board, in one list"><b>${e}</b> error${e===1?"":"s"} · <b>${w}</b> warning${w===1?"":"s"}</button>`})()}
    ${waiting.size?`<button type="button" class="kpi bad" data-filter="waiting" aria-pressed="${FILTER==="waiting"}"><b>${waiting.size}</b> waiting on Stage 1</button>`:""}
    ${(()=>{const ps=Object.values(S.res).filter(r=>r.pace);if(!ps.length)return "";const t=ps.reduce((s,r)=>s+r.pace.savedMin,0);
      return `<button type="button" class="kpi ${t>=0?"ok":"bad"}" data-filter="behind" aria-pressed="${FILTER==="behind"}" title="The MOs running now against their planned speed; their runs are re-planned at the real speed. Click to show only the ones behind."><b>${t>=0?"+":"−"}${fmtDur(Math.abs(t))}</b> ${t>=0?"ahead":"behind"} on running MOs</button>`})()}
    ${(()=>{const n=Object.values(S.res).filter(r=>r.passed).length;return n?`<button type="button" class="kpi warn" data-filter="passed" aria-pressed="${FILTER==="passed"}" title="Their planned time has gone by and they aren't finished. Click one to move it forward or give it what ran."><b>${n}</b> not finished in ${n===1?"its":"their"} time</button>`:""})()}
    <button type="button" class="kpi" id="ranbtn" title="What the machines made with no MO on them, by recipe: give each to its MO">Ran without an MO…</button>
    ${FILTER?`<button type="button" class="kpi" data-filter="" title="Show everything again">✕ Clear filter</button>`:""}
  </div>
  <div class="board">
    <aside class="rail" aria-label="Manufacturing orders">
      <div class="rail-head">
        <div class="row"><h3>Orders</h3><span class="muted small">by ${S.view.by==="part"?"part":"stage"} · drag onto a line</span></div>
        <button type="button" class="btn sm" id="bytog" title="${S.view.by==="part"?"Show the orders under each stage":"Show one card for each order, with all of its stages"}">Toggle By Part/Stage</button>
        <div class="row"><input type="search" id="q" placeholder="Find MO or part" value="${esc(S.view.q)}"></div>
        <div class="seg railseg" role="group" aria-label="Show orders">${[["all","All"],["off","Not on board"],["on","On the board"]].map(([k,t])=>`<button type="button" data-show="${k}" aria-pressed="${S.view.show===k}">${t}</button>`).join("")}</div>
      </div>
      <div class="rail-list">${rail||`<div class="empty"><b>No orders yet</b>Import your MO list on the <a href="#orders">Orders</a> page.</div>`}</div>
    </aside>
    <div class="gwrap ${S.view.lateOff?"nolate":""}"><div class="g" style="width:calc(var(--labw) + ${W}px)">
      <div class="g-head"><div class="g-corner">Line</div><div class="g-axis" style="width:${W}px">${bands}${axis}</div></div>
      ${rows||`<div class="empty"><b>No lines set up</b>Add machines on the <a href="#lines">Lines &amp; Shifts</a> page.</div>`}
      <div style="position:absolute;top:46px;bottom:0;left:var(--labw);width:${W}px;pointer-events:none">${nowX}</div>
    </div></div>
  </div>`;
  const gw=$(".gwrap");
  /* where to scroll: a time asked for (Today, a date, a new scale), else where the board was (its left edge) */
  const fo=S.focus||{t:S.view.anchor,f:0};S.focus=null;
  const vw=Math.max(200,gw.clientWidth-labW());
  gw.scrollLeft=Math.max(0,Math.round(X(Math.min(Math.max(fo.t,a),b),a,px)-fo.f*vw));gw.scrollTop=vTop;
  $(".rail-list").scrollTop=railScroll;
  onBoardScroll(true);
  gw.addEventListener("scroll",()=>{if(scrollRaf)return;scrollRaf=requestAnimationFrame(()=>{scrollRaf=0;onBoardScroll(false)})},{passive:true});
  wireSchedule(a,px);
  drawRecipes();drawCounted();
  focusHL();
}
/* When each machine changed recipe: a line on its row, asked for after the board is drawn (and again once a minute) */
let RX={key:"",at:0,marks:{}};
function drawRecipes(){
  if(!TMAP)return;const m=TMAP,key=m.a+"|"+m.b;
  if(RX.key!==key||Date.now()-RX.at>60000){
    RX={key,at:Date.now(),marks:RX.key===key?RX.marks:{}};
    fetch(`/api/scheduler/recipes?from=${m.a}&to=${m.b}`,{credentials:"same-origin",cache:"no-store"}).then(r=>r.json())   // quietly: the board works without them
      .then(j=>{if(j.ok&&RX.key===key){RX.marks=j.marks;if(TMAP===m||TMAP&&TMAP.a+"|"+TMAP.b===key)drawRecipes()}}).catch(()=>{})}
  $$(".g-track[data-m]").forEach(tr=>{
    tr.querySelectorAll(".rxmark").forEach(x=>x.remove());
    const ms=RX.marks[tr.dataset.m]||[],name=machineById(+tr.dataset.m)?.name||"";
    tr.insertAdjacentHTML("beforeend",ms.map(([t,rx],i)=>{const x=X(t,m.a,m.px),room=(i+1<ms.length?X(ms[i+1][0],m.a,m.px):m.W)-x;
      return `<div class="rxmark" style="left:${x}px" title="${esc(`${name} changed to recipe ${rx}\n${fmtDT(t)}`)}">${room>=26?`<span style="max-width:${Math.floor(room-4)}px">${esc(rx)}</span>`:""}</div>`}).join(""))});
}
/* The totals at the top of each stage: what the machines counted, of that and what's still planned then ("8.4k / 28k").
   Asked for after the board is drawn, and again once a minute. */
let CN={key:"",at:0,made:{}};
function drawCounted(){
  if(!TMAP)return;const by=S.view.scale==="day"?"hour":"day",key=TMAP.a+"|"+TMAP.b+"|"+by,H=36e5;
  if(CN.key!==key||Date.now()-CN.at>60000){
    CN={key,at:Date.now(),made:CN.key===key?CN.made:{}};
    fetch(`/api/scheduler/counted?from=${TMAP.a}&to=${TMAP.b}&by=${by}`,{credentials:"same-origin",cache:"no-store"}).then(r=>r.json())
      .then(j=>{if(j.ok&&CN.key===key){CN.made=j.made;drawCounted()}}).catch(()=>{})}
  const sums={};for(const m of S.cfg.machines)for(const [t,n] of Object.entries(CN.made[m.id]||{})){const k=m.stage+t;sums[k]=(sums[k]||0)+n}
  $$(".qcell[data-st]").forEach(c=>{const x=+c.dataset.x,y=+c.dataset.y,q=+c.dataset.q,w=parseFloat(c.style.width);let ran=0;
    for(let t=by==="hour"?Math.floor(x/H)*H:x;t<y;t+=by==="hour"?H:y-x)ran+=sums[c.dataset.st+t]||0;
    if(!ran)return;
    const f=w<90?fmtS:fmtK,all=ran+q;
    c.textContent=!q?f(ran)+(w<60?"":" ran"):w<56?f(all):`${f(ran)} / ${f(all)}`;
    c.title=`${by==="hour"?fmtDT(x):fmtD(x)}\nThe machines ran ${fmtN(ran)}${q?`\n${fmtN(q)} more planned\n${fmtN(all)} scheduled in all`:""}`});
}
let scrollRaf=0,totT=null,rewin=false;
const labW=()=>parseFloat(getComputedStyle($(".planner")||document.body).getPropertyValue("--labw"))||200;
/* The board scrolled: the heading, the date box and the totals follow what's on screen; near either end the board
   loads again around where you are, so it scrolls on without stopping. */
function onBoardScroll(first){
  const gw=$(".gwrap");if(!gw||!TMAP)return;
  const vw=Math.max(200,gw.clientWidth-labW()),x0=gw.scrollLeft,t0=TMAP.t(x0),t1=TMAP.t(Math.min(TMAP.W,x0+vw)),mid=TMAP.t(x0+vw/2);
  S.view.anchor=t0;
  const day=S.view.scale==="day";   // the day picked stays the heading and the date (the board is that one day)
  const r=$("#range");if(r&&!day)r.textContent=visibleLabel(t0,t1);
  const j=$("#jump");if(j&&document.activeElement!==j&&!day)j.value=isoDay(mid);
  if(first)updateTotals(t0,t1);   // just drawn with the whole board's totals: put right before anyone sees them
  clearTimeout(totT);totT=setTimeout(()=>{saveView();updateTotals(t0,t1)},first?0:200);
  if(first||rewin||DRAG||day)return;
  if(x0<vw*0.6||x0+vw>TMAP.W-vw*0.6){   // near an end: load the board again around here
    const {a,b}=viewWindow();if(a===TMAP.a&&b===TMAP.b)return;   // already centred on this page
    rewin=true;load(true).finally(()=>{rewin=false})}
}
/* A block held near either end of the board scrolls it that way, faster the closer it is, as far as is loaded */
function edgeScroll(e){
  const gw=$(".gwrap"),d=DRAG;if(!gw||!d)return;
  const b=gw.getBoundingClientRect(),L=b.left+labW(),near=70,x=e.clientX;
  d.edge=x<L+near&&x>b.left?-(1-Math.max(0,x-L)/near):x>b.right-near&&x<b.right+20?1-Math.max(0,b.right-x)/near:0;
  if(!d.edge||d.edging)return;
  const step=()=>{if(DRAG!==d||!d.edge){d.edging=0;return}
    const was=gw.scrollLeft;gw.scrollLeft+=d.edge*22;if(gw.scrollLeft!==was&&d.over&&d.redraw)d.redraw();d.edging=requestAnimationFrame(step)};
  d.edging=requestAnimationFrame(step);
}
/* pieces made in the stretch on screen, by line and by stage */
function updateTotals(t0,t1){
  for(const el of $$(".ltot")){const tot=resultsFor(el.dataset.mid).reduce((s,r)=>s+qtyIn(r,t0,t1),0);el.innerHTML=tot?`<b>${fmtK(Math.round(tot))}</b> pcs · `:""}
  for(const el of $$(".g-lab .tot[data-stage]")){const st=el.dataset.stage;const all=S.cfg.machines.filter(m=>m.stage===st).flatMap(m=>resultsFor(m.id));
    el.textContent=`${fmtN(Math.round(all.reduce((s,r)=>s+qtyIn(r,t0,t1),0)))} pcs`}
}
function shiftView(dir){   // ‹ › scroll a screenful
  const gw=$(".gwrap");if(!gw)return;gw.scrollBy({left:dir*Math.max(200,gw.clientWidth-labW())*0.9,behavior:"smooth"});
}
let DRAG=null,PICK=null,FILTER="",HL=new URLSearchParams(location.search).get("mo")||"";
/* the MO a link pointed to (/scheduler/?mo=306856): find it on the board once */
function focusHL(){if(!HL)return;const el=$(".bar.hl");if(el){el.scrollIntoView({block:"center",inline:"center"});el.classList.add("flash")}else{S.view.q=HL;HL="";render()}}
/* Hover (or tap) a run: everything about it, with what you can do */
let POP=null;
function hidePop(){if(POP){POP.remove();POP=null}}
function showPop(bEl){
  hidePop();if(PICK)return;const j=S.jobs[bEl.dataset.job],r=S.res[bEl.dataset.job];if(!j||!r)return;
  POP=document.createElement("div");POP.className="pop";POP.setAttribute("role","tooltip");
  POP.innerHTML=`<pre></pre><div class="row" style="gap:6px;margin-top:6px">${r.passed&&!S.editLocked?'<button class="btn sm primary" data-pa="fwd">Move it forward</button><button class="btn sm" data-pa="ran">Give it what ran</button>':""}${canCrop(r)?'<button class="btn sm" data-pa="crop">Crop to recipe</button>':""}<button class="btn sm" data-pa="open">Inspect</button>${!S.editLocked&&(r.parts<2||r.part===1)&&!r.unplanned?'<button class="btn sm" data-pa="split">Split</button>':""}<button class="btn sm" data-pa="zoom">Zoom to day</button></div>`;
  POP.querySelector("pre").textContent=bEl.dataset.tip||"";
  document.body.appendChild(POP);
  const rc=bEl.getBoundingClientRect(),pw=POP.offsetWidth,ph=POP.offsetHeight;
  POP.style.left=Math.max(8,Math.min(innerWidth-pw-8,rc.left))+"px";POP.style.top=(rc.bottom+ph+8<innerHeight?rc.bottom+6:Math.max(8,rc.top-ph-6))+"px";
  POP.onclick=e=>{const a=e.target.closest("[data-pa]");if(!a)return;hidePop();
    if(a.dataset.pa==="fwd")moveForward(r.id);else if(a.dataset.pa==="ran")openRan(0,r.id);else if(a.dataset.pa==="crop")openCrop(r.id);
    else if(a.dataset.pa==="open")openJobDialog(j.moId,j.op);else if(a.dataset.pa==="split")openSplitDialog(j.moId,j.op);
    else{S.view.scale="day";S.view.anchor=r.start;S.focus={t:r.start,f:.2};saveView();load(true)}};
  POP.onmouseleave=()=>{POPT=setTimeout(hidePop,250)};POP.onmouseenter=()=>clearTimeout(POPT);
}
let POPT=null;
/* a run planned in the past, on a line that changed recipe after it began */
const canCrop=r=>!S.editLocked&&!r.running&&!r.rest&&r.parts<2&&r.start<Date.now()&&(RX.marks[r.machineId]||[]).some(([t])=>t>r.start);
/* A run the line went past: back into the plan, next after the MO running there now (or from now) */
async function moveForward(k){
  const j=S.jobs[k],r=S.res[k];if(!j||!r)return;const on=resultsFor(r.machineId).find(x=>x.running),was=j.reqStart;
  const x=await putJob({moId:j.moId,op:j.op,part:j.part||1,machineId:r.machineId,reqStart:Date.now(),hold:false,...(on?{near:on.id,side:"after"}:{})});
  if(!x.ok)return;const n=S.res[k];toast(n?`MO ${S.mos[j.moId]?.mo||""} is planned from ${fmtDT(n.start)}.`:"Moved forward.");
  if(window.suiteUndo)suiteUndo(`Moved ${S.mos[j.moId]?.mo||"the MO"} forward`,()=>putJob({moId:j.moId,op:j.op,part:j.part||1,machineId:r.machineId,reqStart:was,hold:true}))}
function wirePop(){
  $$(".bar[data-tip]").forEach(bEl=>{
    bEl.addEventListener("mouseenter",()=>{clearTimeout(POPT);POPT=setTimeout(()=>showPop(bEl),350)});
    bEl.addEventListener("mouseleave",()=>{clearTimeout(POPT);POPT=setTimeout(hidePop,300)});
    bEl.addEventListener("pointerup",e=>{if(e.pointerType==="touch"&&(!POP||POP.dataset.for!==bEl.dataset.job)){e.preventDefault();e.stopPropagation();showPop(bEl);if(POP)POP.dataset.for=bEl.dataset.job;bEl.dataset.tapped="1"}},true);
  });
  document.addEventListener("pointerdown",e=>{if(POP&&!POP.contains(e.target)&&!e.target.closest(".bar"))hidePop()},{once:true});
}
/* ✂ Split first: how many to make now, set before the card is dragged onto a line (kept on this screen until then) */
const PRE={};
function openPreSplit(moId,op){
  const mo=S.mos[moId];if(!mo)return;const k=jobKey(moId,op),cur=PRE[k];
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" role="dialog" aria-modal="true" aria-labelledby="pst" id="psform" style="width:min(460px,100%)">
    <div class="hd"><div><h2 id="pst">Split ${partHtml(mo)} first</h2><div class="muted small">MO ${esc(mo.mo)} · ${esc(STAGES[op].name)} · ${fmtN(stageQty(mo,op))} on the order</div></div><button type="button" class="btn ghost" id="psx" aria-label="Close">✕</button></div>
    <label class="f" style="display:grid;gap:4px">Make now<input type="number" id="psqty" min="1" step="1" required value="${cur?cur.qty:""}"></label>
    <fieldset class="f" style="border:0;padding:0;margin:0"><legend class="small muted">The rest</legend>
      <label class="small" style="display:block;margin:4px 0"><input type="radio" name="psrest" value="hold" ${!cur||cur.rest==="hold"?"checked":""}> On hold until you decide (Orders › On hold)</label>
      <label class="small" style="display:block;margin:4px 0"><input type="radio" name="psrest" value="after" ${cur&&cur.rest==="after"?"checked":""}> Right after it on the same line</label></fieldset>
    <p class="muted small">Then drag the card onto a line. The split is checked when it lands.</p>
    <div class="row" style="justify-content:flex-end;gap:8px;margin-top:12px"><button type="button" class="btn ghost" id="psc">Cancel</button><button class="btn primary">Set the split</button></div></form></div>`;
  const close=()=>{$("#layer").innerHTML=""};$("#psx").onclick=close;$("#psc").onclick=close;
  $("#psform").onsubmit=e=>{e.preventDefault();PRE[k]={qty:+$("#psqty").value,rest:$("#psform input[name=psrest]:checked").value};close();render();toast("Now drag it onto a line.")};
}

/* ✓ Already made: a stage that ran before, counted on the order without a run on the board */
async function unMade(moId,op,qty){const r=await guard(api("/api/scheduler/job/made",{moId,op,qty,undo:1,why:"Not already made after all"}));await load(true);toast(r.ok?r.msg:r.error||"Couldn't take it back.")}
function openMade(moId,op){
  const mo=S.mos[moId];if(!mo)return;const lines=S.cfg.machines.filter(m=>m.stage===op),left=Math.max(1,stageQty(mo,op)-(op==="s1"?mo.net||0:0));
  if(op!=="s1"&&!lines.length){toast(`There are no ${STAGES[op].short} lines. Add one on the Lines & Shifts page.`);return}
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" role="dialog" aria-modal="true" aria-labelledby="mdt" id="mdform" style="width:min(460px,100%)">
    <div class="hd"><div><h2 id="mdt">${esc(STAGES[op].name)} was already made</h2><div class="muted small">${partHtml(mo)} · MO ${esc(mo.mo)}</div></div><button type="button" class="btn ghost" id="mdx" aria-label="Close">✕</button></div>
    <label class="f" style="display:grid;gap:4px">Good filters made<input type="number" id="mdqty" min="1" step="1" required value="${left}"></label>
    ${op==="s1"?"":`<label class="f" style="display:grid;gap:4px">Line it ran on<select id="mdline">${lines.map(m=>`<option value="${m.id}">${esc(m.name)}</option>`).join("")}</select></label>`}
    <p class="muted small">This counts them on the order. It doesn't add a run to the schedule, the machine's history or any shift's count. If you enter fewer than ${fmtN(left)}, the rest ${op==="s1"?"stays here to schedule":"goes on hold (Orders › On hold)"}.</p>
    <div class="row" style="justify-content:flex-end;gap:8px;margin-top:12px"><button type="button" class="btn ghost" id="mdc">Cancel</button><button class="btn primary" id="mdgo">Mark as made</button></div></form></div>`;
  $("#mdx").onclick=$("#mdc").onclick=closeDialog;$("#mdqty").select();
  $("#mdform").onsubmit=async e=>{e.preventDefault();const qty=+$("#mdqty").value;$("#mdgo").disabled=true;
    const r=await guard(api("/api/scheduler/job/made",{moId,op,qty,machineId:op==="s1"?null:+$("#mdline").value,why:"Already made, not scheduled"}));
    if(!r.ok){toast(r.error||"Couldn't mark it.");if($("#mdgo"))$("#mdgo").disabled=false;return}
    closeDialog();await load(true);toast(r.msg,{text:"Undo",go:()=>unMade(moId,op,qty)})};
}

/* ＋ Schedule: a card onto a line without dragging, at the line's next open slot or after a run already there */
function openPlus(moId,op){
  const mo=S.mos[moId],lines=S.cfg.machines.filter(m=>m.stage===op&&m.active!==false);if(!mo||!lines.length){toast("No line for this stage yet.");return}
  const runsOn=mid=>resultsFor(mid).slice().sort((x,y)=>x.start-y.start);
  const opts=mid=>runsOn(mid).map(r=>`<option value="${r.end}">After ${esc(S.mos[r.moId]?partTxt(S.mos[r.moId]):"")} · MO ${esc(S.mos[r.moId]?.mo||"")} (ends ${fmtDT(r.end)})</option>`).join("");
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" role="dialog" aria-modal="true" aria-labelledby="plt" id="plform" style="width:min(460px,100%)">
    <div class="hd"><div><h2 id="plt">Schedule ${partHtml(mo)}</h2><div class="muted small">MO ${esc(mo.mo)} · ${esc(STAGES[op].name)}</div></div><button type="button" class="btn ghost" id="plx" aria-label="Close">✕</button></div>
    <label class="f">Line<select id="plline">${lines.map(m=>`<option value="${m.id}">${esc(m.name)}</option>`).join("")}</select></label>
    <label class="f">When<select id="plwhen"></select></label>
    <label class="f" style="display:grid;gap:4px"><span>Make now <span class="muted small">(blank = all ${fmtN(stageQty(mo,op))})</span></span><input type="number" id="plqty" min="1" step="1" placeholder="All of it"></label>
    <fieldset class="f" id="plrest" style="border:0;padding:0;margin:0"><legend class="small muted">The rest</legend>
      <label class="small" style="display:block;margin:4px 0"><input type="radio" name="plrest" value="hold" checked> On hold until you decide (Orders › On hold)</label>
      <label class="small" style="display:block;margin:4px 0"><input type="radio" name="plrest" value="after"> Right after it on the same line</label></fieldset>
    <div class="row" style="justify-content:flex-end;gap:8px;margin-top:12px"><button type="button" class="btn ghost" id="plc">Cancel</button><button class="btn primary">Put it on the board</button></div></form></div>`;
  const fill=()=>{const mid=+$("#plline").value,rs=runsOn(mid),last=rs.length?Math.max(...rs.map(r=>r.end)):Date.now();
    $("#plwhen").innerHTML=`<option value="${Math.max(last,Date.now())}">Next open slot (${fmtDT(Math.max(last,Date.now()))})</option>${opts(mid)}`};
  fill();$("#plline").onchange=fill;
  const close=()=>{$("#layer").innerHTML=""};$("#plx").onclick=close;$("#plc").onclick=close;
  $("#plform").onsubmit=async e=>{e.preventDefault();const body={moId,op,part:1,machineId:+$("#plline").value,reqStart:+$("#plwhen").value};
    if($("#plqty").value){body.splitQty=+$("#plqty").value;body.rest=$("#plform input[name=plrest]:checked").value}
    const r=await putJob(body);if(r.ok){close();toast(body.splitQty?(body.rest==="hold"?`MO ${mo.mo}: ${fmtN(body.splitQty)} on the board, the rest on hold.`:`MO ${mo.mo} is on the board in two parts.`):`MO ${mo.mo} is on the board.`)}else toast(r.error||"Couldn't schedule it.")};
}
/* Suggest order for one Stage 1 line (scheduler/sequence.py): what it would change, applied only when asked */
async function openSuggest(mid){
  const m=machineById(mid);const r=await api("/api/scheduler/suggest",{machineId:mid});if(!r.ok)return;const s=r.s;
  const li=x=>`<li class="${x.late?"late":""}">MO ${esc(x.mo)} · ${esc(x.part)}${x.coMin?` · CO ${Math.round(x.coMin)}m`:""}${x.running?" · running":""}</li>`;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="sgt" style="width:min(720px,100%)">
    <div class="hd"><div><h2 id="sgt">Suggested run order · ${esc(m.name)}</h2><div class="muted small">Same parts together, then the same base part; due dates decide which group goes first. Nothing changes until you apply it.</div></div><button type="button" class="btn ghost" id="sgx" aria-label="Close">✕</button></div>
    ${s.ok?`<p><b>${s.saved} min</b> less changeover (${s.coBefore} → ${s.coAfter} min) · late runs ${s.lateBefore} → ${s.lateAfter} · the last run ends ${fmtDT(s.endAfter)} instead of ${fmtDT(s.endBefore)}</p>`:`<p class="muted">${esc(s.why||"Nothing to suggest.")}</p>`}
    ${s.now?`<div class="grid2" style="gap:16px"><div><h3>Now</h3><ol class="sugg-list">${s.now.map(li).join("")}</ol></div><div><h3>Suggested</h3><ol class="sugg-list">${s.new.map(li).join("")}</ol></div></div>`:""}
    <div class="row" style="justify-content:flex-end;gap:8px;margin-top:12px"><button type="button" class="btn ghost" id="sgc">Close</button>${s.ok?'<button type="button" class="btn primary" id="sga">Apply this order</button>':""}</div></div></div>`;
  const close=()=>{$("#layer").innerHTML=""};$("#sgx").onclick=close;$("#sgc").onclick=close;
  if(s.ok)$("#sga").onclick=async()=>{const x=await guard(api("/api/scheduler/suggest/apply",{machineId:mid,keys:s.keys}));if(x.ok){close();toast(x.msg||"Applied.");await load(true)}};
}
function wireSchedule(a,px){
  $$("[data-scale]").forEach(b=>b.onclick=()=>{   // a new scale, keeping the middle of the screen in the middle
    const gw=$(".gwrap");let mid=S.view.anchor;if(gw&&TMAP){const vw=Math.max(200,gw.clientWidth-labW());mid=TMAP.t(gw.scrollLeft+vw/2)}
    S.view.scale=b.dataset.scale;S.view.anchor=mid;S.focus={t:mid,f:.5};saveView();load(true)});
  /* Day view: ‹ › go to the day before / after, from its start; week and month scroll a screenful */
  const stepDay=dir=>{const d=addDays(sod(TMAP?TMAP.a:S.view.anchor),dir);S.view.anchor=d;S.focus={t:d,f:0};saveView();load(true)};
  $("#prev").onclick=()=>S.view.scale==="day"?stepDay(-1):shiftView(-1);$("#next").onclick=()=>S.view.scale==="day"?stepDay(1):shiftView(1);
  /* Today and a picked date: scroll there (loading the board around it when it isn't on the board yet) */
  const goTo=(t,f)=>{const gw=$(".gwrap");
    if(gw&&TMAP&&t>=TMAP.a&&t<TMAP.b&&(S.view.scale!=="day"||sod(t)===sod(TMAP.a))){const vw=Math.max(200,gw.clientWidth-labW());gw.scrollTo({left:Math.max(0,X(t,TMAP.a,TMAP.px)-f*vw),behavior:"smooth"});return}
    S.view.anchor=t;S.focus={t,f};saveView();load(true)};
  $("#today").onclick=()=>goTo(Date.now(),S.view.scale==="day"?.15:.05);
  $("#jump").onchange=e=>{if(e.target.value){const [y,m,d]=e.target.value.split("-").map(Number);goTo(wall(y,m,d),0)}};
  $("#q").oninput=e=>{S.view.q=e.target.value;const pos=e.target.selectionStart;render();const q=$("#q");q.focus();q.setSelectionRange(pos,pos)};
  $$("[data-show]").forEach(b=>b.onclick=()=>{S.view.show=b.dataset.show;S.view.closed={};saveView();render()});   /* sections open, so the list can be seen */
  $("#bytog").onclick=()=>{S.view.by=S.view.by==="part"?"stage":"part";saveView();render();$(".rail-list").scrollTop=0;$("#bytog").focus()};
  $$("[data-unhold]").forEach(b=>b.onclick=async e=>{e.stopPropagation();b.disabled=true;const r=await guard(api("/api/scheduler/job/unpark",{key:b.dataset.unhold}));
    if(!r.ok){toast(r.error||"Couldn't put it back.");b.disabled=false;return}await load(true);toast("Back on the board. Drag it anywhere.")});
  $$("[data-filter]").forEach(b=>b.onclick=()=>{FILTER=FILTER===b.dataset.filter?"":b.dataset.filter;render()});
  $$("[data-plus]").forEach(b=>b.onclick=e=>{e.stopPropagation();openPlus(+b.dataset.plus,b.dataset.op)});
  $$("[data-made]").forEach(b=>b.onclick=e=>{e.stopPropagation();openMade(+b.dataset.made,b.dataset.op)});
  $$("[data-unmade]").forEach(b=>b.onclick=e=>{e.stopPropagation();const id=+b.dataset.unmade,o=b.dataset.op;unMade(id,o,S.jobs[jobKey(id,o)].wip.qty)});
  $$("[data-pre]").forEach(b=>b.onclick=e=>{e.stopPropagation();openPreSplit(+b.dataset.pre,b.dataset.op)});
  $$("[data-unpre]").forEach(b=>b.onclick=e=>{e.stopPropagation();delete PRE[b.dataset.unpre];render()});
  $$("[data-sugg]").forEach(b=>b.onclick=e=>{e.stopPropagation();openSuggest(+b.dataset.sugg)});
  wirePop();
  $$(".hbar[data-ran]").forEach(h=>{const go=()=>openRanInfo(h.dataset.ran);h.onclick=go;h.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();go()}}});
  if($("#cfbtn"))$("#cfbtn").onclick=openConflicts;
  if($("#ranbtn"))$("#ranbtn").onclick=()=>openRan();
  if($("#latetog"))$("#latetog").onchange=e=>{S.view.lateOff=!e.target.checked;saveView();$(".gwrap")?.classList.toggle("nolate",S.view.lateOff)};
  fitRows();
  $$(".rail-sec-h").forEach(h=>h.onclick=()=>{S.view.closed=Object.assign({},S.view.closed,{[h.dataset.sec]:h.getAttribute("aria-expanded")==="true"});render()});
  $$(".rail .mo[data-op]").forEach(c=>{
    const blocked=c.classList.contains("blocked");
    c.addEventListener("dragstart",e=>{if(S.editLocked){e.preventDefault();openLogin("Log in to change the schedule.");return}
      if(blocked){e.preventDefault();toast("Schedule Stage 1 for this order first.");return}
      DRAG={moId:+c.dataset.mo,op:c.dataset.op,grabPx:0,runs:{}};e.dataTransfer.setData("text/plain",jobKey(c.dataset.mo,c.dataset.op));e.dataTransfer.effectAllowed="move";c.classList.add("dragging");
      sizeDrag(DRAG)});
    c.addEventListener("dragend",()=>c.classList.remove("dragging"));
    c.addEventListener("pointerenter",()=>{if(!S.editLocked&&!DRAG)sizesFor(+c.dataset.mo,c.dataset.op)});
    const open=()=>{if(blocked){toast("Schedule Stage 1 for this order first.");return}openJobDialog(+c.dataset.mo,c.dataset.op)};
    c.addEventListener("click",open);c.addEventListener("keydown",e=>{if(e.target===c&&(e.key==="Enter"||e.key===" ")){e.preventDefault();open()}});
  });
  /* a card for the whole order: which stage it is comes from the line it's over */
  $$(".rail .mo.part").forEach(c=>{
    const id=+c.dataset.mo,can=c.dataset.ops?c.dataset.ops.split(","):[];
    c.addEventListener("dragstart",e=>{if(S.editLocked){e.preventDefault();openLogin("Log in to change the schedule.");return}
      DRAG={moId:id,op:null,ops:can,grabPx:0,runs:{}};e.dataTransfer.setData("text/plain",String(id));e.dataTransfer.effectAllowed="move";c.classList.add("dragging");
      sizeDrag(DRAG)});
    c.addEventListener("dragend",()=>{c.classList.remove("dragging");const d=DRAG,o=S.mos[id];DRAG=null;
      if(!d||!o||!d.bad||Date.now()-d.bad.at>500)return;   // let go over a line it can't go on (a drop there never arrives)
      $$(".drop-ok,.drop-no").forEach(x=>x.classList.remove("drop-ok","drop-no"));const st=d.bad.st;
      toast(o.ops&&o.ops[st]?`${STAGES[st].name} is already finished for MO ${o.mo}.`:`MO ${o.mo} has no ${STAGES[st].name} stage. If it needs one, add it on the Orders page.`)});
    c.addEventListener("pointerenter",()=>{if(!S.editLocked&&!DRAG)can.forEach(o=>sizesFor(id,o))});
    c.querySelectorAll(".ps[data-stage]").forEach(p=>{const open=()=>openJobDialog(id,p.dataset.stage);p.tabIndex=0;p.setAttribute("role","button");
      p.addEventListener("click",open);p.addEventListener("keydown",e=>{if(e.target===p&&(e.key==="Enter"||e.key===" ")){e.preventDefault();open()}})});
  });
  $$(".bar").forEach(bEl=>{
    bEl.addEventListener("dragstart",e=>{hidePop();if(S.editLocked){e.preventDefault();openLogin("Log in to change the schedule.");return}
      const j=S.jobs[bEl.dataset.job];if(!j)return;const rect=bEl.getBoundingClientRect();
      DRAG={moId:j.moId,op:j.op,part:j.part||1,grabPx:e.clientX-rect.left,w:rect.width,from:j.id,runs:{}};if(DRAG_IMG)e.dataTransfer.setDragImage(DRAG_IMG,0,0);e.dataTransfer.setData("text/plain",j.id);e.dataTransfer.effectAllowed="move";
      bEl.classList.add("dragging");sizeDrag(DRAG)});
    bEl.addEventListener("dragend",()=>bEl.classList.remove("dragging"));
    bEl.addEventListener("pointerenter",()=>{const j=S.jobs[bEl.dataset.job];if(j&&!S.editLocked&&!DRAG)sizesFor(j.moId,j.op,j.part)});
    bEl.addEventListener("click",e=>{if(bEl.dataset.tapped){delete bEl.dataset.tapped;return}   // a first tap shows the details
      const j=S.jobs[bEl.dataset.job];if(!j)return;
      if(e.target.closest(".splitbtn")||(j.part||1)>1){openSplitDialog(j.moId,j.op);return}
      openJobDialog(j.moId,j.op)});
  });
  /* Where the block goes on a line for the pointer at x: {t, end, near, side, pushes}. It snaps against a run already
     there when an edge comes close or the pointer is on that run: ending where it starts (its left half), or starting
     where it ends. The server works the final time out again when it is dropped (scheduler/engine.py snap_to). */
  const SNAP=14;
  const place=(mid,d,x)=>{
    const sn=SCALES[S.view.scale].snap,at=p=>TMAP?TMAP.t(p):a+p/px*HOUR,left=Math.max(0,x-(d.grabPx||0));
    let t=Math.round(at(left)/sn)*sn;const du=d.dur&&d.dur[mid],mins=du?du.co+du.run:0,k=d.from||jobKey(d.moId,d.op);
    const runs=d.runs[mid]||(d.runs[mid]=resultsFor(mid).filter(r=>r.id!==k&&!r.rest&&!r.passed).sort((p,q)=>p.start-q.start));
    let end=du?endAfter(mid,t,mins):t,best=null;
    const tryIt=(r,side,dist)=>{if(dist<=SNAP&&(!best||dist<best.dist))best={r,side,dist}};
    for(const r of runs){
      const rs=X(r.start,a,px),re=X(r.end,a,px);
      if(left>rs+2&&left<re-2)best={r,side:!r.running&&x<(rs+re)/2?"before":"after",dist:-1};
      else{tryIt(r,"after",Math.abs(re-left));if(du&&!r.running)tryIt(r,"before",Math.abs(X(end,a,px)-rs))}
      if(best&&best.dist<0)break}
    if(best){const {r}=best;
      if(best.side==="after")t=r.end;
      else{const prev=runs.filter(o=>o!==r&&o.end<=r.start).reduce((v,o)=>Math.max(v,o.end),0),floor=Math.max(prev,Date.now());
        t=du?Math.max(floor,startBefore(mid,r.start,mins)):r.start}
      end=du?endAfter(mid,t,mins):t}
    /* no run beside it: its start catches on the time the machine changed recipe, and in the past it keeps clear of what really ran */
    let rx=null;
    if(!best){
      const near=(RX.marks[mid]||[]).map(([k,n])=>({k,n,d:Math.abs(X(k,a,px)-left)})).sort((p,q)=>p.d-q.d)[0];
      if(near&&near.d<=SNAP){rx=near.n;t=near.k;end=du?endAfter(mid,t,mins):t}
      if(t<Date.now()){
        const ran=(S.hist||[]).filter(h=>h.machineId===mid&&!h.now).sort((p,q)=>p.start-q.start);let hit=null;
        for(const h of ran)if(h.end>t+5*MIN&&h.start<=t+5*MIN){t=h.end;hit=h}
        if(hit){rx=null;end=du?endAfter(mid,t,mins):t}
        const next=ran.find(h=>h.start>t);if(next&&end>next.start)end=next.start}}
    const pushed=du&&runs.find(r=>!r.running&&r.start>=t&&r.start<end-MIN);
    return {t,end,du,near:best&&best.r,side:best&&best.side,pushed,rx}};
  /* at most one redraw a frame, and only when the pointer moved */
  const drawGhost=(tr,m)=>{const d=DRAG;if(!d||d.over!==tr)return;
    const x=d.x-(tr.getBoundingClientRect().left),p=d.at=place(m.id,d,x);
    let g=d.ghost;if(!g||!g.isConnected){g=d.ghost=document.createElement("div");g.className="ghost-line";g.innerHTML="<span></span>"}
    if(g.parentNode!==tr)tr.appendChild(g);
    const l=X(p.t,a,px),w=p.du?Math.max(4,X(p.end,a,px)-l):d.w||0;
    g.style.transform=`translateX(${l}px)`;g.style.width=(w?Math.max(2,w):2)+"px";
    g.classList.toggle("box",!!w);g.classList.toggle("snapped",!!(p.near||p.rx));g.classList.toggle("before",p.side==="before");
    const mo=p.near&&S.mos[p.near.moId];
    g.firstChild.textContent=(p.du?`${fmtDT(p.t)} → ${fmtDT(p.end)}`:"Starts "+fmtDT(p.t))+(mo?` · ${p.side==="after"?"right after":"right before"} ${mo.mo}`:"")+(p.rx?` · at recipe ${p.rx}`:"")+(p.pushed?` · moves ${S.mos[p.pushed.moId]?.mo||"the next run"} later`:"")};
  const gwd=$(".gwrap");
  gwd.addEventListener("dragover",edgeScroll);
  gwd.addEventListener("dragleave",e=>{if(DRAG&&!gwd.contains(e.relatedTarget))DRAG.edge=0});
  document.ondragend=()=>{if(DRAG)DRAG.edge=0};
  $$(".g-track[data-m]").forEach(tr=>{
    const m=machineById(+tr.dataset.m);
    tr.addEventListener("dragover",e=>{const d=DRAG;if(!d)return;if(d.ops)d.op=d.ops.includes(m.stage)?m.stage:null;const ok=m.stage===d.op;d.bad=ok?null:{st:m.stage,at:Date.now()};
      if(ok){e.preventDefault();e.dataTransfer.dropEffect="move"}
      if(d.over!==tr){d.over=tr;$$(".drop-ok,.drop-no").forEach(o=>o.classList.remove("drop-ok","drop-no"));tr.classList.add(ok?"drop-ok":"drop-no");if(!ok&&d.ghost)d.ghost.remove()}
      else if(d.x===e.clientX)return;
      d.x=e.clientX;d.redraw=ok?()=>drawGhost(tr,m):null;
      if(ok&&!d.frame)d.frame=requestAnimationFrame(()=>{d.frame=0;if(d.redraw)d.redraw()})});
    tr.addEventListener("dragleave",e=>{if(!tr.contains(e.relatedTarget)){tr.classList.remove("drop-ok","drop-no");tr.querySelector(".ghost-line")?.remove();if(DRAG&&DRAG.over===tr){DRAG.over=null;DRAG.redraw=null}}});
    tr.addEventListener("drop",async e=>{e.preventDefault();tr.classList.remove("drop-ok","drop-no");
      const ghost=tr.querySelector(".ghost-line");
      if(!DRAG){ghost?.remove();return}const d=DRAG;if(d.ops)d.op=d.ops.includes(m.stage)?m.stage:null;const spot=m.stage===d.op?place(m.id,d,e.clientX-tr.getBoundingClientRect().left):null;DRAG=null;
      if(m.stage!==d.op){ghost?.remove();if(d.ops)return;
        toast(`${STAGES[d.op].short} work can only go on a ${STAGES[d.op].short} line.`);return}
      if(ghost){ghost.classList.add("placed");if(!ghost.classList.contains("box"))ghost.remove()}   // stays, at its size, until the board redraws
      const k=d.from||jobKey(d.moId,d.op),want=spot.t;
      const was=S.res[k],old=S.jobs[k]?{machineId:S.jobs[k].machineId,reqStart:S.jobs[k].follow&&was?was.start:S.jobs[k].reqStart,hold:!S.jobs[k].follow}:null;
      if(was&&was.running&&was.machineId===m.id){toast(`${S.mos[d.moId]?.mo||"This MO"} is running on ${m.name} now, so it stays at now until the operator ends it at the kiosk.`);ghost?.remove();return}
      const pre=!old&&!d.from&&PRE[k],body={moId:d.moId,op:d.op,part:d.part||1,machineId:m.id,reqStart:want};
      if(spot.near){body.near=spot.near.id;body.side=spot.side}
      if(pre){body.splitQty=pre.qty;body.rest=pre.rest}
      const r=await putJob(body);
      if(pre){if(r.ok){delete PRE[k];toast(pre.rest==="hold"?`${fmtN(pre.qty)} on the board, the rest on hold (Orders › On hold).`:"On the board in two parts.")}else toast(r.error||"Couldn't schedule it.")}
      const x=S.res[k];
      if(r.ok&&old&&window.suiteUndo)suiteUndo(`Moved ${S.mos[d.moId]?.mo||"the MO"} to ${m.name}`,()=>putJob({moId:d.moId,op:d.op,part:d.part||1,...old}));
      if(r.ok&&x){
        if(r.note)toast(r.note);
        else if(x.paced)toast(`Held back to ${fmtDT(x.start)} so it doesn't run out of Stage 1 parts.`);
        else if(!spot.near&&x.start-want>SCALES[S.view.scale].snap)toast(`Starts ${fmtDT(x.start)}: the first time ${m.name} is crewed and free from ${fmtDT(want)}.`)}
    });
  });
}

/* The rest of a split that's on hold, on its order's card: how many, and a button to put it back on the board */
const heldRow=(mo,o)=>{const h=(S.onHold||[]).find(x=>x.moId===mo.id&&x.op===o);
  return h?`<div class="mo-held"><span><b>${fmtN(h.left)}</b> on hold</span>${S.editLocked?"":`<button type="button" class="btn sm" data-unhold="${esc(h.key)}" title="Plan the rest: it goes right after part 1 on the same line, and you can drag it anywhere">Put back</button>`}</div>`:""};
/* The stages an order's card can still be dropped on: ones it has, not finished, with a line to go on */
const dragOps=mo=>STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]&&!stageDone(mo,o)&&S.cfg.machines.some(m=>m.stage===o));
/* How long an MO takes on each line it could go on (changeover + run, in working minutes): one question to the server
   for all of them, asked as the pointer reaches the card, so the block has its real size from the first move. */
const SIZES={};
function sizesFor(moId,op,part){
  const pre=PRE[jobKey(moId,op)]&&!S.jobs[jobKey(moId,op)]?PRE[jobKey(moId,op)].qty:"";
  const k=[S.v,S.bv,moId,op,part||1,pre].join("|");
  return SIZES[k]||(SIZES[k]=fetch(`/api/scheduler/sizes?moId=${moId}&op=${op}&part=${part||1}&splitQty=${pre}`,{credentials:"same-origin",cache:"no-store"})
    .then(r=>r.json()).then(r=>r.ok?r.sizes:Promise.reject()).catch(()=>{delete SIZES[k];return null}));   // quietly: no toasts mid-drag
}
async function sizeDrag(d){d.dur=Object.assign({},...await Promise.all((d.ops||[d.op]).map(o=>sizesFor(d.moId,o,d.part))));   // (each line has one stage, so the stages' sizes never mix)
  if(d===DRAG&&d.redraw)d.redraw()}
/* the time a run of `mins` working minutes has to start to end at t (endAfter, backwards) */
function startBefore(mid,t,mins){
  let left=mins*MIN,cur=t;const w=S.work[mid]||[];
  for(let i=w.length-1;i>=0;i--){const [s,e]=w[i];if(s>=cur)continue;const en=Math.min(e,cur);if(en-s>=left)return en-left;left-=en-s;cur=s}
  return cur-left;
}
/* the time `mins` working minutes after t on line mid (its shifts, breaks left out); past the hours on the board,
   straight time */
function endAfter(mid,t,mins){
  let left=mins*MIN,cur=t;
  for(const [s,e] of (S.work[mid]||[])){if(e<=cur)continue;const st=Math.max(s,cur);if(e-st>=left)return st+left;left-=e-st;cur=e}
  return cur+left;
}

/* ---------- job dialog ---------- */
function closeDialog(){$("#layer").innerHTML=""}
/* Close (cancel) an order for good, with or without a shift on its machine; Reopen undoes it. */
async function openCloseDialog(id){
  const info=await api("/api/scheduler/mo/close-info?id="+id);if(!info.ok)return;
  if(!info.can){openLogin(info.me?`${info.me} can't close orders. Log in as someone with Close and reopen orders (Admin › Permissions).`:"Closing an order needs a shift lead PIN (Close and reopen orders).","orders.close");return}
  const run=info.run;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" role="dialog" aria-modal="true" aria-labelledby="cdt" id="cform" style="width:min(520px,100%)">
    <div class="hd"><h2 id="cdt">Close MO ${esc(info.mo)}</h2><button type="button" class="btn ghost" id="cx" aria-label="Close">✕</button></div>
    <p class="small" style="margin:0">${esc(info.part)} · closed for good: it and its stage MOs close and ${info.jobs?`its ${info.jobs} job${info.jobs>1?"s come":" comes"} off the board`:"it comes off the schedule"}. Operators can't pick it again unless it's reopened.</p>
    ${run?`<div class="card stack" style="padding:10px"><b>Running on ${esc(run.line)} now${run.attended?"":" (no shift started)"}</b><span class="small muted">The run ends here with these numbers and the machine keeps recording with no MO. The next operator picks the next MO.</span>
      <div class="fieldrow"><label>Made this run<input type="number" id="cqty" min="0" value="${run.count}" style="width:110px"></label><label>Scrap<input type="number" id="cscrap" min="0" value="${run.scrap}" style="width:90px"></label><label>Rolls used<input type="number" id="crolls" min="0" placeholder="optional" style="width:100px"></label></div></div>`:""}
    ${info.heading.length?`<p class="small" style="margin:0">${esc(info.heading.join(", "))} ${info.heading.length>1?"are":"is"} changing over to it: that changeover goes back to picking the next MO.</p>`:""}
    <label class="small muted" style="display:flex;flex-direction:column;gap:4px">Why is it being closed?<input type="text" id="cwhy" maxlength="200" placeholder="Cancelled by the customer, short-closed in S2K…" required></label>
    <div class="foot"><button type="button" class="btn" id="cc">Keep it open</button><button class="btn danger" id="cgo">Close order</button></div></form></div>`;
  $("#cx").onclick=closeDialog;$("#cc").onclick=closeDialog;$("#cwhy").focus();
  $("#cform").onsubmit=async e=>{e.preventDefault();const why=$("#cwhy").value.trim();if(!why){toast("Say why it's being closed.");return}
    const p={id,why};if(run){p.line=run.line;p.qty=$("#cqty").value;p.scrap=$("#cscrap").value;p.rolls=$("#crolls").value}
    $("#cgo").disabled=true;const j=await guard(api("/api/scheduler/mo/close",p));
    if(j.ok){closeDialog();toast(j.msg||"Closed.");await load(true)}else if($("#cgo"))$("#cgo").disabled=false}}
async function reopenMO(id){const j=await guard(api("/api/scheduler/mo/close",{id,reopen:1}));
  if(j.ok){toast(j.msg||"Reopened.");await load(true)}else if(j.perm==="orders.close"||j.admin)openLogin(j.error,"orders.close")}
/* a number several filters share (AQ1251): which one this order is for */
const filterPick=(mo,id)=>(mo.filters||[]).length?`<select data-filterpid ${id?`id="${id}"`:""} aria-label="Which ${esc(mo.ordered||mo.part)} filter">
  <option value="">Which ${esc(mo.ordered||mo.part)}?</option>${mo.filters.map(f=>`<option value="${esc(f.pid)}" ${f.on?"selected":""}>${esc(f.name)}${f.cust?` · ${esc(f.cust)}`:""}</option>`).join("")}</select>`:"";
function openJobDialog(moId,op,pre){
  const mo=S.mos[moId];if(!mo)return;const k=jobKey(moId,op);const existing=S.jobs[k];
  const lines=S.cfg.machines.filter(m=>m.stage===op);
  if(!lines.length){toast(`There are no ${STAGES[op].short} lines. Add one on the Lines & Shifts page.`);return}
  const s1r=S.res[jobKey(moId,"s1")];
  const st={by:"start",machineId:existing?existing.machineId:lines[0].id,reqStart:existing?(existing.follow&&S.res[k]?S.res[k].start:existing.reqStart):0};
  if(!existing){const last=resultsFor(lines[0].id).reduce((x,r)=>Math.max(x,r.end),0);const nowR=Math.ceil(Date.now()/(15*MIN))*15*MIN;st.reqStart=Math.max(nowR,last,op!=="s1"&&s1r?s1r.end:0)}
  if(pre&&lines.some(m=>m.id===pre.machineId))Object.assign(st,pre);   // the choices made before logging in
  const item=mo.item;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="dlgt">
    <div class="hd"><div><h2 id="dlgt">${partHtml(mo)} · ${esc(STAGES[op].name)}</h2><div class="muted small">MO ${esc(mo.mo)}${item?` · ${esc(item.aq)} / ${esc(item.cust||"—")} · ${esc(item.cat)} · ${item.pleats} pleats`:" · not found in cost sheet"} · ${fmtN(mo.qty)} pcs${mo.due?` · due ${fmtD(mo.due)}`:""}</div></div><button class="btn ghost" id="dx" aria-label="Close">✕</button></div>
    ${S.res[k]&&S.res[k].passed&&!S.editLocked?`<div class="note lv-warning passbox"><span>Its planned time has gone by with <b>${fmtN(S.res[k].qty)}</b> still to make. It stays here until you decide.</span><button type="button" class="btn sm primary" id="dfwd">Move it forward</button><button type="button" class="btn sm" id="dran">Give it what ran</button></div>`:""}
    <div class="fieldrow">
      <label>Line<select id="dm">${lines.map(m=>`<option value="${m.id}" ${m.id===st.machineId?"selected":""}>${esc(m.name)}</option>`).join("")}</select></label>
    </div>
    <div class="planby" role="group" aria-label="Plan it by its start or its end">
      <div class="pb" data-by="start"><label class="check"><input type="radio" name="pby" value="start" ${st.by==="start"?"checked":""}> Requested start</label>
        <input type="datetime-local" id="ds" aria-label="Requested start" value="${toLocalInput(st.reqStart)}"><button type="button" class="btn sm" data-pick="start">Place start on the board</button></div>
      <div class="pb" data-by="end"><label class="check" title="The start is worked back from it"><input type="radio" name="pby" value="end" ${st.by==="end"?"checked":""}> Requested end</label>
        <input type="datetime-local" id="de" aria-label="Requested end" value="${st.reqEnd?toLocalInput(st.reqEnd):""}"><button type="button" class="btn sm" data-pick="end">Place end on the board</button></div>
    </div>
    ${(mo.filters||[]).length&&!S.editLocked?`<div class="fieldrow"><label>${esc(mo.ordered||mo.part)} is more than one filter. This order is for${filterPick(mo,"dfp")}</label></div>`:""}
    ${S.res[k]&&S.res[k].running?"":`<label class="check small" style="margin:2px 0 8px"><input type="checkbox" id="dhold" ${existing&&existing.follow===false?"checked":""}> Hold this start: don't move it up when the line gets ahead</label>`}
    <div id="dest"><div class="muted small">Working out the run…</div></div>
    <div class="foot">${existing&&!S.editLocked?`<button class="btn danger" id="dun">Unschedule</button>`:""}${S.editLocked?"":`<button class="btn" id="dsplit" title="${existing?"Split this run in two":"Make only part of it now"}">✂ Split${existing?"":" first"}</button>${S.res[k]&&canCrop(S.res[k])?`<button class="btn" id="dcrop" title="End it where the machine changed recipe, with what was really made">Crop to recipe</button>`:""}`}<span style="flex:1"></span><button class="btn" id="dc">Cancel</button><button class="btn primary" id="dok">${S.editLocked?"Log in to ":""}${existing?(S.editLocked?"change":"Save"):(S.editLocked?"schedule":"Schedule")}</button></div>
  </div></div>`;
  /* ticked: held. Unticked by hand: follows. Not touched: the server tells from where it's put */
  let holdSet=false;const hold=()=>{const h=$("#dhold");return h&&(h.checked||holdSet)?h.checked:undefined};
  if(st.hold!==undefined&&$("#dhold")){$("#dhold").checked=st.hold;holdSet=true}   // (back from picking a time on the board)
  if($("#dhold"))$("#dhold").onchange=()=>{holdSet=true;est()};
  /* one of the two is the planner's, the other is worked out from it and only shown */
  const mode=()=>{$("#ds").disabled=st.by!=="start";$("#de").disabled=st.by!=="end";$$(".planby .pb").forEach(x=>x.classList.toggle("on",x.dataset.by===st.by))};
  const end=()=>st.by==="end"&&st.reqEnd||undefined;
  mode();
  if($("#dfwd"))$("#dfwd").onclick=()=>{closeDialog();moveForward(k)};
  if($("#dran"))$("#dran").onclick=()=>openRan(0,k);
  if($("#dcrop"))$("#dcrop").onclick=()=>openCrop(k);
  let seq=0,estT=null;
  const est=()=>{clearTimeout(estT);estT=setTimeout(async()=>{
    const v=$("#ds").value;if(v&&st.by==="start")st.reqStart=fromInput(v);st.machineId=+$("#dm").value;
    const n=++seq;const j=await api("/api/scheduler/preview",{moId,op,machineId:st.machineId,reqStart:st.reqStart,reqEnd:end(),hold:hold()});
    if(n!==seq||!$("#dest"))return;const r=j.res,m=machineById(st.machineId);
    if(end()&&j.reqStart){st.reqStart=j.reqStart;$("#ds").value=toLocalInput(j.reqStart)}
    if(st.by==="start"&&r)$("#de").value=toLocalInput(r.end);   // when it's expected to end
    if(!r){$("#dest").innerHTML=`<div class="note bad">This line has no shifts assigned, so no end time can be estimated.</div>`;return}
    const deps=op==="s1"?STAGE_ORDER.filter(o=>o!=="s1"&&S.jobs[jobKey(moId,o)]).length:0;
    $("#dest").innerHTML=`<dl>
      <dt>Run speed</dt><dd>${fmtN(r.rate)}/hr <span class="muted">(${esc(r.basis)})</span></dd>
      <dt>Effective speed</dt><dd>${fmtN(r.eff)}/hr after ${m.downtime}% downtime</dd>
      <dt>Pieces to run</dt><dd>${fmtN(r.gross)} for ${fmtN(r.qty)} good at ${m.scrap}% scrap</dd>
      <dt>Changeover</dt><dd>${r.coMin?`${fmtDur(r.coMin)} · ${fmtDT(r.start)} → ${fmtDT(r.runStart)}`:"none (same part as the previous run)"}</dd>
      <dt>Run time</dt><dd>${fmtDur(r.runMin)} of shift time</dd>
      ${r.laborCost!=null?`<dt>Crew wages</dt><dd>${fmtMoney(r.laborCost)}${r.qty?` <span class="muted">(${fmtMoney(r.laborCost/r.qty,3)} per piece, base wages from the Labor Budget)</span>`:""}</dd>`:""}
      <dt>Estimated start</dt><dd>${fmtDT(r.start)}${r.coMin?` <span class="muted">(running from ${fmtDT(r.runStart)})</span>`:""}</dd>
      <dt>Estimated end</dt><dd class="big">${fmtDT(r.end)}</dd>
      ${j.pull?`<dt>Materials</dt><dd>${j.pull.materials.length?j.pull.materials.map(([w,v])=>`${esc(w)} <b>${esc(v)}</b>`).join(" · "):`<span class="muted">none in the Filter catalog</span>`}</dd>
      <dt>Tooling</dt><dd>${j.pull.tooling.length?j.pull.tooling.map(g=>`${esc(g.label)} <b>${g.items.map(i=>esc(i.name)).join(", ")||"—"}</b>`).join(" · "):`<span class="muted">${({off:"asset database not connected",noquery:"tooling lookup not set up",error:"asset database didn't answer"})[j.pull.toolSrc]||"none listed"}</span>`}</dd>`:""}</dl>
      ${j.endNote?`<div class="note ${r.end>(end()||r.end)+MIN?"lv-warning":""}">${esc(j.endNote)}</div>`:""}${r.overlap?`<div class="note" style="background:var(--accent-soft);color:var(--accent)">Runs alongside Stage 1${r.paced?", paced so it never runs out of Stage 1 parts":""}. Stage 1 finishes ${fmtDT(j.s1End||r.start)}.</div>`:""}${issueNotes(r)}${deps?`<div class="note">Downstream stages for this order will move to follow the new Stage 1 end time.</div>`:""}${m.stage==="s1"?`<div class="note" style="background:var(--accent-soft);color:var(--accent)">Saving updates the ${esc(m.name)} queue on the Operator Kiosk.</div>`:""}`;
  },150)};
  est();
  if($("#dfp"))$("#dfp").onchange=async()=>{const keep={...st};await putMO({id:moId,filterPid:$("#dfp").value});openJobDialog(moId,op,keep)};
  $("#dm").onchange=est;$("#ds").oninput=est;
  $("#de").oninput=()=>{st.reqEnd=$("#de").value?fromInput($("#de").value):null;if(st.reqEnd)est()};
  $$("input[name=pby]").forEach(x=>x.onchange=()=>{st.by=x.value;st.reqEnd=st.by==="end"&&$("#de").value?fromInput($("#de").value):null;mode();$(st.by==="end"?"#de":"#ds").focus();est()});
  $$("[data-pick]").forEach(x=>x.onclick=()=>{const v=$("#ds").value;if(v&&st.by==="start")st.reqStart=fromInput(v);st.machineId=+$("#dm").value;st.hold=hold();
    startPick(x.dataset.pick,op,mo.mo,got=>openJobDialog(moId,op,!got?{...st}:x.dataset.pick==="end"?{...st,by:"end",machineId:got.machineId,reqEnd:got.t}:{...st,by:"start",reqEnd:null,machineId:got.machineId,reqStart:got.t}))});
  if($("#dsplit"))$("#dsplit").onclick=()=>existing?openSplitDialog(moId,op):openPreSplit(moId,op);
  const close=()=>closeDialog();$("#dx").onclick=close;$("#dc").onclick=close;
  $("#scrim").onclick=e=>{if(e.target.id==="scrim")close()};
  $("#dok").onclick=async()=>{const v=$("#ds").value;if(v&&st.by==="start")st.reqStart=fromInput(v);st.machineId=+$("#dm").value;
    if(st.by==="end"&&!end()){toast("Enter the requested end, or plan it by its start.");return}
    const again=()=>openJobDialog(moId,op,{...st,hold:hold()});
    if(S.editLocked){openLogin("Log in to change the schedule.",null,again);return}
    $("#dok").disabled=true;const r=await putJob({moId,op,machineId:st.machineId,reqStart:st.reqStart,reqEnd:end(),hold:hold()});
    if(r.ok){if($("#dok"))close();toast(r.note||(existing?"Schedule updated.":"Scheduled."))}else if(r.login)openLogin(null,null,again);else if($("#dok"))$("#dok").disabled=false};
  if(existing&&$("#dun"))$("#dun").onclick=async()=>{
    if(op==="s1"){const dn=STAGE_ORDER.filter(o=>o!=="s1"&&S.jobs[jobKey(moId,o)]);if(dn.length){const b=$("#dun");if(!b.dataset.sure){b.dataset.sure="1";b.textContent=`Also unschedule ${dn.length} later stage${dn.length>1?"s":""}?`;return}close();const r=await delJob(k,true);if(r.ok)toast(r.note||"Unscheduled.");return}}
    close();const r=await delJob(k);if(r.ok)toast(r.note||"Unscheduled.")};
  $("#dm").focus();
}

/* ---------- a start or an end picked on the board ---------- */
/* The window closes, a line follows the pointer over this stage's rows ("Place end here"), and a click gives its time
   and row to done({t, machineId}); Esc or Cancel gives done(null). It catches on a recipe line when it comes close. */
function startPick(kind,op,no,done){
  if(PICK)PICK.stop();closeDialog();hidePop();
  const word=kind==="end"?"end":"start",bar=document.createElement("div");
  bar.className="pickbar";bar.setAttribute("role","status");
  bar.innerHTML=`<span>Click the time MO <b>${esc(no)}</b> should ${word}. You can scroll the board first.</span><button type="button" class="btn sm">Cancel (Esc)</button>`;
  document.body.appendChild(bar);document.body.classList.add("picking");
  const line=document.createElement("div");line.className="pickline";line.innerHTML="<span></span>";
  const at=e=>{const tr=e.target.closest&&e.target.closest(".g-track[data-m]");if(!tr||!TMAP)return null;
    const m=machineById(+tr.dataset.m);if(!m||m.stage!==op)return {wrong:1};
    const x=e.clientX-tr.getBoundingClientRect().left,sn=SCALES[S.view.scale].snap;let t=Math.round(TMAP.t(x)/sn)*sn;
    const near=(RX.marks[tr.dataset.m]||[]).map(([k,rx])=>({k,rx,d:Math.abs(X(k,TMAP.a,TMAP.px)-x)})).sort((p,q)=>p.d-q.d)[0],rx=near&&near.d<=8?near:null;
    if(rx)t=Math.floor(rx.k/MIN)*MIN;
    return {tr,t,machineId:m.id,rx}};
  const move=e=>{const p=at(e);if(!p||p.wrong){line.remove();return}
    const g=p.tr.closest(".g");if(line.parentNode!==g)g.appendChild(line);
    line.style.left=`calc(var(--labw) + ${X(p.t,TMAP.a,TMAP.px)}px)`;line.firstChild.style.top=p.tr.parentNode.offsetTop+4+"px";line.classList.toggle("flip",e.clientX>innerWidth-300);
    line.firstChild.textContent=`Place ${word} here · ${fmtDT(p.t)}${p.rx?` · changed to ${p.rx.rx}`:""}`};
  const stop=()=>{document.removeEventListener("pointermove",move);document.removeEventListener("click",click,true);document.removeEventListener("keydown",key,true);
    document.removeEventListener("dragstart",noDrag,true);bar.remove();line.remove();document.body.classList.remove("picking");PICK=null};
  const click=e=>{if(!e.target.closest(".gwrap"))return;e.preventDefault();e.stopPropagation();   // (the toolbar still works while picking)
    const p=at(e);if(!p)return;if(p.wrong){toast(`${STAGES[op].short} work can only go on a ${STAGES[op].short} line.`);return}
    stop();done({t:p.t,machineId:p.machineId})};
  const key=e=>{if(e.key==="Escape"){e.preventDefault();e.stopPropagation();stop();done(null)}},noDrag=e=>{e.preventDefault();e.stopPropagation()};
  document.addEventListener("pointermove",move);document.addEventListener("click",click,true);document.addEventListener("keydown",key,true);document.addEventListener("dragstart",noDrag,true);
  bar.querySelector("button").onclick=()=>{stop();done(null)};
  PICK={stop};
}

/* ---------- crop a run to the time between two recipe changes (scheduler/unassigned.py runCrop) ---------- */
async function openCrop(k){
  const j=await api("/api/scheduler/crop?key="+encodeURIComponent(k));if(!j.ok)return;
  const best=j.rows.reduce((b,w)=>{const o=Math.min(w.end,S.res[k]?.end||w.end)-Math.max(w.start,j.start);return w.free&&(!b||o>b.o)?{w,o}:b},null)?.w;
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><form class="dlg" id="cropf" role="dialog" aria-modal="true" aria-labelledby="crt" style="width:min(640px,100%)">
    <div class="hd"><div><h2 id="crt">Crop MO ${esc(j.mo)} to a recipe</h2><div class="muted small">${esc(j.part)} on ${esc(j.line)} · ${fmtN(j.left)} still to make</div></div><button type="button" class="btn ghost" id="crx" aria-label="Close">✕</button></div>
    ${best?`<fieldset class="splitopts"><legend class="small muted">It ran between these changes</legend>${j.rows.map(w=>`<label class="opt"><input type="radio" name="w" value="${w.start}" ${w===best?"checked":""} ${w.free?"":"disabled"}><span><b>${esc(w.recipe)} · ${w.free?`${fmtN(w.free)} made`:"nothing without an MO"}</b><small>${fmtDT(w.start)} → ${fmtDT(w.end)}${w.all>w.free?` · ${fmtN(w.all-w.free)} more are on other MOs`:""}</small></span></label>`).join("")}</fieldset>`:`<p>What it ran is on it already, up to where ${esc(j.line)} changed recipe${j.on?` (it's on <b>${esc(j.on)}</b> now)`:""}. What should happen to the <b>${fmtN(j.left)}</b> still to make?</p>`}
      <fieldset class="splitopts"><legend class="small muted">The rest of the order</legend>
        <label class="opt"><input type="radio" name="rest" value="next" checked><span><b>Next on ${esc(j.line)}</b><small>After what it's running now.</small></span></label>
        <label class="opt"><input type="radio" name="rest" value="hold"><span><b>Off the board for now</b><small>Put it back when you're ready.</small></span></label></fieldset>
      <p class="muted small" id="crsum"></p><div class="note lv-warning" id="crask" hidden></div>
    <div class="foot"><span style="flex:1"></span><button type="button" class="btn" id="crc">Cancel</button><button class="btn primary" id="crgo">${best?"Crop":"Save"}</button></div></form></div>`;
  $("#crx").onclick=$("#crc").onclick=closeDialog;const f=$("#cropf");let sure="";
  const sum=()=>{const w=j.rows.find(x=>String(x.start)===f.w?.value);if(w&&$("#crsum"))$("#crsum").textContent=`${fmtN(w.free)} go to MO ${j.mo} as what ran. About ${fmtN(Math.max(0,j.left-w.free))} are left.`};
  if(best){sum();f.onchange=()=>{sure="";$("#crask").hidden=true;$("#crgo").textContent="Crop";sum()}}
  f.onsubmit=async e=>{e.preventDefault();$("#crgo").disabled=true;
    const x=await guard(api("/api/scheduler/ran/assign",{key:k,...(best?{start:+f.w.value}:{}),rest:f.rest.value,rxOk:sure}));
    if(x.ok){closeDialog();toast(x.msg);await load(true);return}
    if(!$("#crgo"))return;$("#crgo").disabled=false;if(x.confirm){setSync(true);sure="1";$("#crgo").textContent=x.confirm.yes;$("#crask").textContent=x.error;$("#crask").hidden=false}};
}

/* ---------- what a finished run was ---------- */
async function openRanInfo(key){
  const j=await api("/api/scheduler/ran/info?key="+encodeURIComponent(key));if(!j.ok)return;
  const o=j.order,row=(k,v)=>v?`<dt>${k}</dt><dd>${v}</dd>`:"",mins=j.downs.reduce((s,d)=>s+d.min,0);
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="rit" style="width:min(640px,100%)">
    <div class="hd"><div><h2 id="rit">${partHtml(j)} on ${esc(j.line)}</h2><div class="muted small">MO ${esc(j.mo)} · ${j.live?"running now":"already ran"}</div></div><button type="button" class="btn ghost" id="rix" aria-label="Close">✕</button></div>
    <dl>
      ${row("When",`${fmtDT(j.start)} → ${j.live?"now":fmtDT(j.end)}`)}
      ${row("Made",`<b>${fmtN(j.made)}</b> <span class="muted">(${fmtN(j.good)} good, ${fmtN(j.scrap)} scrap)</span>`)}
      ${row("Scrap by reason",j.scrapBy.map(([k,n])=>`${esc(k)} ${fmtN(n)}`).join(" · "))}
      ${row("Operator",esc(j.operator||"Nobody logged in")+(j.shift?` <span class="muted">· ${esc(j.shift)}</span>`:""))}
      ${row("Recipe",j.recipes.length?j.recipes.map(esc).join(", "):`<span class="muted">not reported</span>`)}
      ${row("Downtime",j.downs.length?`${fmtDur(mins)} <span class="muted">(${j.downs.slice(0,5).map(d=>`${esc(d.why)} ${fmtDur(d.min)}`).join(" · ")}${j.downs.length>5?" · …":""})</span>`:"none recorded")}
      ${row("QC checks",j.qc.n?`${j.qc.n}${j.qc.failed?`, <span class="bad">${j.qc.failed} failed</span>`:", all passed"}`:"none")}
      ${row("Rolls used",j.rolls!=null?String(j.rolls):"")}
      ${o?row("Whole order",`${fmtN(o.qty)} ordered · ${fmtN(o.made)} made · ${o.open?`${fmtN(o.left)} left`:"closed"}${o.due?` · due ${fmtD(o.due)}`:""}`):row("Whole order",`<span class="muted">this MO isn't on file any more</span>`)}
    </dl>
    ${j.runs.length>1?`<h3>Every run of this MO</h3><div class="tablewrap" style="max-height:30vh;overflow:auto"><table><thead><tr><th>Line</th><th>When</th><th class="n">Made</th><th class="n">Scrap</th></tr></thead><tbody>
      ${j.runs.map(r=>`<tr${r.key===j.key?' class="me"':""}><td>${esc(r.line)}</td><td>${fmtDT(r.start)} → ${fmtDT(r.end)}</td><td class="n">${fmtN(r.made)}</td><td class="n">${fmtN(r.scrap)}</td></tr>`).join("")}</tbody></table></div>`:""}
    <div class="foot">${j.edit?`<a class="btn" href="${esc(j.edit)}">Correct this run</a>`:""}${j.log?`<a class="btn" href="${esc(j.log)}">Shift log</a>`:""}<span style="flex:1"></span>${o&&S.jobs[jobKey(o.id,"s1")]?`<button type="button" class="btn" id="rio">What's still planned</button>`:""}<button type="button" class="btn primary" id="ric">Close</button></div></div></div>`;
  $("#rix").onclick=$("#ric").onclick=closeDialog;$("#scrim").onclick=e=>{if(e.target.id==="scrim")closeDialog()};
  if($("#rio"))$("#rio").onclick=()=>openJobDialog(o.id,"s1");$("#ric").focus();
}

/* ---------- ran without an MO ---------- */
/* What the machines made with no MO on them (scheduler/unassigned.py), each given to its MO here */
async function openRan(days,forJob){   // forJob: for one run the line went past, on its line and back to when it was planned
  const fj=S.jobs[forJob],fr=S.res[forJob],fmo=fj&&S.mos[fj.moId],fline=fr&&machineById(fr.machineId)?.name;
  if(fr&&!days)days=[1,3,7,14,30].find(d=>Date.now()-d*24*HOUR<=fr.start)||30;
  days=days||S.view.ranDays||7;if(!forJob){S.view.ranDays=days;saveView()}
  const head=`<div class="hd"><div><h2 id="rant">Ran without an MO${fmo?` · for MO ${esc(fmo.mo)} on ${esc(fline)}`:""}</h2><div class="muted small">What each machine made with no MO on it, by recipe, and what was counted to an MO while the machine was on another filter's recipe. Give each to its MO: it shows on the board as what ran, and counts to that MO.</div></div><button type="button" class="btn ghost" id="ranx" aria-label="Close">✕</button></div>`;
  const shell=x=>{$("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="rant" id="randlg" style="width:min(980px,100%)">${head}${x}</div></div>`;$("#ranx").onclick=closeDialog};
  shell(`<p class="muted small">Reading the machines' records…</p>`);
  const j=await api(`/api/scheduler/ran?days=${days}`);if(!$("#randlg"))return;
  if(!j.ok){closeDialog();return}
  const span=r=>r.start?`${fmtDT(r.start)} → ${r.live?"now":r.end?fmtDT(r.end):""}`:"";
  const form=(k,r,mos)=>S.editLocked?`<span class="muted small">Log in to assign</span>`:`<form class="ranform" data-k="${k}"><input name="mo" list="ranl${k}" required maxlength="40" placeholder="MO number" aria-label="MO for ${esc(r.recipe||r.number||"")} on ${esc(r.line)}" value="${mos.length===1?esc(mos[0].number):""}">
    <datalist id="ranl${k}">${mos.map(m=>`<option value="${esc(m.number)}">${esc(m.part)}${m.due?` · due ${esc(m.due)}`:""}</option>`).join("")}</datalist><button class="btn sm primary">Assign</button>${r.number&&!r.live?`<button type="button" class="btn sm" data-clear title="Take it off this list without an MO. Its records stay in the history; it counts to no order.">Clear</button>`:""}<span class="small ranask" hidden></span></form>`;
  const no=x=>`<b>${esc(x)}</b>`;
  const rows=[...j.wrong.map((r,i)=>({r,k:"w"+i,html:`<td class="mono">${esc(r.recipe)}</td><td>${esc(r.part||"—")}<div class="small bad">Counted to ${no(r.moPart)} · MO ${esc(r.mo)}</div></td>`,mos:r.mos,
      note:r.live?"Running now: use Wrong MO? Change it on the kiosk.":""})),
    ...j.held.map((r,i)=>({r:{...r,live:true},k:"h"+i,html:`<td class="mono">${esc(r.recipe||"not reported")}</td><td>${esc(r.part||"—")}</td>`,mos:[],note:"Waiting for the next MO to be picked on the kiosk: it goes to that one."})),
    ...j.floor.map((r,i)=>({r,k:"f"+i,html:`<td class="mono">${esc(r.number)}</td><td>${esc(r.part)}</td>`,mos:[]})),
    ...j.rows.map((r,i)=>({r,k:"r"+i,html:`<td class="mono">${esc(r.recipe||"not reported")}</td><td>${esc(r.part||"—")}</td>`,mos:r.mos}))]
    .filter(x=>!fmo||x.r.line===fline).map(x=>fmo?{...x,mos:[{number:fmo.mo,part:fmo.part}]}:x);
  shell(`<div class="fieldrow"><label>Show the last<select id="rand">${[1,3,7,14,30].map(d=>`<option value="${d}" ${d===days?"selected":""}>${d===1?"day":d+" days"}</option>`).join("")}</select></label></div>
    ${rows.length?`<div class="tablewrap" style="max-height:60vh;overflow:auto"><table class="t ran"><thead><tr><th>Line</th><th>Recipe or number typed</th><th>Filter</th><th>When</th><th class="n">Made</th><th>MO</th></tr></thead><tbody>
      ${rows.map(({r,k,html,mos,note})=>`<tr><td>${esc(r.line)}</td>${html}<td class="nw">${span(r)}</td><td class="n"><b class="mono">${fmtN(r.made)}</b></td><td>${note?`<span class="muted small">${note}</span>`:form(k,r,mos)}</td></tr>`).join("")}</tbody></table></div>`
      :`<div class="empty"><b>Nothing ran without an MO${fmo?" on "+esc(fline):""}</b>in that time.${fmo?" If it did run then, its count is on another MO: Supervisor › MO runs shows which, and Edit moves it.":""}</div>`}
    ${fmo?`<p class="small"><button type="button" class="btn sm" id="ranall">Show every line</button></p>`:""}
    ${j.small?`<p class="muted small">${j.small} short stretch${j.small===1?"":"es"} of a few filters, ${fmtN(j.smallMade)} in all, ${j.small===1?"isn't":"aren't"} listed.</p>`:""}`);
  $("#rand").onchange=e=>openRan(+e.target.value,forJob);
  if($("#ranall"))$("#ranall").onclick=()=>openRan(days);
  $$(".ranform").forEach(f=>{const {r}=rows.find(x=>x.k===f.dataset.k),ask=f.querySelector(".ranask"),btn=f.querySelector("button");
    const clr=f.querySelector("[data-clear]");
    if(clr)clr.onclick=async()=>{if(!clr.dataset.sure){clr.dataset.sure="1";clr.textContent="Clear it: sure?";return}
      clr.disabled=true;const x=await guard(api("/api/scheduler/ran/assign",{id:r.id,clear:1}));if(x.ok){toast(x.msg);await load(true);openRan(days,S.res[forJob]?forJob:undefined)}else clr.disabled=false};
    f.mo.oninput=()=>{delete f.dataset.ok;btn.textContent="Assign";ask.hidden=true};
    f.onsubmit=async e=>{e.preventDefault();btn.disabled=true;
      const x=await guard(api("/api/scheduler/ran/assign",{...(r.id?{id:r.id}:{line:r.line,start:r.start,from:r.from}),mo:f.mo.value.trim(),rxOk:f.dataset.ok?"1":""}));
      if(x.ok){toast(x.msg);await load(true);openRan(days,S.res[forJob]?forJob:undefined);return}
      btn.disabled=false;if(x.confirm){setSync(true);f.dataset.ok="1";btn.textContent=x.confirm.yes;ask.textContent=x.error;ask.hidden=false}}});
}

/* ---------- split a run in two ---------- */
function openSplitDialog(moId,op){
  const mo=S.mos[moId];if(!mo)return;const k=jobKey(moId,op),r1=S.res[k],j1=S.jobs[k];if(!j1)return;
  const k2=`${k}__2`,r2=S.res[k2],sp=r1&&r1.parts>1?r1.split:null;
  const total=op==="s1"?Math.max(0,mo.qty-(mo.net??mo.produced??0)):mo.qty;
  const mid=r1?Math.round(((r1.runStart+r1.end)/2)/(15*MIN))*15*MIN:Date.now();
  const mode=sp?sp.mode:"time";
  /* the later stages still planned in full on the board: offered to split the same way, the server works out how many */
  const later=STAGE_ORDER.slice(STAGE_ORDER.indexOf(op)+1).filter(o=>{const j=S.jobs[jobKey(moId,o)];return j&&!(j.split&&j.split.mode)});
  $("#layer").innerHTML=`<div class="scrim" id="scrim"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="dlgt">
    <div class="hd"><div><h2 id="dlgt">Split ${partHtml(mo)} · ${esc(STAGES[op].name)}</h2><div class="muted small">MO ${esc(mo.mo)} · ${fmtN(total)} to make${r1?` · on ${esc(machineById(r1.machineId)?.name||"")}, ${fmtDT(r1.runStart)} → ${fmtDT(r1.end)}`:""}</div></div><button class="btn ghost" id="dx" aria-label="Close">✕</button></div>
    <p class="muted small" style="margin:0 0 10px">Part 1 stays where it is and stops as set here. Part 2 makes the rest: it starts right after part 1 on the same line, and you can drag it to any time or line.</p>
    <fieldset class="splitopts">
      <label class="opt"><input type="radio" name="sm" value="time" ${mode==="time"?"checked":""}><span><b>At a time of day</b><small>Part 1 stops then; part 2 makes what's left.</small><input type="datetime-local" id="sat" value="${toLocalInput(sp&&sp.at||mid)}"></span></label>
      ${op==="s1"?`<label class="opt"><input type="radio" name="sm" value="operator" ${mode==="operator"?"checked":""}><span><b>When the operator ends the MO</b><small>Part 1 runs until it's ended at the kiosk; part 2 makes whatever is left then.</small></span></label>`:""}
      <label class="opt"><input type="radio" name="sm" value="qty" ${mode==="qty"?"checked":""}><span><b>By quantity</b><small>Part 1 makes this many; part 2 makes the rest.</small><input type="number" id="sqty" min="1" max="${Math.max(1,Math.floor(total)-1)}" step="1" value="${sp&&sp.qty?Math.round(sp.qty):Math.round(total/2)}"></span></label>
    </fieldset>
    ${later.length?`<div class="splitopts" id="salsorow" style="margin-top:8px"><label class="opt"><input type="checkbox" id="salso" checked><span><b>Split the later stages too</b><small>${later.map(o=>{const r=S.res[jobKey(moId,o)];return `${esc(STAGES[o].name)}${r?` on ${esc(machineById(r.machineId)?.name||"")}`:""}`}).join(", ")}: each makes what part 1 leaves ready, and the rest goes where this rest goes.</small></span></label></div>`:""}
    ${r2?`<div class="note">Now: part 1 ${r1.rest?"":fmtN(r1.qty)+" pcs"} ${fmtDT(r1.start)} → ${fmtDT(r1.end)}; part 2 ${r2.rest?"the rest once part 1 ends":fmtN(r2.qty)+" pcs"} on ${esc(machineById(r2.machineId)?.name||"")} ${fmtDT(r2.start)}${r2.rest?"":" → "+fmtDT(r2.end)}.</div>`:""}
    <div class="foot">${r2?`<button class="btn danger" id="smerge">Undo the split</button>${sp&&sp.mode!=="operator"?`<button class="btn" id="spark" title="Take part 2 off the board until you decide when to make it (Orders › On hold)">Park the rest</button>`:""}`:""}<span style="flex:1"></span><button class="btn" id="dc">Cancel</button>${r2?"":`<button class="btn" id="ssplitpark" title="Part 1 runs as set here; the rest goes to Orders › On hold until you decide when to make it">Split and park the rest</button>`}<button class="btn primary" id="sok">${r2?"Save":"Split"}</button></div>
  </div></div>`;
  const close=()=>closeDialog();$("#dx").onclick=close;$("#dc").onclick=close;$("#scrim").onclick=e=>{if(e.target.id==="scrim")close()};
  $$(".splitopts input[type=datetime-local],.splitopts input[type=number]").forEach(x=>x.addEventListener("focus",()=>{x.closest(".opt").querySelector("input[type=radio]").checked=true}));
  const go=async park=>{const m=$(".splitopts input[name=sm]:checked").value;
    const body={key:k,mode:m};if(m==="time"){const v=$("#sat").value;if(!v){toast("Pick the time part 1 stops.");return}body.at=fromInput(v)}
    if(m==="qty")body.qty=+$("#sqty").value;
    if(park)body.park=true;
    if($("#salso")&&$("#salso").checked&&m!=="operator")body.also=true;
    const r=await guard(api("/api/scheduler/job/split",body));if(!r.ok){toast(r.error||"Couldn't split.");return}
    close();await load();toast((park?"Split. The rest is on hold: Orders › On hold.":r2?"Split changed.":"Split: part 2 is right after part 1. Drag it anywhere.")+((r.also||[]).length?` Also split: ${r.also.join(", ")}.`:""))};
  if($("#salsorow"))$(".splitopts").addEventListener("change",()=>{$("#salsorow").hidden=$(".splitopts input[name=sm]:checked").value==="operator"});
  $("#sok").onclick=()=>go(false);if($("#ssplitpark"))$("#ssplitpark").onclick=()=>go(true);
  if(r2)$("#smerge").onclick=async()=>{close();await guard(api("/api/scheduler/job/merge",{key:k}));await load();toast("Back to one run.")};
  if($("#spark"))$("#spark").onclick=async()=>{const r=await guard(api("/api/scheduler/job/park",{key:k}));if(!r.ok){toast(r.error||"Couldn't park it.");return}
    close();await load();toast("The rest is on hold: Orders › On hold.")};
}

/* ---------- Labor Budget plan ---------- */
function ordinal(n){return n+(n===1?"st":n===2?"nd":n===3?"rd":"th")}
function fmtMoney(v,d=2){return "$"+Number(v||0).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d})}
const SHOW_LABOR=false;   // the Labor Budget plan panel is hidden on Lines & Shifts for now (crews and costs still apply)
function laborSection(c){
  const L=S.labor||{lines:{}},lead=!!(S.me&&S.me.lead);
  const head=`<label class="check"><input type="checkbox" id="uselabor" ${c.useLabor!==false?"checked":""}> Use the Labor Budget plan for crews and crew cost. Working days, holidays and changed shift times come from the plant calendar (Schedule); each line runs the shifts ticked for it above</label>`;
  let body;
  if(c.useLabor===false)body=`<p class="small muted">Turned off: every line runs all the shifts ticked above, on the shifts' own days.</p>`;
  else if(!L.on)body=`<p class="small muted">No Labor Budget plan is saved yet. A shift lead can build one in <a href="/labor/">Labor Budget</a>; lines with the same name there are linked automatically.</p>`;
  else{
    const rows=c.machines.map(m=>{const lab=L.lines[m.id];
      if(!lab)return `<tr><td>${esc(m.name)}</td><td colspan="${c.shifts.length+1}" class="muted">Not in the labor plan (no line named "${esc(m.name)}"), so it runs all its shifts.</td></tr>`;
      return `<tr><td>${esc(m.name)}</td><td>${esc(lab.line)}</td>${c.shifts.map(sh=>{const x=lab.shifts[String(sh.id)];
        if(!x)return `<td class="muted">not this line's shift</td>`;
        return x.staffed?`<td>${ordinal(x.n)}: crew ${x.crew}${x.filled<x.crew?` <span class="muted">(${x.filled} named)</span>`:""}${lead&&x.costPerHour!=null?`<br><span class="muted small">${fmtMoney(x.costPerHour)}/h base wages</span>`:""}</td>`
          :`<td><span class="late">${ordinal(x.n)}: no crew</span><br><span class="muted small">still runs: add a crew in the Labor Budget</span></td>`}).join("")}</tr>`}).join("");
    body=`<div class="tablewrap"><table><thead><tr><th>Line</th><th>Labor plan line</th>${c.shifts.map((sh,i)=>`<th>${esc(sh.name)} <span class="muted small">(plan shift ${i+1})</span></th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
      <p class="small muted" style="margin-top:8px">Shifts are matched to the plan's shift numbers by their order below (first shift = plan shift 1). The work calendar and crews update as soon as the Labor Budget is saved.${lead?" Crew wages on each run are straight-time base wages: no overtime, raises or benefits.":""}</p>`}
  return `<div class="page-head"><div><h3>Labor Budget plan</h3></div></div><div class="stack" style="gap:8px;margin-bottom:22px">${head}${body}</div>`;
}

/* ---------- lines & shifts page ---------- */
function weeklyMinutes(m){let t=0;for(const sh of S.cfg.shifts){if(!(m.shifts||[]).includes(sh.id))continue;t+=shiftWorkMin(sh,m)*(sh.days||[]).length}return t}
const thruLunch=(m,sh)=>!!(m&&(m.lunchShifts||[]).includes(sh.id));
const hasLunch=sh=>(sh.breaks||[]).some(b=>/lunch/i.test(b.label||""));
function shiftWorkMin(sh,m){const s0=hm(sh.start);let L=(hm(sh.end)-s0+1440)%1440||1440;let br=0;for(const b of sh.breaks||[])if(!(thruLunch(m,sh)&&/lunch/i.test(b.label||"")))br+=(hm(b.end)-hm(b.start)+1440)%1440;return Math.max(0,L-br)}
function renderLines(){
  const c=S.cfg;
  const rows=c.machines.map((m,i)=>{
    const wk=weeklyMinutes(m),diff=(S.labor&&S.labor.diff||{})[m.id]||[];
    return `<tr data-i="${i}">
      <td><b>${esc(m.name)}</b>${diff.length?`<div class="budget-diff" title="The Labor Budget plans this line differently. This page is what the suite runs; change the budget to match if it should.">⚠ ${diff.map(esc).join("<br>")}</div>`:""}</td>
      <td><select data-f="stage" id="ms-${m.id}" aria-label="Stage" ${(S.shiftOn||[]).includes(m.id)?"disabled":""}>${STAGE_ORDER.map(s=>`<option value="${s}" ${m.stage===s?"selected":""}>${STAGES[s].name}</option>`).join("")}</select>${(S.shiftOn||[]).includes(m.id)?`<div class="small muted" style="margin-top:3px;max-width:190px">Someone is logged in on ${esc(m.name)} or an MO is running there. End the shift on the Operator Kiosk to change the stage.</div>`:""}</td>
      <td>${m.stage!=="s1"&&m.unit==="mms"?`<span class="small">Belt speed ÷ (filter ${m.travel==="len"?"length":"width"} + ${m.gap} mm gap)</span>`:`<select data-f="mode" id="mm-${m.id}" aria-label="Speed basis">${(S.modes[m.stage]||[]).map(([v,l])=>`<option value="${v}" ${m.mode===v?"selected":""}>${l}</option>`).join("")}</select>`}</td>
      <td class="n">${m.stage==="s1"||m.unit==="mms"?`<span class="num">${m.ppm}</span> <span class="muted small">${({ppm:"PPM",mms:"mm/s",pcs:"parts/min"})[m.unit]||"PPM"}</span>`:`<input type="number" min="1" step="1" data-f="rate" id="mr-${m.id}" value="${m.rate}" aria-label="Filters per hour"> <span class="muted small">/hr</span>`}</td>
      <td class="n"><input type="number" min="0" max="90" step="0.1" data-f="scrap" id="msc-${m.id}" value="${m.scrap}" aria-label="Scrap percent"></td>
      <td class="n"><input type="number" min="0" max="90" step="0.1" data-f="downtime" id="mdt-${m.id}" value="${m.downtime}" aria-label="Downtime percent"></td>
      <td class="n num">${m.changeover} min</td>
      <td><div class="shifts-cell">${c.shifts.map(sh=>{const on=(m.shifts||[]).includes(sh.id);return `<div class="shiftpick"><label><input type="checkbox" data-shift="${esc(sh.id)}" ${on?"checked":""}>${esc(sh.name)}</label>${on&&hasLunch(sh)?`<label class="thru" title="Relief cover keeps this line running during ${esc(sh.name)}'s lunch, so runs don't pause for it"><input type="checkbox" data-lunch="${esc(sh.id)}" ${thruLunch(m,sh)?"checked":""}>through lunch</label>`:""}</div>`}).join("")||`<span class="muted small">No shifts</span>`}</div></td>
      <td class="n num">${(wk/60).toFixed(1)} h<br><span class="muted small">${(wk/60*(1-m.downtime/100)).toFixed(1)} h net</span></td></tr>`}).join("");
  const shifts=c.shifts.map((sh,i)=>{
    const s0=hm(sh.start);let L=(hm(sh.end)-s0+1440)%1440||1440;
    const brs=(sh.breaks||[]).map(b=>{const o=(hm(b.start)-s0+1440)%1440,l=(hm(b.end)-hm(b.start)+1440)%1440;return `<i style="left:${o/L*100}%;width:${l/L*100}%;background:repeating-linear-gradient(135deg,var(--off-stripe) 0 3px,var(--line) 3px 6px)"></i>`}).join("");
    return `<div class="card shift">
      <div class="hd"><b>${esc(sh.name)}</b></div>
      <div class="small">${esc(sh.start)} – ${esc(sh.end)} · ${DOW.filter((d,k)=>(sh.days||[]).includes(k)).join(", ")||"no days"}</div>
      <div class="timeline" aria-hidden="true"><i style="left:0;right:0;background:var(--accent-soft)"></i>${brs}</div>
      <div class="small muted">${(L/60).toFixed(2).replace(/\.?0+$/,"")} h on site · <b class="num" style="color:var(--fg)">${(shiftWorkMin(sh)/60).toFixed(2).replace(/\.?0+$/,"")} h</b> running</div>
      <div class="small muted">${(sh.breaks||[]).map(b=>`${esc(b.label)} ${esc(b.start)}–${esc(b.end)}`).join(" · ")||"No breaks"}</div></div>`}).join("");
  $("#main").innerHTML=`
  <div class="page-head"><div><h2>Lines &amp; Shifts</h2><p class="sub">Machine speeds, scrap, downtime and changeovers drive every run length on the schedule. Stage 1 speed comes from the cost sheet's pleats per minute divided by the part's pleat count. Stage 1 lines are the pleaters with an Operator Kiosk; their feeds, colors and training are set in the kiosk's Admin page.</p></div>
  <a class="btn" href="/maintenance/machine-setup/">Machines in Maintenance</a></div>
  <p class="small muted" style="margin:-6px 0 12px">Each line's name, rated speed and changeover minutes, and adding or removing a line, are in <a href="/maintenance/machine-setup/">Maintenance › Machines</a>. The shifts are on the <a href="/schedule/">Plant Calendar</a>. This page sets how the Scheduler plans each line.</p>
  <div class="tablewrap"><table><thead><tr><th>Line</th><th>Stage</th><th>Speed basis</th><th class="n">Speed / fallback</th><th class="n">Scrap %</th><th class="n">Downtime %</th><th class="n">Changeover min</th><th title="Tick the shifts a line runs; on each, tick through lunch if relief cover keeps it running during that shift's lunch">Shifts · through lunch</th><th class="n">Hours / week</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
  <p class="small muted" style="margin:8px 0 22px">Sheet-based lines fall back to the speed shown when a part has no rate on the cost sheet. Scrap adds extra pieces to every run; downtime slows the effective speed.</p>
  <div class="stack" style="gap:6px;margin-bottom:22px"><label class="check"><input type="checkbox" id="cofirst" ${c.coFirst!==false?"checked":""}> Include a changeover before the first run on each line</label><label class="check"><input type="checkbox" id="cosame" ${c.coSamePart?"checked":""}> Apply changeover time even when the next run is the same part</label><label class="check" title="For each line and part-to-part change with 3 or more finished changeovers in the last 180 days, plan the median of how long they really took (Supervisor › Changeovers › Report)"><input type="checkbox" id="cohist" ${c.coHistory?"checked":""}> Use how long changeovers really took (each line's part-to-part history, when there is enough)</label><label class="check" title="A part with 3 or more runs in the last 180 days, on any line, is planned at the rate those runs really made (their OEE: downtime, speed and scrap carried in). Each run's details show the runs, OEE and speed it's based on."><input type="checkbox" id="runhist" ${c.runHistory!==false?"checked":""}> Use how long each part really ran (its past runs' OEE and speed, on any line, when there are 3 or more)</label>
    <div class="row small" style="gap:8px;align-items:center;flex-wrap:wrap"><span>Inkjet-only changeover between filters with the same base part, for part numbers starting</span><input type="text" id="inkbases" value="${esc((c.inkjetBases||[]).join(", "))}" style="width:120px" aria-label="Base part prefixes" placeholder="AQ"><span>(e.g. AQ1278 → AQ1278C):</span><input type="number" id="inkmin" min="0" max="240" value="${c.inkjetMin||0}" style="width:70px" aria-label="Inkjet changeover minutes"><span>min</span></div></div>
  ${SHOW_LABOR?laborSection(c):""}
  ${toolingSection(c)}
  <div class="page-head"><div><h3>Shift schedule</h3><p class="sub">Edited on the <a href="/schedule/">Plant Calendar</a> and shared with the Operator Kiosk. End Band, Arts &amp; Crafts and Glue Bead runs start as soon as Stage 1 is producing and their changeover is done. When a later stage runs faster than Stage 1, its start is held back just enough that it never runs out of parts. Breaks and lunches are removed from available run time; a run pauses through them and resumes after, except lunch on a shift a line runs <b>through lunch</b>.</p></div><a class="btn" href="/schedule/">Edit shifts</a></div>
  <div class="shift-grid">${shifts}</div>`;
  if(S.labor&&S.labor.on)$("#main").querySelector(".page-head").insertAdjacentHTML("afterend",`<div class="card" style="border-left:4px solid var(--accent);margin-bottom:14px"><b>These are the lines the suite runs.</b> A line added in the <a href="/labor/">Labor Budget</a> starts here with the budget's shifts and lunch; after that this page is its own, and <span class="budget-diff" style="display:inline">⚠</span> marks where the budget plans a line differently.</div>`);
  const tb=$("tbody");
  tb.onchange=e=>{const c=S.cfg;const tr=e.target.closest("tr");if(!tr)return;const m=c.machines[+tr.dataset.i];if(!m)return;
    if(e.target.dataset.f){const f=e.target.dataset.f;if(e.target.type==="number"&&e.target.value.trim()===""){e.target.value=m[f];return}   /* emptied: keep what it was */
      let v=e.target.type==="checkbox"?e.target.checked:e.target.value;if(["rate","scrap","downtime"].includes(f))v=Number(v)||0;m[f]=v;
      if(f==="stage"){m.mode=(S.modes[v]||[["fixed"]])[0][0];if(v!=="s1"&&!m.rate)m.rate=300;if(v==="s1"&&!m.ppm)m.ppm=180}
      saveCfg();if(f==="stage"||f==="mode")renderLines();else requestRender()}
    if(e.target.dataset.lunch&&e.type==="change"){const id=isNaN(+e.target.dataset.lunch)?e.target.dataset.lunch:+e.target.dataset.lunch;m.lunchShifts=(m.lunchShifts||[]).filter(x=>x!==id);if(e.target.checked)m.lunchShifts.push(id);saveCfg();renderLines()}
    if(e.target.dataset.shift&&e.type==="change"){const id=isNaN(+e.target.dataset.shift)?e.target.dataset.shift:+e.target.dataset.shift;m.shifts=m.shifts||[];if(e.target.checked){if(!m.shifts.includes(id))m.shifts.push(id)}else{m.shifts=m.shifts.filter(x=>x!==id);m.lunchShifts=(m.lunchShifts||[]).filter(x=>x!==id)}saveCfg();renderLines()}};
  if($("#uselabor"))$("#uselabor").onchange=e=>{S.cfg.useLabor=e.target.checked;saveCfg()};
  $$("[data-tool]").forEach(el=>el.onchange=()=>{const t=S.cfg.toolSets=Object.assign({},S.cfg.toolSets);t[el.dataset.tool]=Object.assign({},t[el.dataset.tool]);
    if(el.value==="")delete t[el.dataset.tool][el.dataset.set];else t[el.dataset.tool][el.dataset.set]=el.value;saveCfg()});
  $("#cosame").onchange=e=>{S.cfg.coSamePart=e.target.checked;saveCfg()};
  $("#cohist").onchange=e=>{S.cfg.coHistory=e.target.checked;saveCfg()};
  $("#runhist").onchange=e=>{S.cfg.runHistory=e.target.checked;saveCfg()};
  $("#inkbases").onchange=e=>{S.cfg.inkjetBases=e.target.value.split(/[,\s]+/).filter(Boolean);saveCfg()};$("#inkmin").onchange=e=>{S.cfg.inkjetMin=Math.max(0,Number(e.target.value)||0);saveCfg()};$("#cofirst").onchange=e=>{S.cfg.coFirst=e.target.checked;saveCfg()};
}

/* ---------- orders page ---------- */
// media rolls the operators logged against an order, next to the rolls planned (over plan shows as late)
function rollsUsed(mo){const u=mo.rollsUsed||0,pl=mo.rollsPlan;if(!u&&pl==null)return"";
  return `<div class="small ${pl!=null&&u>pl?"late":"muted"}" title="Rolls the operators logged using">${fmtN(u)}${pl!=null?` of ${fmtN(pl)}`:""} used</div>`}
let IMP=null, IMPV=null; // IMP: {header, rows, map, labels}; IMPV: server preview
async function previewImport(){if(!IMP)return;IMPV=null;const j=await api("/api/scheduler/import/preview",{rows:IMP.rows,map:IMP.map});if(j.ok)IMPV=j;renderOrders()}
/* Open orders: what the list shows. Kept while the page redraws; the rows stay in the page, so what's typed in one isn't lost */
const OF={q:"",stage:"",plan:"",due:"",sheet:""};
function orderRows(){
  const words=OF.q.trim().toUpperCase().split(/\s+/).filter(Boolean),today=Date.now(),all=$$("#motb tr[data-id]");let n=0;
  for(const tr of all){const mo=S.mos[tr.dataset.id];if(!mo)continue;const ops=STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]);
    const item=mo.item||{},text=[mo.mo,mo.part,mo.ordered,item.aq,item.cust,item.cat,...STAGE_ORDER.map(o=>stageMo(mo,o)).filter(Boolean).flatMap(x=>[x.mo,x.part])].filter(Boolean).join(" ").toUpperCase();
    const on=ops.filter(o=>S.res[jobKey(mo.id,o)]).length;
    const show=words.every(w=>text.includes(w))&&(!OF.stage||ops.includes(OF.stage))
      &&(!OF.plan||(OF.plan==="none"?!on:OF.plan==="some"?on>0&&on<ops.length:on===ops.length&&on>0))
      &&(!OF.due||(OF.due==="none"?!mo.due:!!mo.due&&(OF.due==="late"?mo.due<today:mo.due>=today&&mo.due<today+7*864e5)))
      &&(!OF.sheet||!mo.item);
    tr.hidden=!show;n+=show}
  const some=OF.q||OF.stage||OF.plan||OF.due||OF.sheet;
  $("#ofn").textContent=some?`Showing ${n} of ${all.length}`:`${all.length} orders`;$("#ofx").hidden=!some;$("#ofnone").hidden=!!n||!all.length}
function orderFilters(){const sel=(k,l,o)=>`<label class="small muted">${l}<select data-of="${k}">${o.map(([v,t])=>`<option value="${v}" ${OF[k]===v?"selected":""}>${t}</option>`).join("")}</select></label>`;
  return `<div class="ofilter" role="search"><label class="small muted grow">Find<input type="search" data-of="q" value="${esc(OF.q)}" placeholder="MO, part, customer number or media" autocomplete="off"></label>
    ${sel("stage","Stage",[["","Any"],...STAGE_ORDER.map(o=>[o,STAGES[o].name])])}${sel("plan","On the board",[["","Any"],["none","Not scheduled"],["some","Partly scheduled"],["all","Fully scheduled"]])}
    ${sel("due","Due",[["","Any"],["late","Past due"],["week","Next 7 days"],["none","No due date"]])}${sel("sheet","Cost sheet",[["","Any"],["no","Not on cost sheet"]])}
    <button type="button" class="btn ghost" id="ofx" hidden>Clear</button><span class="small muted" id="ofn" role="status"></span></div>`}
function renderOrders(){
  const mos=Object.values(S.mos).sort((a,b)=>(a.due||9e15)-(b.due||9e15));
  const rows=mos.map(mo=>{const item=mo.item;const ms=mo.matches||[];
    const st=STAGE_ORDER.filter(o=>mo.ops&&mo.ops[o]).map(o=>{const r=S.res[jobKey(mo.id,o)];return r?`<span class="pill ${r.late?"bad":o}" title="${esc(machineById(r.machineId)?.name)}">${STAGES[o].tag} ${fmtDT(r.end).slice(4)}</span>`:`<span class="pill">${STAGES[o].tag} —</span>`}).join(" ");
    const kids=STAGE_ORDER.filter(o=>stageMo(mo,o)&&stageMo(mo,o).mo!==mo.mo).map(o=>`<div class="small muted" title="${esc(STAGES[o].name)}">${STAGES[o].tag} ${esc(stageMo(mo,o).mo)} · ${esc(stageMo(mo,o).part)} · ${fmtN(stageQty(mo,o))}</div>`).join("");
    return `<tr data-id="${esc(mo.id)}"><td class="mono">${esc(mo.mo)}${mo.pending?` <span class="pill warn" title="A placeholder until S2K sends the real MO">Pending</span>`:""}${kids}</td><td>${esc(mo.part)}${mo.ordered?`<div class="small muted">ordered as ${esc(mo.ordered)}</div>`:""}${(mo.filters||[]).length?`<br>${filterPick(mo)}`:""}${ms.length>1?`<br><select data-pick id="pk-${esc(mo.id)}" aria-label="Cost sheet match">${ms.map(it=>`<option value="${esc(it.uid)}" ${item&&item.uid===it.uid?"selected":""}>${esc(it.aq)} / ${esc(it.cust||"—")} · ${esc(it.cat)} · ${it.pleats} pl</option>`).join("")}</select>`:""}</td>
      <td>${item?`${esc(item.cat)}${item.pleats?` · ${item.pleats} pl`:""}`:`<span class="pill bad">Not on cost sheet</span> <input type="number" min="1" data-pleats id="pl-${esc(mo.id)}" value="${mo.pleats||""}" placeholder="pleats" style="width:72px" aria-label="Pleats">`}</td>
      <td class="n"><input type="number" min="1" data-qty id="qt-${esc(mo.id)}" value="${mo.qty}" aria-label="Quantity"></td>
      <td class="n"><input type="number" min="0" step="1" data-rolls id="ro-${esc(mo.id)}" value="${mo.rollsPlan??""}" placeholder="—" style="width:72px" aria-label="Rolls planned">${rollsUsed(mo)}</td>
      <td><input type="date" data-due id="du-${esc(mo.id)}" value="${mo.due?isoDay(mo.due):""}" aria-label="Due date"></td>
      <td><div class="opsel">${STAGE_ORDER.map(o=>`<button type="button" class="${o}" data-op="${o}" aria-pressed="${!!(mo.ops&&mo.ops[o])}" ${o==="s1"?"disabled":""} title="${STAGES[o].name}">${STAGES[o].tag}</button>`).join("")}</div></td>
      <td>${st}</td><td><div class="row" style="gap:6px;align-items:center;flex-wrap:wrap">${mo.produced?`<span class="muted small">${fmtN(mo.produced)} gross · ${fmtN(mo.net||0)} net · ${fmtN(mo.scrapped||0)} scrap</span>`:`<button class="btn sm danger" data-rm>Delete</button>`}<button class="btn sm" data-close title="Close (cancel) this order for good, even if it's running">${mo.status==="CLOSE"?"Close out":"Close"}</button></div></td></tr>`}).join("");
  const closedRows=(S.closed||[]).map(c=>`<tr data-cid="${esc(c.id)}"><td class="mono">${esc(c.mo)}</td><td>${esc(c.part)}</td><td class="n num">${fmtN(c.qty)}</td><td class="n num">${fmtN(c.produced)}</td><td class="n num">${fmtN(c.scrapped)}</td><td class="small muted">${fmtDT(c.updated)}</td><td><button class="btn sm" data-reopen>Reopen</button></td></tr>`).join("");
  const pv=IMPV;
  $("#main").innerHTML=`
  <div class="page-head"><div><h2>Manufacturing Orders</h2><p class="sub">Export open MOs from S2K or your database as Excel or CSV and bring them in here. MOs pulled from S2K on the Operator Kiosk land here too. Parts are matched to the cost sheet by customer part number or AQ number to get pleat counts and stage rates.</p></div></div>
  <div class="import-grid">
    <div class="card stack">
      <h3>Import MO list</h3>
      <div class="drop" id="drop"><p style="margin:0 0 8px">Drop an .xlsx or .csv export here</p><input type="file" id="file" accept=".xlsx,.xlsm,.csv,.txt"></div>
      <label class="small muted">Or paste rows copied from Excel (include the header row)<textarea id="paste" rows="5" placeholder="MO	Part	Qty	Due Date&#10;MO-24811	MG3012	4800	11/02/2026"></textarea></label>
      <div><button class="btn" id="pastego">Read pasted rows</button></div>
    </div>
    <div class="card stack">
      <h3>Columns</h3>
      ${IMP?`<div class="map">${IMP.labels.map(([k,l])=>`<label>${l}<select data-map="${k}" id="map-${k}"><option value="-1">—</option>${IMP.header.map((h,i)=>`<option value="${i}" ${IMP.map[k]===i?"selected":""}>${esc(h||"Column "+(i+1))}</option>`).join("")}</select></label>`).join("")}</div>
        ${pv?`<p class="small muted" style="margin:0">${pv.count} orders ready · ${pv.unmatched} parts not on the cost sheet · existing MO numbers will be updated, keeping their schedule.</p>
        ${pv.count?`<div class="tablewrap"><table><thead><tr><th>MO</th><th>Part</th><th class="n">Qty</th><th>Due</th><th>Stages</th></tr></thead><tbody>${pv.orders.map(p=>`<tr><td class="mono">${esc(p.mo)}</td><td>${esc(p.part)} ${p.matched?"":`<span class="pill bad">no match</span>`}</td><td class="n num">${fmtN(p.qty)}</td><td>${p.due?esc(p.due):"—"}</td><td>${STAGE_ORDER.filter(o=>p.ops[o]).map(o=>STAGES[o].tag).join(" + ")}</td></tr>`).join("")}</tbody></table></div>`:`<div class="note">No rows have an MO number, part and quantity yet. Check the column choices above.</div>`}
        <div class="fieldrow"><button class="btn primary" id="impgo" ${pv.count?"":"disabled"}>Add ${pv.count} orders</button><button class="btn ghost" id="impx">Clear</button></div>`:`<p class="muted small">Reading…</p>`}`
      :`<p class="muted small" style="margin:0">After you load a file, pick which column holds the MO number, part, quantity and due date. Optional columns can force End Band, Arts &amp; Crafts or Glue Bead on or off; otherwise the cost sheet decides which stages a part needs.</p>`}
    </div>
  </div>
  <div class="page-head" style="margin-top:24px"><div><h3>Open orders (${mos.length})</h3><p class="sub small">Toggle the stages an order needs. Stage 1 is always required and must be scheduled before EB, A&amp;C or GB. Orders with parts already made can't be deleted here; close them from the Operator Kiosk.</p></div><div class="fieldrow">${S.pending.length?`<button class="btn" id="pendrev">Review ${S.pending.length} Pending MO${S.pending.length>1?"s":""}</button>`:""}<button class="btn" id="addpend" title="A placeholder while S2K hasn't sent the real MO yet (it updates overnight). You'll be asked to merge when it comes in.">+ Create Pending MO</button><button class="btn" id="addmo">+ Add order by hand</button></div></div>
  <div id="addform"></div>
  ${mos.length?orderFilters():""}
  <div class="tablewrap"><table><thead><tr><th>MO</th><th>Part</th><th>Cost sheet</th><th class="n">Qty</th><th class="n" title="Media rolls planned for the order; operators log the rolls they use">Rolls</th><th>Due</th><th>Stages</th><th>Scheduled finish</th><th></th></tr></thead><tbody id="motb">${rows||`<tr><td colspan="9"><div class="empty"><b>No orders yet</b>Import an MO export above or add one by hand.</div></td></tr>`}</tbody></table></div>`;
  if(S.onHold.length){
    $("#main").insertAdjacentHTML("afterbegin",`<div class="card" style="margin-bottom:20px" id="holdbox"><h3>On hold (${S.onHold.length})</h3>
    <p class="sub small">The rest of a split run, parked until you decide when to make it. Nothing here is planned or shown in the kiosk's Up next. Put it back to plan it: it goes right after part 1 on the same line, and you can drag it anywhere.</p>
    <div class="tablewrap"><table><thead><tr><th>MO</th><th>Part</th><th>Stage</th><th class="n">Left to make</th><th>Part 1 on</th><th>Part 1 ends</th><th></th></tr></thead><tbody id="holdtb">${S.onHold.map(h=>`<tr data-key="${esc(h.key)}"><td class="mono">${esc(h.mo)}</td><td>${esc(h.part)}</td><td>${esc(STAGES[h.op].name)}</td><td class="n num">${fmtN(h.left)}</td><td>${esc(h.machine)}</td><td>${h.after?fmtDT(h.after):"—"}</td><td><button class="btn sm" data-unpark>Put back on the board</button></td></tr>`).join("")}</tbody></table></div></div>`);
    $("#holdtb").onclick=async e=>{const b=e.target.closest("[data-unpark]");if(!b)return;const r=await guard(api("/api/scheduler/job/unpark",{key:b.closest("tr").dataset.key}));
      if(!r.ok){toast(r.error||"Couldn't put it back.");return}await load();toast("Back on the board after part 1. Drag it anywhere.")};
  }
  $("#main").insertAdjacentHTML("beforeend",`<details class="card" style="margin-top:20px"${S.closedOpen?" open":""} id="closedbox"><summary><b>Closed orders</b> <span class="muted small">(latest ${(S.closed||[]).length})</span></summary>
    <p class="sub small">Closed at the kiosk (End order › Close this MO) or here. Reopen one that was closed by mistake: it comes back open and unscheduled.</p>
    <div class="tablewrap"><table><thead><tr><th>MO</th><th>Part</th><th class="n">Qty</th><th class="n">Made</th><th class="n">Scrap</th><th>Last changed</th><th></th></tr></thead><tbody id="cltb">${closedRows||`<tr><td colspan="7" class="muted small">None yet.</td></tr>`}</tbody></table></div></details>`);
  $("#closedbox").ontoggle=e=>{S.closedOpen=e.target.open};
  $("#cltb").onclick=e=>{const b=e.target.closest("[data-reopen]");if(!b)return;const id=+b.closest("tr").dataset.cid;
    if(!b.dataset.sure){b.dataset.sure="1";b.textContent="Click again to reopen";return}reopenMO(id)};
  const parse=async fd=>{const j=await api("/api/scheduler/import/parse",fd,true);if(j.ok){IMP=j;await previewImport()}};
  const handle=f=>{const fd=new FormData();fd.append("file",f);parse(fd)};
  $("#file").onchange=e=>{if(e.target.files[0])handle(e.target.files[0])};
  const dz=$("#drop");dz.ondragover=e=>{e.preventDefault();dz.classList.add("over")};dz.ondragleave=()=>dz.classList.remove("over");
  dz.ondrop=e=>{e.preventDefault();dz.classList.remove("over");if(e.dataTransfer.files[0])handle(e.dataTransfer.files[0])};
  $("#pastego").onclick=()=>{const t=$("#paste").value;if(!t.trim()){toast("Paste some rows first.");return}const fd=new FormData();fd.append("text",t);parse(fd)};
  if(IMP){$$("[data-map]").forEach(s=>s.onchange=()=>{IMP.map[s.dataset.map]=+s.value;previewImport()});
    if($("#impx"))$("#impx").onclick=()=>{IMP=null;IMPV=null;renderOrders()};
    if($("#impgo"))$("#impgo").onclick=async()=>{$("#impgo").disabled=true;const j=await guard(api("/api/scheduler/import/commit",{rows:IMP.rows,map:IMP.map}));
      if(j.ok){IMP=null;IMPV=null;toast(`Added ${j.added} orders${j.updated?`, updated ${j.updated}`:""}${j.skipped?`. Skipped ${j.skipped} (closed, already started on another part, or numbers too long)`:""}.`)}await load(true)}}
  if(mos.length){$("#motb").insertAdjacentHTML("beforeend",`<tr id="ofnone" hidden><td colspan="9"><div class="empty">No open order matches.</div></td></tr>`);
    const set=e=>{const k=e.target.dataset.of;if(!k)return;OF[k]=e.target.value;orderRows()};$(".ofilter").oninput=set;$(".ofilter").onchange=set;
    $("#ofx").onclick=()=>{for(const k in OF)OF[k]="";$$("[data-of]").forEach(x=>x.value="");orderRows()};orderRows()}
  const tb=$("#motb");
  tb.onchange=e=>{const tr=e.target.closest("tr[data-id]");if(!tr)return;const id=+tr.dataset.id;const t=e.target;const p={id};
    if(t.hasAttribute("data-qty"))p.qty=Number(t.value)||S.mos[id].qty;
    if(t.hasAttribute("data-due"))p.due=t.value||null;
    if(t.hasAttribute("data-pleats"))p.pleats=Number(t.value)||null;
    if(t.hasAttribute("data-rolls"))p.rollsPlan=t.value===""?null:Number(t.value);
    if(t.hasAttribute("data-pick"))p.itemUid=t.value;
    if(t.hasAttribute("data-filterpid"))p.filterPid=t.value;
    putMO(p)};
  tb.onclick=async e=>{const tr=e.target.closest("tr[data-id]");if(!tr)return;const id=+tr.dataset.id;
    const ob=e.target.closest("[data-op]");if(ob){const ops=Object.assign({s1:true},S.mos[id].ops);ops[ob.dataset.op]=!ops[ob.dataset.op];await putMO({id,ops});return}
    if(e.target.closest("[data-close]")){openCloseDialog(id);return}
    const rm=e.target.closest("[data-rm]");if(rm){if(!rm.dataset.sure){rm.dataset.sure="1";rm.textContent="Confirm delete";return}await delMO(id)}};
  if($("#pendrev"))$("#pendrev").onclick=()=>showPending(true);
  $("#addpend").onclick=()=>{$("#addform").innerHTML=`<div class="card fieldrow" style="margin-bottom:12px">
    <span class="small muted" style="flex-basis:100%">Pending MO: a placeholder number (PEND-…) until S2K sends the real MO overnight. Operators can run it; when the real MO comes in you'll be asked to merge, and what was made moves to it.</span>
    <label>Part<input type="text" id="ppart" placeholder="MG3012 or AQ1031"></label><label>Qty<input type="number" id="pqty" min="1"></label><label>Rolls planned<input type="number" id="prolls" min="0" step="1" style="width:90px"></label><label>Due<input type="date" id="pdue"></label>
    <button class="btn primary" id="psave" style="align-self:flex-end">Create Pending MO</button><button class="btn ghost" id="pcancel" style="align-self:flex-end">Cancel</button></div>`;
    $("#ppart").focus();$("#pcancel").onclick=()=>$("#addform").innerHTML="";
    $("#psave").onclick=async()=>{const j=await guard(api("/api/scheduler/mo/pending",{do:"add",part:$("#ppart").value.trim(),qty:$("#pqty").value,rollsPlan:$("#prolls").value,due:$("#pdue").value}));
      if(j.ok){toast(j.matched?j.msg:j.msg+" That part isn't on the cost sheet, so enter its pleat count in the table.");await load(true)}else if(j.login)openLogin(j.error,"schedule.edit")}};
  $("#addmo").onclick=()=>{$("#addform").innerHTML=`<div class="card fieldrow" style="margin-bottom:12px">
    <label>MO number<input type="text" id="nmo"></label><label>Part<input type="text" id="npart" placeholder="MG3012 or AQ1031"></label><label>Qty<input type="number" id="nqty" min="1"></label><label>Rolls planned<input type="number" id="nrolls" min="0" step="1" style="width:90px"></label><label>Due<input type="date" id="ndue"></label>
    <button class="btn primary" id="nsave" style="align-self:flex-end">Add order</button><button class="btn ghost" id="ncancel" style="align-self:flex-end">Cancel</button></div>`;
    $("#nmo").focus();$("#ncancel").onclick=()=>$("#addform").innerHTML="";
    $("#nsave").onclick=async()=>{const mo=$("#nmo").value.trim(),part=$("#npart").value.trim(),qty=Number($("#nqty").value);
      if(!mo||!part||!qty){toast("Enter an MO number, part and quantity.");return}
      const rv=$("#nrolls").value;
      const r=await putMO({mo,part,qty,due:$("#ndue").value||null,...(rv!==""?{rollsPlan:Number(rv)}:{})});
      if(r.ok&&!r.matched)toast("Added. That part isn't on the cost sheet, so enter its pleat count in the table.")}};
}

/* ---------- parts page ---------- */
let PQ="",PARTS=null,pqT=null;
async function loadParts(){const q=PQ,j=await api("/api/scheduler/catalog?q="+encodeURIComponent(q));if(!j.ok||q!==PQ)return;PARTS=j;
  if(currentRoute()!=="parts")return;const ae=document.activeElement,pos=ae&&ae.id==="pq"?ae.selectionStart:null;renderParts();
  if(pos!=null){const x=$("#pq");x.focus();x.setSelectionRange(pos,pos)}}
function renderParts(){
  if(!PARTS){$("#main").innerHTML=`<div class="empty"><b>Loading the cost sheet…</b></div>`;loadParts();return}
  const P=PARTS,lib=!!(P.source&&P.source.library),src=lib?`From ${esc(P.source.source)}. Pieces, Stage 2 and 3 rates, mask quantity and speed goals are entered on each filter there`:P.source&&P.source.source?`${P.source.builtin?"Built from":"Imported from"} ${esc(P.source.source)}${P.source.importedAt?` on ${fmtD(P.source.importedAt)}`:""}`:"Cost sheet";
  $("#main").innerHTML=`
  <div class="page-head"><div><h2>Parts &amp; Run Rates</h2><p class="sub">${src}. ${P.count} parts. Stage 1 rates below use each Stage 1 line's current speed basis.</p></div>
    ${lib?`<div class="fieldrow"><a class="btn" href="/quality/?tab=parts">Open the Filter catalog</a></div>`:`<div class="fieldrow"><label class="btn" for="cfile" style="cursor:pointer">Re-import cost sheet</label><input type="file" id="cfile" accept=".xlsx,.xlsm" hidden>${P.source&&!P.source.builtin?`<button class="btn ghost" id="creset">Use built-in sheet</button>`:""}</div>`}</div>
  <div class="fieldrow" style="margin-bottom:10px"><input type="search" id="pq" placeholder="Search AQ, customer part or category" value="${esc(PQ)}" style="width:min(360px,100%)"><span class="muted small">${P.total>P.items.length?`Showing first ${P.items.length} of ${P.total}`:`${P.total} parts`}</span></div>
  <div class="tablewrap"><table><thead><tr><th>AQ #</th><th>Customer part</th><th>Category</th><th class="n">Pieces</th><th class="n">Pleats</th>${lib?"":`<th class="n">PPM</th><th class="n">New PPM</th>`}${P.lines.map(n=>`<th class="n">${esc(n)} /hr</th>`).join("")}<th class="n">Stage 2 /hr</th><th class="n">Mask qty</th><th class="n">Stage 3 (A&amp;C) /hr</th></tr></thead>
  <tbody>${P.items.map(it=>`<tr><td class="mono">${esc(it.aq)}</td><td class="mono">${esc(it.cust||"—")}</td><td>${esc(it.cat)}</td><td class="n num">${it.pieces??"—"}</td><td class="n num">${it.pleats??"—"}</td>${lib?"":`<td class="n num">${it.ppm??"—"}</td><td class="n num">${it.nppm??"—"}</td>`}${it.rates.map(r=>`<td class="n num">${fmtN(r)}</td>`).join("")}<td class="n num">${it.s2??"—"}</td><td class="n num">${it.mask??"—"}</td><td class="n num">${it.s3??"—"}</td></tr>`).join("")}</tbody></table></div>`;
  $("#pq").oninput=e=>{PQ=e.target.value;clearTimeout(pqT);pqT=setTimeout(loadParts,250)};
  if($("#cfile"))$("#cfile").onchange=async e=>{const f=e.target.files[0];if(!f)return;const fd=new FormData();fd.append("file",f);
    const j=await guard(api("/api/scheduler/catalog/import",fd,true));if(j.ok){toast(`Loaded ${j.count} parts from ${f.name}.`);PARTS=null;await load();renderParts()}};
  if($("#creset"))$("#creset").onclick=async()=>{await guard(api("/api/scheduler/catalog/reset",{}));PARTS=null;await load();renderParts()};
}

/* The viewer keeps now a quarter in from the left, and draws the board again every minute. Someone scrolling it is left alone for two minutes */
if(VIEW){let touched=0;["pointerdown","wheel","keydown","touchstart"].forEach(k=>document.addEventListener(k,()=>{touched=Date.now()},{passive:true}));
  const toNow=()=>{S.view.anchor=Date.now();S.focus={t:Date.now(),f:.25}};toNow();
  setInterval(()=>{if(Date.now()-touched>12e4)toNow();load(true)},6e4)}
render();load(true).then(poll);
