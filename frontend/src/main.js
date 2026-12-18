// KOC Monthly Review dashboard.
// In production the backend replaces the __KOC_DATA__ placeholder in index.html
// with the month's JSON. In dev (npm run dev) the bundled sample data is used.
import "./styles.css";

async function loadData() {
  const raw = document.getElementById("data").textContent.trim();
  if (raw && raw !== "__KOC_DATA__") return JSON.parse(raw);
  if (import.meta.env.DEV) return (await import("./sample-data.json")).default;
  throw new Error("No report data found in the page.");
}

const D = await loadData();
const L = D.months.length - 1;                     // index of the report month
const SL = {good:"On track", watch:"Watch", bad:"Off track", none:"No target"};
const CMP = {target:"vs target", prev:"vs last month", ly:"vs last year"};
const S = {view:"overview", idx:L, cmp:"target", range:12, status:"all", q:"",
           depts:new Set(D.depts.map(d=>d.name)), sort:{key:"sev", dir:1}};
const $ = s => document.querySelector(s);
const esc = s => String(s==null?"":s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const inr = new Intl.NumberFormat("en-IN", {maximumFractionDigits:0});

// ---------- numbers ----------
function fmt(v,k){
  if(v==null||isNaN(v)) return "—";
  switch(k){
    case "currency": return "₹"+inr.format(v);
    case "percent":  return (v*100).toFixed(1)+"%";
    case "days":     return v.toFixed(1)+" days";
    case "hours":    return v.toFixed(1)+" hrs";
    case "minutes":  return v.toFixed(1)+" min";
    default:         return inr.format(v);
  }
}
function short(v,k){
  if(v==null||isNaN(v)) return "—";
  if(k==="percent") return (v*100).toFixed(Math.abs(v)<0.2?1:0)+"%";
  const p = k==="currency"?"₹":"", a=Math.abs(v);
  if(a>=1e7) return p+(v/1e7).toFixed(1)+"Cr";
  if(a>=1e5) return p+(v/1e5).toFixed(1)+"L";
  if(a>=1e3) return p+(v/1e3).toFixed(1)+"k";
  return p+(a<10?v.toFixed(1):Math.round(v));
}
const pct = (a,b) => (a==null||b==null||b===0) ? null : (a-b)/Math.abs(b)*100;
const val = (k,i) => (i>=0 && i<k.trend.length) ? k.trend[i] : null;
function status(k,v){
  if(v==null||!k.target) return "none";
  let g=(v-k.target)/Math.abs(k.target)*100; if(!k.hib) g=-g;
  return g>=0 ? "good" : (g>=-k.warn ? "watch" : "bad");
}
function cmpPct(k,i,mode){
  const v=val(k,i);
  if(mode==="target") return pct(v,k.target);
  if(mode==="prev")   return pct(v,val(k,i-1));
  return pct(v,val(k,i-12));
}
const better = (k,p) => p==null ? null : (k.hib ? p : -p);
function health(list){
  const s=list.filter(x=>x!=="none"); if(!s.length) return null;
  return Math.round(100*s.reduce((a,x)=>a+(x==="good"?1:x==="watch"?.5:0),0)/s.length);
}
const hcls = s => s==null?"none":s>=75?"good":s>=50?"watch":"bad";
const hlabel = s => s==null?"No targets":s>=75?"Healthy":s>=50?"Needs attention":"At risk";
const SEV = {bad:0, watch:1, none:2, good:3};
function countSt(list){ const c={good:0,watch:0,bad:0,none:0}; list.forEach(x=>c[x]++); return c; }

// ---------- small html pieces ----------
const pill = st => `<span class="pill ${st}"><i></i>${SL[st]}</span>`;
function chip(k,p,label){
  if(p==null) return `<span class="chip flat">—${label?` <em>${label}</em>`:""}</span>`;
  const b=better(k,p), c=b>0.05?"up":b<-0.05?"down":"flat";
  return `<span class="chip ${c}">${p>=0?"▲":"▼"} ${Math.abs(p).toFixed(1)}%${label?` <em>${label}</em>`:""}</span>`;
}
function gauge(score, size, cls){
  const r=56, c=2*Math.PI*r, f=score==null?0:Math.max(0,Math.min(1,score/100));
  const col = `var(--${hcls(score)==="none"?"none":hcls(score)})`;
  return `<svg class="${cls||""}" viewBox="0 0 140 140" width="${size}" height="${size}" role="img" aria-label="Health score ${score==null?"not available":score+" out of 100"}">
    <circle cx="70" cy="70" r="${r}" fill="none" stroke="${cls?"var(--track)":"rgba(255,255,255,.12)"}" stroke-width="12"/>
    <circle cx="70" cy="70" r="${r}" fill="none" stroke="${col}" stroke-width="12" stroke-linecap="round"
      stroke-dasharray="${(c*f).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 70 70)"/>
    <text x="70" y="66" text-anchor="middle" dominant-baseline="central" class="g-num">${score==null?"—":score}</text>
    <text x="70" y="94" text-anchor="middle" class="g-sub">HEALTH / 100</text></svg>`;
}
function spark(k,i,n){
  const s=Math.max(0,i-n+1), v=k.trend.slice(s,i+1), nums=v.filter(x=>x!=null);
  if(nums.length<2) return "";
  let lo=Math.min(...nums), hi=Math.max(...nums); if(lo===hi){lo-=1;hi+=1}
  const W=96,H=28, X=j=>3+j*(W-8)/(v.length-1), Y=q=>4+(hi-q)*(H-8)/(hi-lo);
  let d="", pen=false;
  v.forEach((q,j)=>{ if(q==null){pen=false;return;} d+=(pen?"L":"M")+X(j).toFixed(1)+","+Y(q).toFixed(1); pen=true; });
  const last=v[v.length-1], st=status(k,last);
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true"><path d="${d}" fill="none" stroke="var(--series)" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round"/>`+
    (last!=null?`<circle cx="${X(v.length-1).toFixed(1)}" cy="${Y(last).toFixed(1)}" r="3.2" fill="var(--${st==="none"?"series":st})" stroke="var(--card)" stroke-width="1.5"/>`:"")+`</svg>`;
}
function niceTicks(lo,hi,count){
  const span=hi-lo; if(span<=0) return [lo];
  const raw=span/count, mag=Math.pow(10,Math.floor(Math.log10(raw))), r=raw/mag;
  const step=(r<1.5?1:r<3?2:r<7?5:10)*mag, out=[];
  for(let t=Math.ceil(lo/step)*step; t<=hi+step*1e-6; t+=step) out.push(+t.toFixed(10));
  return out;
}

// ---------- the row model ----------
function allRows(i){
  const rows=[];
  D.depts.forEach((d,di)=>d.kpis.forEach((k,ki)=>{
    const v=val(k,i), st=status(k,v), p=cmpPct(k,i,S.cmp);
    rows.push({d, di, k, ki, v, st, p, b:better(k,p), prevSt:status(k,val(k,i-1))});
  }));
  return rows;
}
function filtered(i, ignoreStatus){
  const q=S.q.trim().toLowerCase();
  return allRows(i).filter(r => S.depts.has(r.d.name)
    && (ignoreStatus || S.status==="all" || r.st===S.status)
    && (!q || r.k.name.toLowerCase().includes(q) || r.d.name.toLowerCase().includes(q)));
}
function deptStats(d,i){
  const st=d.kpis.map(k=>status(k,val(k,i))), pst=d.kpis.map(k=>status(k,val(k,i-1)));
  return {st, c:countSt(st), score:health(st), prev:health(pst)};
}

// ---------- tooltip ----------
const tip=$("#tip");
function showTip(html,x,y){
  tip.innerHTML=html; tip.style.opacity=1;
  const w=tip.offsetWidth, h=tip.offsetHeight;
  let left=x+14, top=y-h-12;
  if(left+w>innerWidth-8) left=x-w-14;
  if(top<8) top=y+16;
  tip.style.left=left+"px"; tip.style.top=top+"px";
}
const hideTip=()=>{tip.style.opacity=0};

// ---------- interactive line chart ----------
function drawLine(el){
  const k=D.depts[+el.dataset.d].kpis[+el.dataset.k], i=S.idx, s=Math.max(0,i-S.range+1);
  const v=k.trend.slice(s,i+1), lab=D.months.slice(s,i+1);
  const W=Math.max(220, el.clientWidth), H=el.clientHeight||156, P={l:46,r:14,t:14,b:24};
  const nums=v.filter(x=>x!=null); if(k.target) nums.push(k.target);
  if(!nums.length){ el.innerHTML='<div class="empty">No data</div>'; return; }
  let lo=Math.min(...nums), hi=Math.max(...nums);
  if(lo===hi){ const a=Math.abs(lo)*0.1||1; lo-=a; hi+=a; }
  const pad=(hi-lo)*0.16; const minData=Math.min(...nums); lo-=pad; hi+=pad; if(minData>=0&&lo<0) lo=0;
  const n=v.length, X=j=>P.l+(n<2?(W-P.l-P.r)/2:j*(W-P.l-P.r)/(n-1)), Y=q=>P.t+(hi-q)*(H-P.t-P.b)/(hi-lo);
  const gid="g"+el.dataset.d+"_"+el.dataset.k;
  let g=`<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(k.name)} trend">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--series)" stop-opacity=".16"/><stop offset="1" stop-color="var(--series)" stop-opacity="0"/></linearGradient></defs>`;
  niceTicks(lo,hi,3).forEach(t=>{ if(t<lo||t>hi) return;
    g+=`<line x1="${P.l}" x2="${W-P.r}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line2)"/>
        <text x="${P.l-8}" y="${Y(t)}" text-anchor="end" dominant-baseline="central" font-size="10.5" fill="var(--text3)">${short(t,k.format)}</text>`; });
  const ticks = n<=3 ? [...Array(n).keys()] : [0, Math.floor((n-1)/2), n-1];
  ticks.forEach(j=>{ g+=`<text x="${X(j)}" y="${H-6}" text-anchor="${j===0&&n>1?"start":j===n-1&&n>1?"end":"middle"}" font-size="10.5" fill="var(--text3)">${esc(lab[j])}</text>`; });
  if(k.target){
    const ty=Y(k.target);
    g+=`<line x1="${P.l}" x2="${W-P.r}" y1="${ty}" y2="${ty}" stroke="var(--target)" stroke-width="1.3" stroke-dasharray="5 4"/>
        <text x="${P.l+4}" y="${ty-6}" font-size="10" fill="var(--text3)" font-weight="600" stroke="var(--card)" stroke-width="3" paint-order="stroke">Target ${short(k.target,k.format)}</text>`;
  }
  let d="", area="", pen=false, first=null, lastX=null;
  v.forEach((q,j)=>{ if(q==null){pen=false;return;} const c=X(j).toFixed(1)+","+Y(q).toFixed(1);
    d+=(pen?"L":"M")+c; pen=true; if(first==null) first=j; lastX=j; });
  if(first!=null && lastX>first){
    area=d+`L${X(lastX).toFixed(1)},${H-P.b}L${X(first).toFixed(1)},${H-P.b}Z`;
    g+=`<path d="${area}" fill="url(#${gid})" stroke="none"/>`;
  }
  g+=`<path d="${d}" fill="none" stroke="var(--series)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  const last=v[n-1];
  if(last!=null){
    const st=status(k,last);
    g+=`<circle cx="${X(n-1)}" cy="${Y(last)}" r="5" fill="var(--${st==="none"?"series":st})" stroke="var(--card)" stroke-width="2"/>`;
  }
  g+=`<g class="hv" style="display:none"><line y1="${P.t}" y2="${H-P.b}" stroke="var(--text3)" stroke-dasharray="2 3"/>
      <circle r="5" fill="var(--card)" stroke="var(--series)" stroke-width="2"/></g>
      <rect x="${P.l-10}" y="0" width="${W-P.l-P.r+20}" height="${H}" fill="transparent" style="cursor:crosshair"/></svg>`;
  el.innerHTML=g;
  const svg=el.querySelector("svg"), hv=svg.querySelector(".hv"), ln=hv.querySelector("line"), dot=hv.querySelector("circle");
  svg.addEventListener("pointermove", e=>{
    const rc=svg.getBoundingClientRect(), mx=e.clientX-rc.left;
    const j=n<2?0:Math.max(0,Math.min(n-1,Math.round((mx-P.l)/((W-P.l-P.r)/(n-1)))));
    const q=v[j]; if(q==null){hideTip();hv.style.display="none";return;}
    hv.style.display=""; ln.setAttribute("x1",X(j)); ln.setAttribute("x2",X(j)); dot.setAttribute("cx",X(j)); dot.setAttribute("cy",Y(q));
    const st=status(k,q), gi=s+j, pv=val(k,gi-1);
    showTip(`<b>${esc(D.months_full[gi])}</b>${fmt(q,k.format)}
      <div class="m">${k.target?`Target ${fmt(k.target,k.format)} · ${SL[st]}`:"No target"}</div>
      ${pv!=null?`<div class="m">${chip(k,pct(q,pv))} vs previous month</div>`:""}`, e.clientX, e.clientY);
  });
  svg.addEventListener("pointerleave", ()=>{hideTip(); hv.style.display="none";});
}
function drawCharts(){ document.querySelectorAll(".lc").forEach(drawLine); }

