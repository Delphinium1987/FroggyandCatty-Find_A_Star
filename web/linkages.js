"use strict";

const $ = id => document.getElementById(id);
const captions = {
  partial:"分区待补",not_queried:"未调用",
  linked:"等待取图", precovered:"已补点", awaiting_sol:"等待 Sol", evidence_incomplete:"图像证据不全",
  pixel_vetoed:"掩膜排除", rejected:"视觉排除", review_error:"复核出错", query_error:"星历查询失败",
  known_match:"已知匹配", mixed_known:"跨夜身份不一致", inconclusive:"待查证", confirmed_unmatched:"视觉确认 · 待终审",
  confirmed_itf_unmatched:"纯 ITF 天测 · 待终审",
  sol_reviewed:"已完成视觉复核", running:"运行中", interrupted:"已中断", failed:"失败", paused:"已暂停",
  two_night_hold:"两夜待补点", needs_images:"待补影像", verification_partial:"星历待补查",
  pausing:"暂停中", preparing:"准备中", complete:"已完成", queued:"排队中", ready:"可查看", error:"失败", idle:"待命",
  pending:"待排队", unmatched:"未匹配", no_exposure:"无相符曝光", unsupported_archive:"档案未覆盖",
  no_coverage:"无覆盖", fetch_error:"取图失败", partial_products:"裁图产品不全",
  fetching_cutouts:"取图中", sol_review:"等待 gpt-6.2-sol (max) 回执", mask_check:"检查掩膜",
  precheck_known:"首尾夜已知天体快查", deep_verify:"逐夜深查", starting:"准备中",
  parsing:"解析星表", downloading:"下载星表", publishing:"写入星表", validating:"校验文件", querying:"查询天区", known_filter:"已知天体快筛",
  confirmed_linkage:"确认跨夜轨链", suspect_linkage:"疑似轨链", reject:"排除", real_point_source:"真实点源",
  weak_point_source:"弱点源", artifact:"伪迹", empty_non_detection:"未探测", masked_gap:"掩膜缺口"
};
const statusText = s => captions[s] || s || "—";
const groups = {all:"全部",confirmed_unmatched:"待人工终审",awaiting_sol:"等待取图/Sol",known_match:"已知匹配",rejected:"已排除",error:"需重试",hold:"两夜待补点",manual:"待补证据"};
const funnelLabels = {confirmed_unmatched:"待终审",known_match:"已知匹配",rejected:"掩膜/排除",error:"待重试"};
const sourceNames = {itf:"MPC ITF",ps1:"PS1 DR2",mpcorb:"MPCORB",published:"MPC 已发表编号天测",known_filter:"星历快筛"};
const exportable = s => ["confirmed_unmatched","confirmed_itf_unmatched"].includes(s);
const categoryNames = {catalog:"星表摄取","link-run":"轨道链接","review-linkages":"取图与 Sol"};
const option = (label,value) => new Option(label,value);
const count = value => Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
const fmt = (value,digits=2) => Number.isFinite(value) ? value.toFixed(digits) : "—";
const sourceText = sources => [...new Set(sources.filter(Boolean))].map(s=>sourceNames[s] || s).join(" + ") || "来源待核";
const dateClock = ts => ts && Number.isFinite(Date.parse(ts)) ? new Date(ts).toISOString().slice(11,19) : "—";
function duration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  if(seconds>0 && seconds<1) return fmt(seconds,2)+" 秒";
  const s=Math.max(0,Math.round(seconds));
  if (s<60) return s+" 秒";
  if (s<3600) return Math.floor(s/60)+" 分 "+s%60+" 秒";
  return Math.floor(s/3600)+" 时 "+Math.floor(s%3600/60)+" 分";
}
function tone(s) {
  if (exportable(s)||["complete","confirmed_linkage","ready","unmatched","clear"].includes(s)) return "ok";
  if (["running","preparing","queued","linked","precovered","awaiting_sol","sol_reviewed"].includes(s)) return "active";
  if (["error","review_error","query_error","evidence_incomplete","verification_partial","needs_images","paused","pausing","inconclusive","timeout"].includes(s)) return "warn";
  if (["pixel_vetoed","rejected","mixed_known","failed","interrupted","reject"].includes(s)) return "err";
  return "";
}
function element(tag,text="") { const node=document.createElement(tag); node.textContent=text; return node; }
function put(id,text) { const el=$(id); if(el.textContent!==String(text)) el.textContent=text; }
function badge(id,state) { put(id,statusText(state)); $(id).dataset.tone=tone(state); }
function msg(value,error=false) { put("feedback",value); $("feedback").hidden=!value; $("feedback").dataset.tone=error?"err":""; }
async function api(path,data) {
  const res=await fetch(path,data===undefined ? {cache:"no-store"} :
    {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  if(!res.ok) { const body=await res.json().catch(()=>({})); throw new Error(body.error||"工作台请求失败 "+res.status); }
  return res.json();
}
const signatures = new WeakMap();
function changed(el,key) {
  const signature=JSON.stringify(key);
  if(signatures.get(el)===signature) return false;
  signatures.set(el,signature); return true;
}
function choices(el,options) {
  if(!changed(el,options.map(o=>[o.value,o.text]))) return;
  const old=el.value; el.replaceChildren(...options);
  if(options.some(o=>o.value===old)) el.value=old;
}
function metric(label,value,extra) {
  const box=element("div"); box.append(element("span",label),element("b",value));
  if(extra) box.append(element("small",extra));
  return box;
}
function metrics(id,rows) { if(changed($(id),rows)) $(id).replaceChildren(...rows.map(r=>metric(...r))); }
function bar(id,percent,active=false) {
  const el=$(id);
  if(percent==null && active) el.removeAttribute("value");
  else el.value=Math.max(0,Math.min(100,percent || 0));
}
function utc(e) { return e.utc || new Date((e.jd_utc-2440587.5)*86400000).toISOString(); }

const params=new URLSearchParams(location.search);
const requestedRun=params.get("run")||"";
const requestedSort=params.get("sort");
if(Array.from($("sort").options).some(o=>o.value===requestedSort)) $("sort").value=requestedSort;
const searchField=$("linkage-search");
let searchTerm=(params.get("q")||"").trim(), searchTimer=null;
searchField.value=searchTerm;
let run=/^[a-zA-Z0-9_-]{1,96}$/.test(requestedRun)?requestedRun:"";
let lastPage=null, statusFilter="all", offset=0, pageRequest=0, logRequest=0, timer=null;
let loadingUsage=false, nextUsageRead=0;
let preloadTimer=null;
let selected="", current=null, loadingId="", requestNumber=0, renderNumber=0;
let epochs=[], epochIndex=0, blink=null, reviewRun="", initialForm=true, initialReview=true;
let initialId=searchTerm ? null : params.get("control")==="shindo" ? "control-shindo" : params.get("id");
function closeOnStart(card,active) {
  const host=$(card+"-settings");
  if(active && host.dataset.running!=="true") host.open=false;
  host.dataset.running=String(active);
}
function renderCatalog(data) {
  const active=data.active_catalog_job, job=active || data.catalog_jobs[0];
  const wrapper=data.jobs.find(j=>["ingest-itf","ingest-ps1","sync-mpcorb","import-known-observations"].includes(j.kind));
  const starting=["queued","running"].includes(wrapper?.status) && !active;
  const state=starting?wrapper.status:job?.status || "idle";
  const c=starting?{}:(job?.counts||{}), pct=c.percent ?? (state==="complete"?100:null);
  metrics("source-health",[["MPC ITF · 点",count(data.sources.itf||0)],["PS1 DR2 · 点",count(data.sources.ps1||0)],
    ["MPCORB · 轨",data.mpcorb?.error?"缓存异常":data.mpcorb?count(data.mpcorb.orbits):"待同步",data.mpcorb?.updated?.slice(0,10)]]);
  $("source-health").lastChild.title=data.mpcorb?.error||"MPCORB 已知轨道缓存";
  badge("catalog-state",state); bar("catalog-bar",pct,!!active||starting);
  const src=sourceNames[job?.source]||"星表"; const scope=job?.scope||{};
  put("catalog-activity",starting?"正在启动摄取":job?src+(scope.stations?" ("+scope.stations+")":"")+" · "+statusText(c.phase||state):"等待首次摄取");
  put("catalog-pct",pct==null?"—":fmt(pct,pct%1?1:0)+"%");
  const figures=[];
  if(c.unit==="bytes") figures.push(fmt(c.current/1e6,1)+(c.total!=null?" / "+fmt(c.total/1e6,1)+" MB":" MB · 总量待定"));
  if(c.unit==="cones" || c.completed!=null) {
    figures.push(c.total===0?"无待查询锥区":"锥区 "+count(c.current??c.completed)+" / "+count(c.total??c.completed));
    if(c.skipped) figures.push("已跳过 "+count(c.skipped)+" 个已摄取锥区");
  }
  if(c.unit==="nights") figures.push("夜晚 "+count(c.current)+" / "+count(c.total)+" · 已筛 "+count(c.screened)+" 点");
  if(c.read!=null) figures.push("已读 "+count(c.read)+" 行");
  if(c.selected!=null) figures.push("入选 "+count(c.selected));
  else if(c.staged!=null) figures.push("暂存 "+count(c.staged));
  if(c.added!=null) figures.push("新增 "+count(c.added));
  if(c.rate_per_sec!=null && active) figures.push(fmt(c.rate_per_sec,1)+({rows:" 行/s",cones:" 锥/s",bytes:" B/s"}[c.rate_unit]||" /s"));
  put("catalog-metrics",figures.join(" · ") || (starting?"等待摄取进度":job?.error||"尚无摄取记录"));
  const elapsed=job?(Date.parse(active?new Date().toISOString():job.updated)-Date.parse(job.started))/1000:null;
  put("catalog-time",job && !starting?"耗时 "+duration(elapsed)+(active?" · 预计剩余 "+duration(c.eta_seconds):""):"");
  $("catalog-start").disabled=!!active||starting; closeOnStart("catalog",!!active||starting);
}
function renderWindows(r) {
  const host=$("windows"), windows=r?.window_states||[];
  if(changed(host,windows.map(w=>[w.first,w.last]))) {
    host.replaceChildren(...windows.map(()=>element("i")));
  }
  windows.forEach((w,i)=>{
    const node=host.children[i], hint="窗口 "+(i+1)+" · "+w.first+" 至 "+w.last+" · "+statusText(w.state==="done"?"complete":w.state)+(w.elapsed_s!=null?" · "+fmt(w.elapsed_s,1)+" 秒":"");
    const detail=hint+(w.ps1_pair_fits!=null?" · PS1 两夜定轨 "+count(w.ps1_pair_fits)+"，预算跳过 "+count(w.ps1_pairs_skipped):"");
    if(node.title!==detail) {node.className="window "+w.state; node.title=detail; node.setAttribute("aria-label",detail);}
  });
}
function setRunForm(r) {
  if(!r) return;
  const f=$("run-form").elements;
  for(const k of ["start","end","regime"]) f[k].value=r.config[k];
  f.name.value=r.name; f.three_nights.checked=r.config.min_nights>=3; f.year_precovery.checked=r.config.year_precovery;
  f.wide_pairs.checked=!!r.config.wide_pairs; f.seed_source.value=r.config.seed_run||"";
  f.ps1_pair_budget.value=r.config.ps1_pair_budget??"";
  delete f.ps1_pair_budget.dataset.edited;
}
function renderRun(data) {
  const active=data.runs.find(r=>["running","pausing"].includes(r.status));
  const prep=data.link_progress?.status==="preparing";
  const latest=data.jobs.find(j=>j.kind==="link-run"||j.kind==="recover-holds");
  const wrapper=["running","queued"].includes(latest?.status)?latest:null;
  const preparing=!active && (prep||!!wrapper);
  const lastRun=data.runs.find(r=>r.name===run)||data.runs[0];
  let failure=data.link_progress?.status==="interrupted"?data.link_progress:null;
  if(["failed","interrupted"].includes(latest?.status))
    failure={name:latest.args[1],started_at:latest.updated,error:latest.error};
  if(active || preparing || run && run!==failure?.name ||
    lastRun && Date.parse(failure?.started_at)<Date.parse(lastRun.updated)) failure=null;
  const name=prep?data.link_progress.name:wrapper?.args?.[1]||failure?.name;
  const r=active || (preparing||failure?data.runs.find(r=>r.name===name):lastRun);
  badge("run-state",preparing?"preparing":failure?"interrupted":r?.status||"idle");
  put("run-name",preparing||failure?name||"准备链接":r?.name||"暂无链接批次");
  put("window-count",r?.total?count(r.completed)+" / "+count(r.total)+" · "+fmt(r.completed*100/r.total,0)+"%":r?"无滑动窗口":"—");
  renderWindows(r);
  const windows=r?.active_windows||[];
  const scan=prep && data.link_progress.phase==="known_filter"?data.link_progress:null;
  const summary=windows.length?windows[0].first+" 至 "+windows[0].last+(windows.length>1?" 等 "+windows.length+" 窗":""):
    scan?"已知快筛 "+scan.night+" · "+scan.current+"/"+scan.total+" 夜 · 已筛 "+count(scan.screened)+" 点":
    preparing?"正在准备星表与日期窗口":failure?.error || r?.error || (r?"窗口"+statusText(r.status):"导入星表后可运行链接");
  const skipped=(r?.window_states||[]).reduce((n,w)=>n+(w.ps1_pairs_skipped||0),0);
  const deferred=r?.selection?.known_filter?.deferred;
  put("window-activity",[summary,skipped?"两夜预算跳过 "+count(skipped)+" 对":"",
    deferred?"历史根数快筛待查 "+count(deferred)+" 点":""].filter(Boolean).join(" · "));
  $("window-activity").title=windows.map(w=>w.first+" 至 "+w.last).join("\n");
  metrics("run-kpis",[["短轨迹",count(r?.tracklets??0)],["达到夜数门槛",count(r?.candidates??0)],["两晚留存",count(r?.held??0)],["跨源补点",count(r?.cross_source_precovered??0)]]);
  $("run-kpis").lastChild.title="其他星表的补入观测，按观测标识去重。全部补点 "+count(r?.precovered??0);
  put("window-speed",r?.rate_per_min?"吞吐 "+fmt(r.rate_per_min,1)+" 窗/min"+(active?" · 剩余 "+duration(r.eta_seconds):""):
    r?.window_seconds!=null?"窗口累计 "+duration(r.window_seconds):"等待窗口计时");
  if(initialForm) { if(!$("run-form").matches(":focus-within")) setRunForm(r); initialForm=false; }
  $("run-start").disabled=!!active||preparing; $("pause").disabled=active?.status!=="running";
  $("pause").dataset.run=active?.name||""; closeOnStart("run",!!active||preparing);
}
function applyFunnel(key,name) {
  searchField.value="";
  $("credit-role").value="all"; $("credit-status").value="all";
  $("run-filter").value=name||""; run=$("run-filter").value; setFilter(key);
}
function funnel(host,counts,name,interactive) {
  if(!changed(host,[counts,name,interactive])) return;
  host.replaceChildren(...Object.entries(funnelLabels).map(([key,label])=>{
    const n=counts?.[key]||0, card=element(interactive?"button":"div");
    card.dataset.tone=n?tone(key):"";
    card.append(element("span",label),element("b",count(n)));
    if(interactive) card.onclick=()=>applyFunnel(key,name);
    return card;
  }));
}
function renderReview(data) {
  const p=data.review_progress, active=p && ["running","pausing"].includes(p.status);
  const job=data.jobs.find(j=>j.kind==="review-linkages");
  const queued=["queued","running"].includes(job?.status);
  reviewRun=active?p.run:queued?job.args[1]:$("review-run").value;
  const r=data.runs.find(r=>r.name===reviewRun);
  const archived=r?.resumable_review;
  let shown=null;
  if(p?.run===reviewRun && (!queued || active)) shown=p;
  else if(!queued && archived) shown={...archived,status:archived.status==="running"?"interrupted":archived.status};
  else if(!queued) shown=r?.completed_review;
  const legacy=!shown && !queued && job?.result?.run===reviewRun?job.result:null;
  const failed=["failed","interrupted"].includes(job?.status) && job.args?.[1]===reviewRun &&
    (!shown?.updated_at || Date.parse(job.updated)>=Date.parse(shown.updated_at));
  const state=active?p.status:queued?job.status:failed?job.status:shown?.status || (legacy?"complete":"idle");
  const inflight=shown?.inflight||[], total=shown?.total??legacy?.processed, done=shown?.completed??legacy?.processed;
  const pct=total>0?100*done/total:null;
  badge("review-state",state); put("review-name",reviewRun||"暂无复核批次");
  put("review-pct",total===0?"0 条":total!=null?done+" / "+total+" · "+fmt(pct,0)+"%":"—"); bar("review-bar",pct,!!active||queued);
  const lines=inflight.map(i=>statusText(i.step)+" · "+i.linkage_id+" ("+i.n_nights+" 夜 / "+i.n_obs+" 点)");
  put("review-activity",lines.length?lines[0]+(lines.length>1?" · 共 "+lines.length+" 条在途":""):
    failed?job.error||"复核任务已中断":total===0?"本次清单无待处理轨链":shown||legacy?"本轮已处理 "+count(done)+" 条轨链":queued?"正在启动复核":
    r?"自动入审 ≥"+(r.review_min_nights??3)+" 夜 · 等待复核任务":"等待复核任务");
  $("review-activity").title=lines.join("\n");
  const s=shown?.slots;
  put("review-slots",s?"下载槽 "+s.download_active+"/"+s.download_limit+" · Sol 槽 "+s.sol_active+"/"+s.sol_limit+" · 深查 "+s.verify_active:
    "下载槽 — · Sol 槽 — · 深查 —");
  put("review-speed",active?"吞吐 "+fmt(shown.rate_per_min,1)+" 条/min · 剩余 "+duration(shown.eta_seconds):"");
  $("review-speed").hidden=!active;
  funnel($("funnel"),r?.status_counts||{},reviewRun,true);
  $("review-start").disabled=!r||!!active||queued;
  const resume=["paused","interrupted"].includes(shown?.status)||!!archived && !active && !queued;
  put("review-start",resume?"继续复核":"启动复核");
  $("review-start").dataset.resume=String(resume);
  $("pause-review").disabled=state!=="running"||!active;
  $("retry").disabled=!(r?.retryable??r?.status_counts.error)||!!active||queued;
  closeOnStart("review",!!active||queued);
}
function renderPreload(progress) {
  clearTimeout(preloadTimer);
  const label=$("preload");
  label.hidden=!progress?.total;
  if(label.hidden) return;
  const {state,loaded,total}=progress;
  label.dataset.tone=state==="ready"?"ok":state==="error"?"warn":"";
  label.title="全库轨链预读 "+count(loaded)+" / "+count(total);
  if(state==="ready") put("preload","预读完成");
  else if(state==="error") put("preload","预读待重试");
  else if(loaded>=total) put("preload","更新索引中");
  else put("preload","预读 "+Math.floor(loaded*100/total)+"%");
  if(state==="loading") {
    const seq=pageRequest;
    preloadTimer=setTimeout(async()=>{
      try {
        const latest=await api("/api/linkages/preload");
        if(seq===pageRequest && !document.hidden) renderPreload(latest);
      } catch {
        // The next scheduled queue refresh also includes the reader's progress.
      }
    },750);
  }
}
function renderQueue(data) {
  renderPreload(data.preload);
  const counts=data.status_counts;
  put("queue-count",count(counts.all)+" 条");
  const filters=$("filters");
  if(!filters.children.length) for(const [key,label] of Object.entries(groups)) {
    const b=element("button",label); b.className="chip"; b.dataset.key=key; b.append(element("b"));
    b.onclick=()=>setFilter(key); filters.append(b);
  }
  for(const b of filters.children) {
    b.hidden=["hold","manual"].includes(b.dataset.key) && !counts[b.dataset.key] && statusFilter!==b.dataset.key;
    b.lastChild.textContent=count(counts[b.dataset.key]||0); b.setAttribute("aria-pressed",String(b.dataset.key===statusFilter));
  }
  const list=$("list");
  if(changed(list,[searchTerm,data.linkages])) {
    list.replaceChildren(...data.linkages.map(item=>{
      const b=element("button"), title=element("div"), foot=element("div"), tag=element("span",statusText(item.queue_stage||item.status));
      b.className="link-row"; b.dataset.id=item.linkage_id; b.dataset.tone=tone(item.status); tag.className="badge"; tag.dataset.tone=tone(item.status);
      title.className="row-title"; title.append(element("strong",item.linkage_id),tag);
      const summary=element("div",[item.n_nights+" 夜",item.n_obs+" 点","弧长 "+fmt(item.arc_days,1)+" d","RMS "+fmt(item.rms,3)+"″"].join(" · "));
      summary.className="queue-data"; foot.className="row-foot";
      const source=element("span",sourceText(item.sources)+(item.precovered?" · 补 "+item.precovered+" 点":"")); source.className="source-tag"; foot.append(source);
      const dots=element("span"); dots.className="night-dots";
      for(const night of item.nights) { const d=element("i"), has=item.image_nights.includes(night); d.className="night-dot"+(has?" filled":""); d.title=night+(has?" · 有原图":" · 无原图"); dots.append(d); }
      foot.append(dots); b.append(title,summary,foot);
      b.onclick=()=>choose(item.linkage_id); return b;
    }));
    if(!data.linkages.length) {
      const hint=element("p",searchTerm?"未找到匹配的轨链编号。":"当前条件下没有轨链。");
      hint.className="meta"; list.append(hint);
    }
  }
  markSelection();
  put("range",data.total?(offset+1)+"–"+Math.min(offset+data.linkages.length,data.total)+" / "+count(data.total):"0 条");
  $("prev").disabled=offset===0; $("next").disabled=offset+data.linkages.length>=data.total;
  $("control").hidden=!data.has_control;
  const o=data.reported_outcomes;
  put("credit-totals","MPC 新编号 "+count(o.new_designation)+" · 发现 / 链接 / 天测署名 "+[o.discovery_credit,o.linkage_credit,o.measurement_credit].join(" / "));
}
function markSelection() {
  for(const b of $("list").querySelectorAll("button")) b.setAttribute("aria-current",String(b.dataset.id===selected));
}
function empty(data) {
  $("selection").hidden=true; $("empty-detail").hidden=false; badge("detail-state","idle");
  const filtered=!!run||statusFilter!=="all"||$("credit-role").value!=="all"||$("credit-status").value!=="all";
  if(searchTerm) {
    put("empty-title","未找到匹配的轨链");
    put("empty-help",filtered?"请核对编号，或取消其他筛选后在全部批次中搜索。":"请输入完整的轨链编号或编号前缀。");
  } else {
    put("empty-title",filtered?"当前筛选下没有候选轨链":"等待首批候选轨链");
    put("empty-help",filtered?"调整批次或状态，即可查看其他轨链。":"摄取星表并运行跨夜链接后，候选轨链和逐夜观测会出现在这里。");
  }
  put("clear-filters",searchTerm?"在全部批次中搜索":"清除筛选");
  $("clear-filters").hidden=!filtered;
  funnel($("empty-funnel"),data.status_counts,run,false);
  $("credit-nav").href=data.has_control?"/credit?id=control-shindo":"/credit";
}
function renderPage(data) {
  lastPage=data;
  choices($("run-filter"),[option("全部批次",""),...data.runs.map(r=>option(r.name,r.name))]);
  if($("run-filter").value!==run) $("run-filter").value=run;
  choices($("review-run"),data.runs.map(r=>option(r.name,r.name)));
  if(initialReview && data.runs.length) {
    const recent=run||data.review_progress?.run||data.jobs.find(j=>j.kind==="review-linkages")?.args?.[1];
    if(!$("review-form").matches(":focus-within") && data.runs.some(r=>r.name===recent)) $("review-run").value=recent;
    initialReview=false;
  }
  const live=data.has_active_jobs;
  document.body.classList.toggle("is-live",live);
  put("activity-text",live?data.active_job_count+" 项任务运行中 · 1.5s":"当前空闲 · 10s");
  put("sync-time",new Date().toISOString().slice(11,19)+" UTC");
  renderCatalog(data); renderRun(data); renderReview(data); renderQueue(data);
  if(initialId) {const id=initialId; initialId=null; choose(id); return;}
  if(searchTerm && selected && selected!=="control-shindo" && !data.linkages.some(row=>row.linkage_id===selected)) resetSelection();
  if(!selected && data.linkages.length) {
    const preferred=$("sort").value!=="points" && data.linkages.find(l=>exportable(l.status));
    choose((preferred||data.linkages[0]).linkage_id);
  }
  else if(!selected) empty(data);
  else {
    const row=data.linkages.find(l=>l.linkage_id===selected);
    if(row && current && !loadingId && (row.updated!==current.updated || row.status!==current.status ||
        JSON.stringify(row.credit?.roles)!==JSON.stringify(current.credit?.roles))) choose(selected);
    updateDetailActions();
  }
}
async function refreshUsage() {
  if(loadingUsage || Date.now()<nextUsageRead) return;
  loadingUsage=true;
  try {
    const storage=await api("/api/usage");
    put("quota-text",fmt(storage.bytes/1e9,1)+" / "+fmt(storage.limit_bytes/1e9,1)+" GB");
    bar("quota",storage.bytes*100/storage.limit_bytes);
    $("quota-text").title="";
  } catch {
    $("quota-text").title="暂时无法更新影像存储用量。";
  } finally {
    nextUsageRead=Date.now()+5000;
    loadingUsage=false;
  }
}
function logText(entry) { return dateClock(entry.ts)+" UTC · "+categoryNames[entry.category]+" · "+entry.message; }
async function refreshLogs() {
  const seq=++logRequest, drawer=!$("log-drawer").hidden, category=drawer?$("log-filter").value:"all";
  const data=await api("/api/linkages/logs?"+new URLSearchParams({category,tail:drawer?80:40}));
  if(seq!==logRequest) return;
  const entries=data.entries;
  const latest=entries.filter(e=>e.level!=="log").at(-1);
  if(latest) put("ticker",logText(latest));
  else if(lastPage?.jobs.length) {
    const job=lastPage.jobs.find(j=>category==="all" || (category==="catalog"?["ingest-itf","ingest-ps1","sync-mpcorb","import-known-observations"].includes(j.kind):j.kind===category));
    if(job) put("ticker",dateClock(job.updated)+" UTC · "+job.kind+" · "+statusText(job.status)+(job.error?" · "+job.error:""));
    else put("ticker","暂无该类别的任务记录");
  } else put("ticker","尚无任务记录");
  $("ticker").dataset.structured=String(!!latest);
  if(drawer && changed($("log-lines"),[category,entries])) {
    const host=$("log-lines"), top=host.scrollTop;
    host.replaceChildren(...entries.map(e=>{const line=element("div"); line.className="log-row"; line.dataset.level=e.level;
      line.append(element("time",dateClock(e.ts)),element("small",categoryNames[e.category]),element("span",e.message)); return line;}));
    if(!entries.length) host.textContent="此日志流暂无记录。";
    host.scrollTop=$("auto-scroll").checked?host.scrollHeight:top;
  }
}
function schedule(ms) {
  clearTimeout(timer);
  if(!document.hidden) timer=setTimeout(refresh,ms);
}
async function refresh() {
  clearTimeout(timer);
  const seq=++pageRequest, q=new URLSearchParams({offset,run,usage:0,status:statusFilter,sort:$("sort").value,
    credit_role:$("credit-role").value,credit_status:$("credit-status").value});
  if(searchTerm) q.set("q",searchTerm);
  refreshLogs().catch(e=>{if(seq===pageRequest) msg(e.message,true);});
  try {
    const data=await api("/api/linkages?"+q);
    if(seq!==pageRequest || document.hidden) return;
    if(!data.status_counts || !Array.isArray(data.runs) || (searchTerm && data.search===undefined)) {
      msg("当前端口仍在运行旧版服务。请双击项目中的 panstarrs.cmd 打开新版跨夜工作台。",true);
      put("activity-text","旧版服务"); return;
    }
    if(run && !data.runs.some(r=>r.name===run)) {
      msg("找不到批次 "+run+"，已显示全部批次。",true);
      run=""; setFilter(statusFilter); return;
    }
    if(offset && offset>=data.total) {offset=Math.max(0,Math.floor((data.total-1)/50)*50); refresh(); return;}
    renderPage(data);
    refreshUsage();
    if($("ticker").dataset.structured==="false" && $("log-filter").value==="all" && data.jobs.length) {
      const j=data.jobs[0]; put("ticker",dateClock(j.updated)+" UTC · "+j.kind+" · "+statusText(j.status)+(j.error?" · "+j.error:""));
    }
  } catch(e) {
    if(seq!==pageRequest || document.hidden) return;
    msg(e.message,true);
  }
  schedule(lastPage?.has_active_jobs?1500:10000);
}
function setFilter(value) {
  clearTimeout(searchTimer);
  searchTerm=searchField.value.trim();
  const url=new URL(location.href);
  const sort=$("sort").value;
  if((url.searchParams.get("run")||"")!==run || (url.searchParams.get("q")||"")!==searchTerm ||
      (url.searchParams.get("sort")||"priority")!==sort) {
    if(run) url.searchParams.set("run",run); else url.searchParams.delete("run");
    if(searchTerm) url.searchParams.set("q",searchTerm); else url.searchParams.delete("q");
    if(sort==="priority") url.searchParams.delete("sort"); else url.searchParams.set("sort",sort);
    initialId=null;
    url.searchParams.delete("id"); url.searchParams.delete("control");
    history.replaceState(null,"",url);
  }
  statusFilter=value; offset=0; $("list").scrollTop=0; resetSelection(); refresh();
}
function toggleLog() {
  const drawer=$("log-drawer"); drawer.hidden=!drawer.hidden;
  for(const id of ["log-toggle","activity-badge"]) $(id).setAttribute("aria-expanded",String(!drawer.hidden));
  put("log-chevron",drawer.hidden?"⌄":"⌃"); refreshLogs().catch(e=>msg(e.message,true));
}
async function post(path,payload,message) {
  try { await api("/api/linkages/"+path,payload); msg(message); await refresh(); }
  catch(e) {msg(e.message,true);}
}
function start(kind,settings) { return post("start",{kind,settings},"已提交任务，等待进程回报。"); }
function setCatalogMode() {
  const kind=$("source").value, mode=$("ps1-mode").value;
  $("itf-params").hidden=$("itf-params").disabled=kind!=="ingest-itf";
  $("ps1-params").hidden=$("ps1-params").disabled=kind!=="ingest-ps1";
  for(const key of ["cone","grid"]) $(key+"-params").hidden=$(key+"-params").disabled=mode!==key;
  $("radius-param").hidden=mode==="csv"; $("catalog-form").elements.radius.disabled=mode==="csv";
  const csv=kind==="ingest-ps1" && mode==="csv";
  $("element-epoch").hidden=kind!=="sync-mpcorb";$("catalog-form").elements.epoch_date.disabled=$("element-epoch").hidden;
  $("file-param").hidden=kind==="ingest-ps1" && !csv;
  const published=kind==="import-known-observations";
  const file=$("catalog-form").elements.file; file.disabled=$("file-param").hidden; file.required=csv||published;
  put("file-label",csv?"CasJobs CSV 本地路径":published?"已发表 MPC80 文件路径":"本地文件（可选）");
}
$("source").onchange=$("ps1-mode").onchange=setCatalogMode;
for(const b of document.querySelectorAll("[data-stations]")) b.onclick=()=>{$("catalog-form").elements.stations.value=b.dataset.stations;};
$("catalog-form").onsubmit=ev=>{
  ev.preventDefault(); const f=new FormData(ev.target), s=$("source").value, mode=$("ps1-mode").value;
  const settings=Object.fromEntries(f);
  if(!settings.file) delete settings.file;
  if(!settings.epoch_date) delete settings.epoch_date;
  for(const k of ["ra","dec","radius","workers"]) if(k in settings) settings[k]=Number(settings[k]);
  if(s==="ingest-ps1") settings.mode=mode;
  start(s,settings);
};
$("run-form").onsubmit=ev=>{
  ev.preventDefault(); const f=new FormData(ev.target);
  if(f.get("seed_source")?.trim())return start("recover-holds",{source:f.get("seed_source").trim(),
    name:f.get("name"),workers:Number(f.get("workers")),year_precovery:f.has("year_precovery")});
  start("link-run",{name:f.get("name"),start:f.get("start"),end:f.get("end"),regime:f.get("regime"),
    workers:Number(f.get("workers")),min_nights:f.has("three_nights")?3:2,year_precovery:f.has("year_precovery"),wide_pairs:f.has("wide_pairs"),
    ...(f.get("ps1_pair_budget")?{ps1_pair_budget:Number(f.get("ps1_pair_budget"))}:{})});
};
function reviewSettings() {
  const f=new FormData($("review-form"));
  return {limit:Number(f.get("limit")),downloads:Number(f.get("downloads")),sol_concurrency:Number(f.get("sol_concurrency")),
    images_only:f.has("images_only"),precheck_known:f.has("precheck_known"),require_sb_ident:f.has("require_sb_ident")};
}
$("review-form").onsubmit=ev=>{
  ev.preventDefault();
  start("review-linkages",{...reviewSettings(),name:$("review-run").value,resume:$("review-start").dataset.resume==="true"});
};
for(const form of document.querySelectorAll(".stage-card form")) form.addEventListener("invalid",()=>{
  form.closest("details").open=true;
},true);
function searchQueue() {
  clearTimeout(searchTimer);
  if(searchTerm!==searchField.value.trim()) setFilter(statusFilter);
}
function clearSearch() {
  searchField.value="";
  searchQueue();
  searchField.focus();
}
$("queue-search").onsubmit=event=>{event.preventDefault(); searchQueue();};
searchField.oninput=()=>{
  clearTimeout(searchTimer);
  if(!searchField.value.trim()) searchQueue();
  else searchTimer=setTimeout(searchQueue,220);
};
searchField.onkeydown=event=>{
  if(event.key==="Escape" && !event.isComposing) {event.preventDefault(); clearSearch();}
};
$("clear-search").onclick=clearSearch;
$("run-filter").onchange=()=>{
  run=$("run-filter").value; const r=lastPage?.runs.find(r=>r.name===run);
  if(r) {setRunForm(r); $("review-run").value=run;}
  setFilter(statusFilter);
};
$("review-run").onchange=()=>{if(lastPage) renderReview(lastPage);};
$("run-form").elements.name.onchange=()=>{
  const f=$("run-form").elements,r=lastPage?.runs.find(r=>r.name===f.name.value);
  if(r) setRunForm(r);
  else {
    if(!f.three_nights.dataset.edited) f.three_nights.checked=true;
    if(!f.ps1_pair_budget.dataset.edited) f.ps1_pair_budget.value="";
  }
};
$("run-form").elements.ps1_pair_budget.oninput=event=>{event.target.dataset.edited="true";};
$("run-form").elements.three_nights.onchange=event=>{event.target.dataset.edited="true";};
for(const id of ["credit-role","credit-status","sort"]) $(id).onchange=()=>setFilter(statusFilter);
$("clear-filters").onclick=()=>{run=""; $("run-filter").value=""; $("credit-role").value=$("credit-status").value="all"; setFilter("all");};
for(const [id,step] of [["prev",-50],["next",50]]) $(id).onclick=()=>{
  offset=Math.max(0,offset+step);
  $("list").scrollTop=0;
  resetSelection();
  refresh();
};
$("pause").onclick=()=>post("pause",{name:$("pause").dataset.run},"已请求暂停链接，正在收尾当前窗口。");
$("pause-review").onclick=()=>post("review-pause",{name:reviewRun},"已请求暂停复核，正在收尾已派发的轨链。");
$("retry").onclick=()=>{
  if($("review-form").reportValidity()) post("review-retry",{name:reviewRun,settings:reviewSettings()},"已按当前参数提交失败项重试。");
};
$("control").onclick=()=>choose("control-shindo");
$("console-toggle").onclick=()=>{
  const box=$("pipeline"); box.hidden=!box.hidden;
  $("console-toggle").setAttribute("aria-expanded",String(!box.hidden)); put("console-toggle",box.hidden?"展开控制台":"收起控制台");
};
$("activity-badge").onclick=$("log-toggle").onclick=toggleLog;
$("log-filter").onchange=()=>{
  $("download-log").href="/api/linkages/log-download?"+new URLSearchParams({category:$("log-filter").value});
  refreshLogs().catch(e=>msg(e.message,true));
};
$("copy-log").onclick=async()=>{
  try {const data=await api("/api/linkages/logs?"+new URLSearchParams({category:$("log-filter").value,tail:80}));
    await navigator.clipboard.writeText(data.entries.map(logText).join("\n")); msg("已复制 "+data.entries.length+" 行日志。");}
  catch(e) {msg(e.message,true);}
};
document.addEventListener("visibilitychange",()=>{
  if(document.hidden) {clearTimeout(timer); clearTimeout(preloadTimer); ++pageRequest; ++logRequest;}
  else refresh();
});
window.addEventListener("pageshow",e=>{if(e.persisted) refresh();});
document.addEventListener("DOMContentLoaded",()=>{setCatalogMode(); refresh();});