// ---------- feedback helpers ----------
const FB = D.fb || {};
const deptFb = d => (FB.sections||{})[d.name] || {};
const ulist = a => (a&&a.length) ? a.map(x=>`<li>${esc(x)}</li>`).join("") : `<li class="muted">Nothing to add.</li>`;
function oldNotice(){
  return S.idx===L ? "" : `<div class="notice">You are viewing <b>${esc(D.months_full[S.idx])}</b>. Numbers and charts are for that month; the written feedback and action plan are for the latest month, <b>${esc(D.months_full[L])}</b>.</div>`;
}

// ---------- views ----------
function viewOverview(){
  const i=S.idx, rowsAll=allRows(i).filter(r=>S.depts.has(r.d.name));
  const st=rowsAll.map(r=>r.st), c=countSt(st), cp=countSt(rowsAll.map(r=>r.prevSt));
  const score=health(st), prev=health(rowsAll.map(r=>r.prevSt));
  const dch = (prev==null||score==null) ? "" : (score===prev ? "No change vs last month" : `${score>prev?"▲":"▼"} ${Math.abs(score-prev)} pts vs last month`);
  const summary = i===L && FB.overall_summary ? FB.overall_summary
    : `${c.good} of ${rowsAll.length} KPIs are on track in ${D.months_full[i]}, ${c.watch} need watching and ${c.bad} are off track.`;

  const statCard=(key,label)=>{
    const diff=c[key]-cp[key];
    return `<div class="card stat ${S.status===key?"on":""}" data-status="${key}">
      <div class="lab"><span class="dot ${key}"></span>${label}</div>
      <div class="n">${c[key]}</div>
      <div class="sub">${diff===0?"Same as last month":(diff>0?"+":"")+diff+" vs last month"}</div></div>`;
  };

  const depts=D.depts.map((d,di)=>({d,di,...deptStats(d,i)})).filter(x=>S.depts.has(x.d.name))
    .sort((a,b)=>(a.score??999)-(b.score??999));
  const dcards = depts.map(x=>{
    const n=x.d.kpis.length, worst=x.d.kpis.map(k=>({k,st:status(k,val(k,i)),b:better(k,pct(val(k,i),k.target))}))
      .filter(o=>o.st==="bad"||o.st==="watch").sort((a,b)=>(a.b??0)-(b.b??0))[0];
    const seg = ["good","watch","bad","none"].map(s=>x.c[s]?`<span class="${s}" style="flex:${x.c[s]}"></span>`:"").join("");
    return `<div class="card dc" data-go="d${x.di}" tabindex="0">
      <div class="top"><div><div class="nm">${esc(x.d.name)}</div><div class="rep">${n} KPIs · ${esc(hlabel(x.score))}</div></div>
        <div class="sc" style="color:var(--${hcls(x.score)==="none"?"text3":hcls(x.score)})">${x.score??"—"}<small>/100</small></div></div>
      <div class="stack">${seg}</div>
      <div class="cnts"><b style="color:var(--good)">${x.c.good}</b> on track · <b style="color:var(--watch)">${x.c.watch}</b> watch · <b style="color:var(--bad)">${x.c.bad}</b> off track</div>
      <div class="worst">${worst?`<span class="dot ${worst.st}"></span>${esc(worst.k.name)} ${chip(worst.k,pct(val(worst.k,i),worst.k.target),"vs target")}`:`<span class="dot good"></span>All KPIs on target`}</div>
    </div>`;
  }).join("");

  const mv=filtered(i,true).filter(r=>r.b!=null).sort((a,b)=>b.b-a.b);
  const mrow=r=>`<div class="mv" data-go="d${r.di}"><div><div>${esc(r.k.name)}</div><div class="d">${esc(r.d.name)}</div></div>${chip(r.k,r.p)}</div>`;
  const up=mv.filter(r=>r.b>0).slice(0,5), down=mv.filter(r=>r.b<0).reverse().slice(0,5);

  const plan=(FB.action_plan||[]).filter(a=>!a.department||S.depts.has(a.department)).slice(0,5);

  return oldNotice()+`
  <div class="hero">
    <div><div class="eb">Monthly performance review · ${D.depts.length} Power BI reports</div>
      <h1>${esc(D.months_full[i])}</h1><p>${esc(summary)}</p></div>
    <div class="hscore">${gauge(score,132)}<div class="hl"><b>${hlabel(score)}</b>${c.good} on track · ${c.watch} watch · ${c.bad} off track${dch?`<br><span class="ch">${dch}</span>`:""}</div></div>
  </div>
  <div class="grid g4 mt">${statCard("good","On track")}${statCard("watch","Watch")}${statCard("bad","Off track")}${statCard("none","No target set")}</div>
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">🎯 Top priorities <small>${esc(D.months_full[L])}</small></h3><ol class="prio">${(FB.top_priorities||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ol></div>
    <div class="card"><h3 class="ct">🔗 Cross-department insights</h3><ul class="ins">${(FB.cross_department_insights||[]).map(x=>`<li>${esc(x)}</li>`).join("")||'<li class="muted">None this month.</li>'}</ul></div>
  </div>
  <h3 class="ct" style="margin:28px 0 12px">Department health <small>weakest first · click a card for details</small></h3>
  <div class="grid g3">${dcards||'<div class="empty">No departments selected.</div>'}</div>
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">Biggest movers <small>${CMP[S.cmp]}</small></h3>
      <div class="grid g2"><div><div class="mvh" style="color:var(--good)">Improved most</div>${up.map(mrow).join("")||'<div class="muted">—</div>'}</div>
      <div><div class="mvh" style="color:var(--bad)">Declined most</div>${down.map(mrow).join("")||'<div class="muted">—</div>'}</div></div></div>
    <div class="card"><h3 class="ct">Action plan <small>top ${plan.length}</small><a class="link r" data-go="report">Full report →</a></h3>
      <table class="ap"><tbody>${plan.map(a=>`<tr><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.action)}<div class="muted" style="font-size:12px;margin-top:2px">${esc(a.department)} · ${esc(a.owner)}</div></td></tr>`).join("")||'<tr><td class="muted">No actions.</td></tr>'}</tbody></table></div>
  </div>
  <div class="card mt"><h3 class="ct">All KPIs <small>${CMP[S.cmp]} · click a row to open the department</small><a class="link r" data-go="table">Open full table →</a></h3>${kpiTable(9)}</div>`;
}

function kpiTable(limit){
  const i=S.idx; let rows=filtered(i,false);
  const key=S.sort.key, dir=S.sort.dir;
  const sorters={
    dept:r=>r.d.name.toLowerCase(), kpi:r=>r.k.name.toLowerCase(), val:r=>r.v??-Infinity,
    delta:r=>r.b??-Infinity, sev:r=>SEV[r.st]*1000+(r.b??0), st:r=>SEV[r.st]};
  const f=sorters[key]||sorters.sev;
  rows.sort((a,b)=>{const x=f(a),y=f(b); return (x<y?-1:x>y?1:0)*dir;});
  const total=rows.length; if(limit) rows=rows.slice(0,limit);
  const th=(k,l,cls)=>`<th data-sort="${k}" class="${cls||""} ${key===k?(dir>0?"asc":"desc"):""}">${l}</th>`;
  if(!total) return '<div class="empty">No KPIs match the filters.</div>';
  return `<div class="tw"><table class="kt"><thead><tr>${th("dept","Department")}${th("kpi","KPI")}${th("val","Value","num")}<th class="num">Target</th>${th("delta",CMP[S.cmp],"num")}<th>6-month trend</th>${th("st","Status")}</tr></thead><tbody>`+
    rows.map(r=>`<tr data-go="d${r.di}"><td class="muted">${esc(r.d.name)}</td><td><b style="font-weight:600">${esc(r.k.name)}</b></td>
      <td class="num">${fmt(r.v,r.k.format)}</td><td class="num muted">${fmt(r.k.target,r.k.format)}</td>
      <td class="num">${chip(r.k,r.p)}</td><td>${spark(r.k,i,6)}</td><td>${pill(r.st)}</td></tr>`).join("")+
    `</tbody></table></div>`+(limit&&total>limit?`<div class="muted" style="font-size:12.5px;margin-top:10px">Showing ${limit} of ${total} · <a class="link" data-go="table">see all</a></div>`:"");
}

function viewTable(){ return oldNotice()+`<div class="card">${kpiTable(0)}</div>`; }

function viewDept(di){
  const d=D.depts[di], i=S.idx, x=deptStats(d,i), f=deptFb(d), q=S.q.trim().toLowerCase();
  const ks=d.kpis.map((k,ki)=>({k,ki,v:val(k,i),st:status(k,val(k,i))}))
    .filter(o=>(S.status==="all"||o.st===S.status)&&(!q||o.k.name.toLowerCase().includes(q)));
  const cards=ks.map(o=>`<div class="card kc">
      <div class="kh"><span class="kn">${esc(o.k.name)}</span>${pill(o.st)}</div>
      <div class="kv">${fmt(o.v,o.k.format)}</div>
      <div class="kt2">${o.k.target?`Target ${fmt(o.k.target,o.k.format)} · ${o.k.hib?"higher":"lower"} is better`:"No target set"}</div>
      <div class="chips">${chip(o.k,cmpPct(o.k,i,"target"),"vs target")}${chip(o.k,cmpPct(o.k,i,"prev"),"vs last month")}${chip(o.k,cmpPct(o.k,i,"ly"),"vs last year")}</div>
      <div class="lc" data-d="${di}" data-k="${o.ki}"></div></div>`).join("");
  const bds=(d.breakdowns||[]).map(b=>{
    const mx=Math.max(1,...b.top.map(t=>t[1]||0),...b.bottom.map(t=>t[1]||0));
    const rows=(arr,low)=>arr.map(([n,v])=>`<div class="br ${low?"low":""}" title="${esc(n)}: ${esc(fmt(v,b.format))}"><span class="bn">${esc(n)}</span><div class="tr"><div class="fl" style="width:${Math.max(1,(v||0)/mx*100).toFixed(1)}%"></div></div><span class="bv">${short(v,b.format)}</span></div>`).join("");
    return `<div class="grid g2 mt"><div class="card"><h3 class="ct">${esc(b.name)} <small>top ${b.top.length} · ${esc(D.months_full[L])}</small></h3>${rows(b.top,false)}</div>
      <div class="card"><h3 class="ct">${esc(b.name)} <small>lowest ${b.bottom.length}</small></h3>${rows(b.bottom,true)}</div></div>`;
  }).join("");
  const acts=(FB.action_plan||[]).filter(a=>a.department===d.name);
  const prevD=(di-1+D.depts.length)%D.depts.length, nextD=(di+1)%D.depts.length;
  return oldNotice()+`
  <div class="card"><div class="dhead">
    ${gauge(x.score,104,"gsm")}
    <div><h1>${esc(d.name)}</h1>
      <div class="meta">Power BI report: ${esc(d.report)}${d.owner?` · Owner: ${esc(d.owner)}`:""} · ${x.c.good} on track · ${x.c.watch} watch · ${x.c.bad} off track</div>
      ${f.summary?`<p>${esc(f.summary)}</p>`:""}</div>
    <div class="pn"><button data-go="d${prevD}">← ${esc(D.depts[prevD].name)}</button><button data-go="d${nextD}">${esc(D.depts[nextD].name)} →</button></div>
  </div></div>
  <div class="grid g3 mt">${cards||'<div class="empty">No KPIs match the filters.</div>'}</div>
  ${bds}
  <div class="grid g3 mt">
    <div class="card fbc good"><h4>✅ What went well</h4><ul>${ulist(f.went_well)}</ul></div>
    <div class="card fbc bad"><h4>⚠️ Needs attention</h4><ul>${ulist(f.needs_attention)}</ul></div>
    <div class="card fbc rec"><h4>🎯 Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div>
  </div>
  ${acts.length?`<div class="card mt"><h3 class="ct">Action plan for ${esc(d.name)}</h3><table class="ap"><thead><tr><th>Priority</th><th>Action</th><th>Owner</th></tr></thead><tbody>${acts.map(a=>`<tr><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.action)}</td><td class="muted">${esc(a.owner)}</td></tr>`).join("")}</tbody></table></div>`:""}`;
}

function viewReport(){
  const i=L, rows=allRows(i), st=rows.map(r=>r.st), c=countSt(st), score=health(st), prev=health(rows.map(r=>r.prevSt));
  const ds=D.depts.map(d=>({d,...deptStats(d,i)}));
  const sc=ds.map(x=>`<tr><td><b style="font-weight:600">${esc(x.d.name)}</b></td>
    <td><span class="pill ${hcls(x.score)}"><i></i>${x.score??"—"} · ${hlabel(x.score)}</span></td>
    <td class="num">${x.c.good}</td><td class="num">${x.c.watch}</td><td class="num">${x.c.bad}</td>
    <td class="muted" style="white-space:normal">${esc(deptFb(x.d).summary||"")}</td></tr>`).join("");
  const plan=(FB.action_plan||[]).map((a,n)=>`<tr><td class="muted">${n+1}</td><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.department)}</td><td style="white-space:normal">${esc(a.action)}</td><td class="muted">${esc(a.owner)}</td></tr>`).join("");
  const secs=ds.map(x=>{
    const f=deptFb(x.d);
    const kt=x.d.kpis.map(k=>{const v=val(k,i); return `<tr><td>${esc(k.name)}</td><td class="num">${fmt(v,k.format)}</td><td class="num muted">${fmt(k.target,k.format)}</td><td class="num">${chip(k,pct(v,val(k,i-1)))}</td><td class="num">${chip(k,pct(v,val(k,i-12)))}</td><td>${pill(status(k,v))}</td></tr>`;}).join("");
    return `<div class="rsec"><h3>${esc(x.d.name)} <span class="pill ${hcls(x.score)}"><i></i>${x.score??"—"}/100</span></h3>
      ${f.summary?`<div class="rs">${esc(f.summary)}</div>`:""}
      <table class="rt"><thead><tr><th>KPI</th><th class="num">Value</th><th class="num">Target</th><th class="num">vs last month</th><th class="num">vs last year</th><th>Status</th></tr></thead><tbody>${kt}</tbody></table>
      <div class="rcols"><div><h4 class="good">What went well</h4><ul>${ulist(f.went_well)}</ul></div>
        <div><h4 class="bad">Needs attention</h4><ul>${ulist(f.needs_attention)}</ul></div>
        <div><h4 class="rec">Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div></div></div>`;
  }).join("");
  return `<article class="paper">
    <div class="eb">King of Cards · Monthly Performance Feedback Report</div>
    <h1>${esc(D.months_full[L])}</h1>
    <div class="meta">Prepared automatically from ${D.depts.length} Power BI reports · Generated ${esc(D.generated)} · Feedback by ${esc(FB.source||"—")}</div>
    <h2><span class="no">01</span>Executive summary</h2>
    <p class="lead">${esc(FB.overall_summary||"")}</p>
    <div class="kpis3">
      <div class="kb"><div class="l">Health score</div><div class="v" style="color:var(--${hcls(score)})">${score??"—"}<span class="muted" style="font-size:13px;font-weight:500">/100</span></div><div class="l">${prev==null?"":(score===prev?"unchanged":(score>prev?"▲ ":"▼ ")+Math.abs(score-prev)+" pts")} vs last month</div></div>
      <div class="kb"><div class="l">On track</div><div class="v" style="color:var(--good)">${c.good}</div><div class="l">of ${rows.length} KPIs</div></div>
      <div class="kb"><div class="l">Watch</div><div class="v" style="color:var(--watch)">${c.watch}</div><div class="l">close to target</div></div>
      <div class="kb"><div class="l">Off track</div><div class="v" style="color:var(--bad)">${c.bad}</div><div class="l">need action</div></div>
    </div>
    <h2><span class="no">02</span>Top priorities</h2>
    <ol class="prio">${(FB.top_priorities||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ol>
    <h2><span class="no">03</span>Department scorecard</h2>
    <table class="rt"><thead><tr><th>Department</th><th>Health</th><th class="num">On track</th><th class="num">Watch</th><th class="num">Off track</th><th>Verdict</th></tr></thead><tbody>${sc}</tbody></table>
    <h2><span class="no">04</span>Cross-department insights</h2>
    <ul class="ins">${(FB.cross_department_insights||[]).map(x=>`<li>${esc(x)}</li>`).join("")}</ul>
    <h2><span class="no">05</span>Action plan</h2>
    <table class="rt"><thead><tr><th>#</th><th>Priority</th><th>Department</th><th>Action</th><th>Owner</th></tr></thead><tbody>${plan||'<tr><td colspan="5" class="muted">No actions this month.</td></tr>'}</tbody></table>
    <h2><span class="no">06</span>Department feedback</h2>
    ${secs}
    <div class="rfoot">All figures come straight from Power BI. Status: on track = target met; watch = within the allowed margin; off track = beyond it.
      Health score = on track ×1 + watch ×½, as a share of KPIs with a target.</div>
  </article>`;
}

// ---------- chrome: sidebar, toolbar ----------
function renderNav(){
  const i=S.idx;
  $("#nav1").innerHTML=[["overview","◎","Overview"],["report","▤","Feedback report"],["table","☰","All KPIs"]]
    .map(([v,ic,l])=>`<a data-go="${v}" class="${S.view===v?"on":""}"><span class="ic">${ic}</span>${l}</a>`).join("");
  $("#nav2").innerHTML=D.depts.map((d,di)=>{ const x=deptStats(d,i);
    return `<a data-go="d${di}" class="${S.view==="d"+di?"on":""}"><span class="dot ${hcls(x.score)}"></span>${esc(d.name)}<span class="sc">${x.score??"—"}</span></a>`; }).join("");
}
function seg(el, opts, cur, onPick){
  el.innerHTML=opts.map(([v,l])=>`<button data-v="${v}" class="${String(cur)===String(v)?"on":""}">${l}</button>`).join("");
  el.onclick=e=>{const b=e.target.closest("button"); if(b) onPick(b.dataset.v);};
}
function renderBar(){
  const v=S.view, isD=v[0]==="d"&&v!=="d", isRep=v==="report";
  $("#vtitle").innerHTML = isRep?`Feedback report <small>${esc(D.months_full[L])}</small>`
    : isD?`${esc(D.depts[+v.slice(1)].name)} <small>${esc(D.months_full[S.idx])}</small>`
    : v==="table"?`All KPIs <small>${esc(D.months_full[S.idx])}</small>` : `Overview <small>${esc(D.months_full[S.idx])}</small>`;
  ["#f-dept","#f-status","#f-cmp","#f-range","#q"].forEach(s=>$(s).style.display=isRep?"none":"");
  $("#f-dept").style.display=(isRep||isD)?"none":"";
  $("#f-range").style.display=isD?"":"none";
  $("#f-cmp").style.display=(isRep||isD)?"none":"";
  const base=allRows(S.idx).filter(r=>isD?r.di===+v.slice(1):S.depts.has(r.d.name));
  const c=countSt(base.map(r=>r.st));
  seg($("#seg-status"),[["all",`All <span class="n">${base.length}</span>`],["bad",`<span class="dot bad"></span>Off <span class="n">${c.bad}</span>`],
    ["watch",`<span class="dot watch"></span>Watch <span class="n">${c.watch}</span>`],["good",`<span class="dot good"></span>On <span class="n">${c.good}</span>`]],
    S.status, x=>{S.status=x; render();});
  seg($("#seg-cmp"),[["target","Target"],["prev","Last month"],["ly","Last year"]], S.cmp, x=>{S.cmp=x; render();});
  seg($("#seg-range"),[[3,"3M"],[6,"6M"],[12,"12M"]], S.range, x=>{S.range=+x; render();});
  const n=S.depts.size;
  $("#ddb").innerHTML=`Departments: <b>${n===D.depts.length?"All":n}</b> ▾`;
  $("#ddp").innerHTML=`<div class="acts"><button data-all="1">Select all</button><button data-all="0">Clear</button></div>`+
    D.depts.map(d=>`<label><input type="checkbox" value="${esc(d.name)}" ${S.depts.has(d.name)?"checked":""}>${esc(d.name)}</label>`).join("");
}
function render(){
  renderNav(); renderBar();
  const v=S.view, el=$("#view");
  el.innerHTML = v==="report"?viewReport() : v==="table"?viewTable() : v[0]==="d"?viewDept(+v.slice(1)) : viewOverview();
  drawCharts();
}
function go(v){ S.view=v; window.scrollTo(0,0); render(); }

// ---------- events ----------
document.addEventListener("click", e=>{
  const g=e.target.closest("[data-go]"); if(g){ e.preventDefault(); go(g.dataset.go); return; }
  const sc=e.target.closest(".stat[data-status]"); if(sc){ S.status = S.status===sc.dataset.status?"all":sc.dataset.status; render(); return; }
  const th=e.target.closest("th[data-sort]"); if(th){ const k=th.dataset.sort; S.sort={key:k, dir:S.sort.key===k?-S.sort.dir:1}; render(); return; }
  const dd=$("#dd");
  if(e.target.closest("#ddb")){ dd.classList.toggle("open"); return; }
  const all=e.target.closest("[data-all]");
  if(all){ S.depts = all.dataset.all==="1" ? new Set(D.depts.map(d=>d.name)) : new Set(); render(); dd.classList.add("open"); return; }
  if(!e.target.closest("#ddp")) dd.classList.remove("open");
});
document.addEventListener("keydown", e=>{ if(e.key==="Enter"){ const g=e.target.closest&&e.target.closest("[data-go]"); if(g) go(g.dataset.go);} });
$("#ddp").addEventListener("change", e=>{ const cb=e.target; if(cb.type!=="checkbox") return;
  cb.checked?S.depts.add(cb.value):S.depts.delete(cb.value); render(); $("#dd").classList.add("open"); });
let qt; $("#q").addEventListener("input", e=>{ clearTimeout(qt); qt=setTimeout(()=>{S.q=e.target.value; render();},150); });
const msel=$("#month");
msel.innerHTML=D.months_full.map((m,i)=>i>0?`<option value="${i}">${esc(m)}${i===L?" (latest)":""}</option>`:"").reverse().join("");
msel.value=String(L);
msel.addEventListener("change", ()=>{ S.idx=+msel.value; render(); });

// theme
const root=document.documentElement;
function setTheme(t){ root.dataset.theme=t; $("#theme span").textContent = t==="dark"?"☀ Light mode":"☾ Dark mode"; try{localStorage.setItem("koc-theme",t);}catch(_){} }
try{ const saved=localStorage.getItem("koc-theme"); if(saved) setTheme(saved); else if(matchMedia("(prefers-color-scheme: dark)").matches) setTheme("dark"); }catch(_){}
$("#theme").addEventListener("click", ()=>{ setTheme(root.dataset.theme==="dark"?"light":"dark"); drawCharts(); });

// PDF: switch to the report, light theme, print
let themeBefore=null;
window.addEventListener("beforeprint", ()=>{ themeBefore=root.dataset.theme; root.dataset.theme="light"; if(S.view!=="report"){ S.view="report"; render(); } });
window.addEventListener("afterprint", ()=>{ if(themeBefore) root.dataset.theme=themeBefore; });
$("#pdf").addEventListener("click", ()=>{ go("report"); setTimeout(()=>window.print(), 150); });

let rt; window.addEventListener("resize", ()=>{ clearTimeout(rt); rt=setTimeout(drawCharts,120); });
render();
