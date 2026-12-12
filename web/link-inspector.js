"use strict";

const creditRoles = {discovery:"发现署名",linkage:"轨道链接",measurement:"独立测量"};
const creditStatuses = {supported:"有依据",pending:"待补证",not_applicable:"不适用",confirmed:"已有确认"};
const parties = {team:"本团队",external:"外部参与方",unknown:"归属待核"};
const eventKinds = {submitted:"发送记录",received:"收到回执",accepted:"收录",
  designation:"记录已有编号",new_designation:"MPC 新分配编号",discovery_credit:"发现归属",linkage_credit:"链接归属",
  measurement_credit:"测量归属",correction_credit:"更正测量归属",published:"观测发表",archived:"观测归档"};
const dateLabels={event:"事件日期",discovery_observation:"发现观测日期",reference_checked:"核查日期"};
const creditFields = {
  name:"姓名或机构", party:"贡献方", reference:"来源", designation:"天体编号", date:"证据日期",
  epochs:"关联历元", observer:"观测者", measurer:"测量者", submitter:"提交者", model:"工具或模型",
  obs_code:"台站", astCat:"参考星表", ra_deg:"实测赤经 °", dec_deg:"实测赤纬 °",
  measured_at:"测量时间", submitted_at:"提交时间", received_at:"历史回执时间", recorded_at:"登记时间",
  jd_utc:"独立天测采用的曝光中点（UTC）",ra:"独立实测赤经 °",dec:"独立实测赤纬 °",
  image:"原图",method:"测量方法",itf:"ITF 查重",published:"已发表观测查重",status:"状态",evidence:"依据"
};
function readable(value) {
  if (Array.isArray(value)) return value.map(readable).filter(Boolean).join("、");
  if (value && typeof value==="object") return Object.entries(value).filter(([,v])=>v!=null && v!=="")
    .map(([k,v])=>(creditFields[k]||k)+" "+
      (k==="jd_utc" && typeof v==="number" ? utc({jd_utc:v}):readable(v))).join(" · ");
  return value==null ? "" : String(value);
}
function roleState(value) {
  const code=typeof value==="string"?value:value?.status;
  return creditStatuses[code] || code || "缺少评估";
}
function measurementFor(epoch) {
  if(epoch.is_missing_pred || !epoch.det_id) return null;
  return current?.credit?.epochs?.find(e=>e.id===epoch.det_id);
}
function roleDetail(value) {
  if(!value) return "缺少评估";
  return [roleState(value),readable(value.name),parties[value.attribution],readable(value.reason),
    readable(value.evidence)].filter(Boolean).join(" · ");
}
function evidenceEvents(rows) {
  const ul=document.createElement("ul");
  for(const entry of rows) {
    const text=[eventKinds[entry.kind]||entry.kind,entry.name,parties[entry.party],entry.designation,
      entry.obs_code?"台站 "+entry.obs_code:"",(dateLabels[entry.date_basis]||"事件日期")+" "+entry.date,
      entry.date_basis==="discovery_observation"?"公布日期 "+(entry.publication_date||"未列出"):"",
      entry.checked_at?"核查时间 "+entry.checked_at:"",readable(entry.epochs),entry.reference].filter(Boolean);
    const item=element("li",text.join(" · "));
    for(const url of String(entry.reference||"").match(/https?:\/\/[^\s<>；，。]+/gi)||[]) {
      const a=element("a","查看来源");a.href=url;
      a.target="_blank";a.rel="noopener noreferrer";item.append(" ",a);
    }
    ul.append(item);
  }
  return ul;
}
function showCredit(data) {
  const assessed=data.credit;
  const roles=$("credit-roles");roles.replaceChildren();
  for(const [key,name] of Object.entries(creditRoles)) {
    const v=assessed?.roles?.[key], card=document.createElement("div");
    card.append(element("strong",name+" · "+roleState(v)));
    const desc=[v?.name,parties[v?.attribution],v?.reason,v?.evidence].map(readable).filter(Boolean);
    if(desc.length) card.append(element("p",Array.from(new Set(desc)).join(" · ")));
    roles.append(card);
  }
  const submitter=assessed?.submitter;
  $("credit-submitter").textContent="实际提交者 · "+[roleState(submitter),readable(submitter?.name),
    parties[submitter?.attribution],readable(submitter?.reason),readable(submitter?.evidence)].filter(Boolean).join(" · ");
  const official=$("credit-official");
  official.replaceChildren(element("strong","官方归属记录"));
  if(assessed?.official?.length) official.append(evidenceEvents(assessed.official));
  else official.append(element("p","尚无官方归属记录。"));
  const src=assessed?.discovery_source;
  if(src?.status==="query_error" || src?.status==="unknown")
    official.append(element("p",(src.status==="query_error"?"最近 MPC 查询失败":"最近查询未找到精确编号")+
      " · "+(src.checked_at||"")+(src.error?" · "+src.error:"")));
  $("lookup-discovery").hidden=!assessed?.mpc_number;
  $("lookup-discovery").disabled=false;
  $("credit-events").replaceChildren(evidenceEvents(assessed?.events||[]));
  $("credit-history").hidden=!assessed?.events?.length;
  $("credit-register").href="/credit?"+new URLSearchParams({id:data.linkage_id||selected});
  $("credit-register").textContent=selected==="control-shindo"?"查看署名证据":"登记署名证据";
  $("download-credit").disabled=!assessed;
}

function renderEpochCredit(e) {
  const origin=measurementFor(e);
  const epochCredit=$("credit-epoch");
  epochCredit.replaceChildren(element("strong","当前历元的测量依据"));
  if(e.is_missing_pred || !e.det_id) epochCredit.append(element("p","回推找图位置，无实测署名。"));
  else {
    epochCredit.append(element("p",[e.det_id,e.obs_code,utc(e),roleDetail(origin?.measurement)].join(" · ")));
    if(origin) {
      const rows=[
        ["原观测编号",origin.original_designation||origin.tracklet_id],["原曝光",origin.exposure_id],
        ["原测量者",origin.original_measurer],["原提交者",origin.original_submitter],
        ["原提交时间",origin.original_submitted_at],["归档时间",origin.archived_at],["发表时间",origin.published_at],
        ["独立测量时间",origin.measured_at],["本次提交者",origin.submitter],["本次提交时间",origin.submitted_at],
        ["收件回执",origin.receipt],["收件时间",origin.receipt_at],["已上报",
          ({yes:"是",no:"否",unknown:"待核"})[origin.already_reported]],
        ["逐观测查重",readable(origin.report_checks)]];
      const dl=document.createElement("dl");
      for(const [label,value] of rows) dl.append(element("dt",label),element("dd",value||"未载明"));
      const details=document.createElement("details");
      details.append(element("summary","原观测来源、人员及各独立时间"),dl);
      if(origin.source_url)
        details.append(element("p","来源 · "+origin.source_url));
      epochCredit.append(details);
    }
    const facts=readable(origin?.facts);
    if(facts) epochCredit.append(element("p",facts));
    const notices=(current?.credit?.events||[]).filter(r=>r.epochs?.includes(e.det_id));
    if(notices.length) epochCredit.append(evidenceEvents(notices));
  }
}
const bitNames=["DETECTOR","FLAT","DARK","BLANK","CTE","SAT","LOW","SUSPECT","CR","SPIKE","GHOST","STREAK","STARCORE","CONV.BAD","CONV.POOR"];
const products={warp:"Warp 科学原图",stack:"Stack 静态底图",diff:"Diff 近似差分"};
const sourceStates={clear:"未匹配",match:"匹配",error:"查询失败",timeout:"超时",skipped:"跳过",not_queried:"未查询",pending:"待查询",ok:"已查询"};
const bitmaps=new Map();
let night="", blinkStack=false, residualPoints=[], chosenTab="verdict";
function resetSelection() {
  if($("inspection-dialog").open) $("inspection-dialog").close();
  ++requestNumber; ++renderNumber; stopBlink(); current=null; selected=""; loadingId=""; epochs=[]; night="";
  $("selection").hidden=true; $("empty-detail").hidden=false; markSelection();
}
function updateDetailActions() {
  if(!current) return;
  const control=selected==="control-shindo";
  const reviewing=lastPage?.review_progress && ["running","pausing"].includes(lastPage.review_progress.status);
  const busy=reviewing || lastPage?.jobs.some(j=>j.kind==="review-linkages" && ["running","queued"].includes(j.status));
  for(const id of ["review-one","verify-one","verify-strict"]) $(id).disabled=control||busy||!current.runs?.length;
  $("verify-strict").hidden=!current.evidence?.verification?.nights?.some(r=>["timeout","partial"].includes(r.evidence?.jpl_sb_ident?.status));
  $("export").disabled=control||!exportable(current.status);
  $("export").title=$("export").disabled?"待人工终审的轨链可导出 Find_Orb / ADES 包":"导出 Find_Orb / ADES 包";
}
async function choose(id) {
  const same=current && selected===id;
  if(!same) {
    resetSelection(); selected=id; markSelection(); put("empty-title","正在读取轨链证据");
    put("empty-help",id); $("empty-funnel").replaceChildren(); signatures.delete($("empty-funnel"));
    $("clear-filters").hidden=true;
  }
  loadingId=id; const seq=++requestNumber;
  try {
    const data=await api("/api/linkage?"+new URLSearchParams({id}));
    if(seq!==requestNumber) return;
    const previous=same?epochs[epochIndex]:null;
    current=data; selected=id; loadingId="";
    $("selection").hidden=false; $("empty-detail").hidden=true;
    badge("detail-state",data.status); put("link-title",id==="control-shindo"?"(21390) Shindo · 已知实测对照":id);
    const measured=data.epochs||[], src=sourceText(measured.map(e=>e.source));
    put("detail-meta",src+" · "+count(data.n_nights)+" 夜 · "+count(data.n_obs)+" 个实测点");
    const o=data.orbit||{};
    metrics("orbit-kpis",[["半长轴 a / au",fmt(o.a,4)],["离心率 e",fmt(o.e,5)],["倾角 i / °",fmt(o.i,3)],["近日距 q / au",fmt(o.q,4)],
      ["拟合 RMS / ″",fmt(data.rms,3)],["观测弧长 / d",fmt(data.arc_days,2)]]);
    epochs=data.evidence?.epochs?.length?data.evidence.epochs:measured;
    let idx=previous?epochs.findIndex(e=>frameKey(e)===frameKey(previous)):-1;
    if(idx<0) idx=epochs.findIndex(e=>!e.is_missing_pred && e.images?.warp);
    if(idx<0) idx=epochs.findIndex(e=>!e.is_missing_pred);
    epochIndex=Math.max(0,idx); night=epochs[epochIndex]?.night||"";
    showCredit(data); $("credit-nav").href=$("credit-register").href;
    renderTimeline(); renderVerdicts(); astrometryTable(); selectFrame(epochIndex); updateDetailActions();
    if(chosenTab==="epochs") drawResiduals();
  } catch(e) {
    if(seq!==requestNumber) return;
    loadingId=""; msg(e.message,true);
    if(!same) {resetSelection(); if(lastPage) empty(lastPage); put("empty-title","轨链证据读取失败"); put("empty-help",e.message);}
  }
}
function frameKey(e) { return e.det_id || [e.night,e.obs_code,e.archive_warp||e.jd_utc].join("/"); }
function nightIndices(value=night) { return epochs.flatMap((e,i)=>e.night===value?[i]:[]); }
function nights() { return [...new Set(epochs.map(e=>e.night))].sort(); }
function renderTimeline() {
  const host=$("timeline"), dates=nights();
  const rows=dates.map((n,i)=>{
    const group=nightIndices(n).map(i=>epochs[i]);
    const pred=group.filter(e=>e.is_missing_pred).length;
    const absent=group.filter(e=>e.status==="unsupported_archive").length;
    const missing=group.filter(e=>e.status && !["unsupported_archive","not_queried"].includes(e.status) && !e.images?.warp).length;
    const span=pred?(group.length-pred)+" 实测 + "+pred+" 回推":group.length+" 实测";
    return [n,i+1,[span,absent && absent+" 原图未收录",missing && missing+" 缺图"].filter(Boolean).join(" · ")];
  });
  if(changed(host,rows)) host.replaceChildren(...rows.map(([n,i,info])=>{
    const b=element("button"); b.dataset.night=n; b.title=n+" · "+info; b.append(element("b","N"+i+" · "+n.slice(5)),element("small",info));
    b.onclick=()=>{stopBlink();selectFrame(nightIndices(n)[0]);}; return b;
  }));
}
function selectFrame(index) {
  if(!epochs.length) {++renderNumber; $("images").replaceChildren(element("p","暂无观测历元")); $("blink").disabled=true; return;}
  epochIndex=index; const e=epochs[index]; night=e.night;
  for(const b of $("timeline").children) b.setAttribute("aria-pressed",String(b.dataset.night===night));
  choices($("epoch"),nightIndices().map(i=>{
    const p=epochs[i]; return option(utc(p).slice(11,23)+" · "+p.obs_code+" · "+(p.band||"—")+(p.is_missing_pred?" · 缺帧回推":""),i);
  }));
  $("epoch").value=String(index);
  put("frame-info",night+" · UTC");
  const images=nightIndices().filter(i=>epochs[i].images?.warp);
  $("blink").disabled=!(images.length>1 || (images.length===1 && epochs[images[0]].images.stack));
  if($("blink").disabled && blink) stopBlink();
  for(const tr of $("epoch-table").children) tr.setAttribute("aria-current",String(tr.dataset.id===e.det_id));
  renderEpochCredit(e); drawFrame(); if(chosenTab==="epochs") drawResiduals();
}
function stopBlink() {clearInterval(blink);blink=null;blinkStack=false;put("blink","▷ 闪烁");$("blink").setAttribute("aria-pressed","false");}
function toggleBlink() {
  if(blink) {stopBlink();drawFrame();return;}
  if(!current || $("blink").disabled) return;
  const withImages=()=>nightIndices().filter(i=>epochs[i].images?.warp);
  const first=withImages(); if(!first.includes(epochIndex)) selectFrame(first[0]);
  put("blink","Ⅱ 停止闪烁"); $("blink").setAttribute("aria-pressed","true");
  blink=setInterval(()=>{
    const candidates=withImages();
    if(candidates.length>1) selectFrame(candidates[(candidates.indexOf(epochIndex)+1)%candidates.length]);
    else if(candidates.length && epochs[epochIndex]?.images?.stack) {blinkStack=!blinkStack;drawFrame();}
    else stopBlink();
  },750);
}
function stepFrame(delta,byNight) {
  if(!epochs.length) return;
  stopBlink(); const values=byNight?nights():nightIndices(), at=values.indexOf(byNight?night:epochIndex);
  const target=values[(at+delta+values.length)%values.length];
  selectFrame(byNight?nightIndices(target)[0]:target);
}
function jumpToPoint(id) {
  const i=epochs.findIndex(e=>e.det_id===id);
  if(i<0) return;
  stopBlink(); selectFrame(i); $("timeline").scrollIntoView({block:"nearest"});
}
function imageUrl(path) {
  return "/linkage-image/"+encodeURIComponent(selected)+"/"+path.split("/").map(encodeURIComponent).join("/");
}
function bitmap(path) {
  const url=imageUrl(path);
  if(!bitmaps.has(url)) {
    const img=new Image();img.src=url;
    bitmaps.set(url,img.decode().then(()=>img).catch(err=>{bitmaps.delete(url);throw err;}));
    if(bitmaps.size>96) bitmaps.delete(bitmaps.keys().next().value);
  }
  return bitmaps.get(url);
}
function maskLayer(img) {
  const layer=element("canvas"); layer.width=img.width;layer.height=img.height;
  const ctx=layer.getContext("2d");ctx.drawImage(img,0,0);
  const px=ctx.getImageData(0,0,img.width,img.height);
  for(let i=0;i<px.data.length;i+=4) {const a=px.data[i];px.data.set([195,107,247,Math.round(a*.6)],i);}
  ctx.putImageData(px,0,0);return layer;
}
function drawMarkers(ctx,e) {
  const p=e.position_px,q=e.predicted_position_px;
  if(p && !e.is_missing_pred) {ctx.strokeStyle="#ff6767";ctx.beginPath();ctx.arc(p[0]+.5,p[1]+.5,5,0,2*Math.PI);ctx.stroke();}
  if(!q) return;
  ctx.strokeStyle="#62c5ff";ctx.beginPath();ctx.moveTo(q[0]-3.5,q[1]+.5);ctx.lineTo(q[0]+4.5,q[1]+.5);
  ctx.moveTo(q[0]+.5,q[1]-3.5);ctx.lineTo(q[0]+.5,q[1]+4.5);ctx.stroke();
  if(e.is_missing_pred) {ctx.strokeStyle="#ffd458";ctx.setLineDash([2,2]);ctx.strokeRect(q[0]-6.5,q[1]-6.5,14,14);ctx.setLineDash([]);}
}
function diagnostics(e) {
  const d=e.diagnostics||{}, flags=d.mask_flags_int;
  const bits=flags!=null?bitNames.filter((_,i)=>flags & (1<<i)):[];
  const vote=current.evidence?.sol?.epoch_verdicts?.find(v=>v.utc===e.utc && v.det_id===e.det_id);
  const facts=[statusText(e.status||"待取图"),e.detail,e.is_missing_pred?"缺帧回推":null,
    flags!=null?"掩膜 0x"+flags.toString(16).toUpperCase()+" "+(bits.join(" / ")||"无标志"):null,
    d.rotation_span_deg!=null?"同夜旋转跨度 "+fmt(d.rotation_span_deg,1)+"°":null,
    d.ghost_warning?"疑似鬼影":null,vote?"Sol · "+statusText(vote.verdict)+" "+(vote.reason||""):null];
  put("diagnostics",facts.filter(Boolean).join(" · "));
}
function setupCanvas(canvas,height) {
  const width=Math.max(1,canvas.clientWidth), ratio=window.devicePixelRatio||1;
  canvas.width=Math.round(width*ratio);canvas.height=Math.round(height*ratio);
  const ctx=canvas.getContext("2d");ctx.setTransform(ratio,0,0,ratio,0,0);
  const css=getComputedStyle(canvas);
  return {ctx,w:width,h:height,line:css.getPropertyValue("--line"),ink:css.getPropertyValue("--muted"),accent:css.getPropertyValue("--accent")};
}
function drawSkyPath(canvas,e) {
  const {ctx,w,h,line,ink,accent}=setupCanvas(canvas,canvas.clientHeight);
  const points=current.epochs.filter(p=>Number.isFinite(p.ra_deg)&&Number.isFinite(p.dec_deg));
  if(!points.length) return;
  const reference=points[0], projected=points.map(p=>({
    x:((p.ra_deg-reference.ra_deg+540)%360-180)*Math.cos(reference.dec_deg*Math.PI/180),
    y:p.dec_deg-reference.dec_deg, id:p.det_id
  }));
  const xs=projected.map(p=>p.x),ys=projected.map(p=>p.y), xmin=Math.min(...xs),xmax=Math.max(...xs),ymin=Math.min(...ys),ymax=Math.max(...ys);
  const scale=Math.min((w-40)/Math.max(xmax-xmin,.00001),(h-38)/Math.max(ymax-ymin,.00001));
  const coord=p=>[w/2+(p.x-(xmin+xmax)/2)*scale,h/2-3-(p.y-(ymin+ymax)/2)*scale];
  ctx.strokeStyle=line;ctx.lineWidth=.8;ctx.beginPath();
  for(let x=12;x<w;x+=24) {ctx.moveTo(x,5);ctx.lineTo(x,h-18);}
  for(let y=8;y<h-16;y+=20) {ctx.moveTo(4,y);ctx.lineTo(w-4,y);} ctx.stroke();
  ctx.strokeStyle=ink;ctx.setLineDash([3,4]);ctx.beginPath();projected.forEach((p,i)=>{const [x,y]=coord(p);if(i) ctx.lineTo(x,y);else ctx.moveTo(x,y);});ctx.stroke();ctx.setLineDash([]);
  projected.forEach(p=>{const [x,y]=coord(p);ctx.fillStyle=accent;ctx.beginPath();ctx.arc(x,y,2.5,0,Math.PI*2);ctx.fill();
    if(e.det_id && p.id===e.det_id) {ctx.strokeStyle="#ff827c";ctx.beginPath();ctx.arc(x,y,5,0,Math.PI*2);ctx.stroke();}});
  ctx.font="10px monospace";ctx.fillStyle=ink;ctx.fillText("N ↑   E →",5,h-3);
}
function missingFrame(e,host) {
  const box=element("div"),canvas=element("canvas"),desc=element("div");
  box.className="missing-frame"; canvas.setAttribute("aria-label","候选轨链各历元的实测天球位置");
  const title=e.status==="unsupported_archive"?"档案未收录该次曝光":
    e.status==="fetch_error"?"该次曝光下载失败":!e.status || e.status==="not_queried"?"该次曝光尚未取图":"该历元无可用裁图";
  const coords="RA "+fmt(e.ra_deg,5)+"° · Dec "+fmt(e.dec_deg,5)+"°";
  desc.append(element("strong",title));
  const chart=e.reference_chart;
  if(chart?.status==="ready" && chart.image) {
    box.classList.add("with-reference");desc.className="reference-info";
    const fig=element("figure"),view=element("div"),zoom=$("zoom").value;
    fig.append(element("figcaption","PS1 DR2 静态参考星图 · "+chart.band+" 波段"),view);
    view.className="pixel-view"+(zoom==="fit"?" fit":"");
    const link=element("a","下载参考星图 PNG");link.className="button";
    link.href=imageUrl(chart.image);link.download=selected+"-"+e.det_id+"-reference-"+chart.band+".png";
    desc.append(element("p","多次曝光叠加，仅供核对天区。打开位置标记可查看该历元的天测坐标。"),element("p",coords),link);
    box.replaceChildren(fig,desc);host.replaceChildren(box);
    bitmap(chart.image).then(img=>{
      const sky=element("canvas");sky.width=img.width;sky.height=img.height;
      sky.setAttribute("aria-label","观测坐标处的静态叠加星图");
      const ctx=sky.getContext("2d");ctx.drawImage(img,0,0);
      if($("marks").checked) drawMarkers(ctx,{position_px:chart.position_px});
      if(zoom!=="fit") {sky.style.width=img.width*Number(zoom)+"px";sky.style.height=img.height*Number(zoom)+"px";}
      view.replaceChildren(sky);
      view.scrollLeft=(view.scrollWidth-view.clientWidth)/2;view.scrollTop=(view.scrollHeight-view.clientHeight)/2;
    }).catch(()=>view.replaceChildren(element("span","本地参考星图读取失败")));
    return;
  }
  desc.append(element("p","实测位置投影 · "+current.n_nights+" 夜"),element("p",coords));
  if(chart?.detail) desc.append(element("p",(chart.status==="fetch_error"?"参考星图下载失败":"参考星图")+" · "+chart.detail));
  box.append(canvas,desc);host.replaceChildren(box);drawSkyPath(canvas,e);
}
async function drawFrame() {
  const seq=++renderNumber, e=epochs[epochIndex],host=$("images"); if(!e || !current) return;
  diagnostics(e);
  if(!Object.keys(products).some(k=>e.images?.[k])) {missingFrame(e,host);return;}
  const d=e.diagnostics||{},zoom=$("zoom").value;
  const panes=await Promise.all(Object.entries(products).map(async ([product,title])=>{
    const key=product==="warp" && blinkStack?"stack":product;
    const fig=element("figure"),cap=element("figcaption"),view=element("div");
    cap.append(element("span",product==="warp" && blinkStack?"Stack 闪烁帧":title));
    const note=key==="diff" && d.diff_contrast!=null?"S/N≈"+fmt(d.diff_contrast,1):
      key==="stack" && d.stack_contrast!=null?"对比 "+fmt(d.stack_contrast,1):e.band||"";
    cap.append(element("small",note));view.className="pixel-view"+(zoom==="fit"?" fit":"");fig.append(cap,view);
    try {
      if(!e.images?.[key]) {const msg=element("span","该产品缺失");msg.className="missing-product";view.append(msg);return fig;}
      const img=await bitmap(e.images[key]),canvas=element("canvas");canvas.width=img.width;canvas.height=img.height;
      const ctx=canvas.getContext("2d");ctx.drawImage(img,0,0);
      if(key==="warp" && $("mask").checked && e.images.mask) ctx.drawImage(maskLayer(await bitmap(e.images.mask)),0,0);
      if($("marks").checked) drawMarkers(ctx,e);
      if(zoom!=="fit") {canvas.style.width=img.width*Number(zoom)+"px";canvas.style.height=img.height*Number(zoom)+"px";}
      view.append(canvas);
    } catch(err) {const fail=element("span","裁图读取失败");fail.title=err.message;fail.className="missing-product";view.append(fail);}
    return fig;
  }));
  if(seq===renderNumber) {
    host.replaceChildren(...panes);
    if(zoom!=="fit") for(const v of host.querySelectorAll(".pixel-view")) {v.scrollLeft=(v.scrollWidth-v.clientWidth)/2;v.scrollTop=(v.scrollHeight-v.clientHeight)/2;}
  }
}
function providerState(report,key) {
  const entry=report?.evidence||{}, summary=entry.sources_summary?.find(s=>s.id===key);
  if(key==="sb_ident" && entry.jpl_sb_ident?.partitioned && entry.jpl_sb_ident.remaining_partitions>0)
    return {status:"partial",detail:"已查 "+entry.jpl_sb_ident.completed_partitions+" 个分区，待查 "+entry.jpl_sb_ident.remaining_partitions};
  if(summary) return summary;
  const raw=entry[{skybot:"skybot",mpchecker:"mpc_mpchecker",sb_ident:"jpl_sb_ident",horizons:"jpl_horizons"}[key]];
  if(!raw) return {status:"pending"};
  if(Array.isArray(raw)) {
    if(!raw.length) return {status:"skipped"};
    const exact=raw.find(h=>h.all_within_tolerance||h.confirmed);
    return {status:exact?"match":raw.some(h=>h.status!=="ok")?"error":"clear", detail:exact?.designation};
  }
  if(key==="skybot" && report.status==="known_match" && raw.frames?.length && raw.frames.every(f=>f.status==="ok")) return {status:"match",detail:report.matched_object};
  return {status:raw.status==="query_error"?"error":raw.status||"pending",detail:raw.error||raw.matched_object};
}
function renderVerdicts() {
  const ev=current.evidence||{},sol=ev.sol,verify=ev.verification,top=$("sol-verdict");
  top.replaceChildren(element("strong",sol?"Sol · "+statusText(sol.linkage_verdict):current.status==="confirmed_itf_unmatched"?
    "纯 MPC ITF 天测链接 · 逐夜多源核查未匹配":ev.precheck_known?"已通过已知天体前置核查":"暂无 Sol 判读回执"));
  if(sol) top.append(element("p",[sol.model,sol.reasoning_effort,sol.reason].filter(Boolean).join(" · ")));
  if(verify?.matched_object) top.append(element("p","匹配天体 · "+verify.matched_object));
  if(verify?.deferred_sources?.length) top.append(element("p","SB-Ident 历史历元超时，待选补查 · "+
    verify.deferred_sources.map(r=>r.night+" "+r.obs_code).join("、")));
  if(sol?.batch_group && /^[a-f0-9]{32}$/.test(sol.call_id)){
    const a=element("a","查看原始共享矩阵 · 第 "+sol.batch_group+" 组");
    a.href="/linkage-matrix/"+sol.call_id+"/sheet-1.png";a.target="_blank";a.rel="noopener";top.append(a);
  }
  if(ev.image_summary) {
    const summary=ev.image_summary, uncovered=summary.unavailable.filter(e=>e.status==="unsupported_archive").length;
    const other=summary.unavailable.length-uncovered;
    top.append(element("p",["实测 "+summary.measured_nights.length+" 夜","可供视觉复核的原图 "+summary.ready_nights.length+" 夜",
      uncovered && "档案未收录 "+uncovered+" 个历元",other && "待取图或待补齐 "+other+" 个历元",
      summary.reference_charts && "静态参考星图 "+summary.reference_charts+" 张"].filter(Boolean).join(" · ")));
  }
  for(const row of verify?.nights||[]) {
    const sb=row.evidence?.jpl_sb_ident;
    if(sb?.partitioned) top.append(element("p",row.night+" "+row.obs_code+" · SB-Ident 分区已查 "+
      sb.completed_partitions+"，待补 "+sb.remaining_partitions));
  }
  if(ev.error) top.append(element("p",[ev.error_stage && statusText(ev.error_stage),ev.error].filter(Boolean).join(" · ")));
  const rows=new Map();
  for(const e of current.epochs) if(!e.is_missing_pred) rows.set(e.night+"/"+e.obs_code,{night:e.night,obs_code:e.obs_code});
  for(const rec of verify?.nights||[]) rows.set(rec.night+"/"+rec.obs_code,rec);
  $("matrix-body").replaceChildren(...[...rows.values()].sort((a,b)=>a.night.localeCompare(b.night)||a.obs_code.localeCompare(b.obs_code)).map(row=>{
    const tr=element("tr");tr.append(element("td",row.night),element("td",row.obs_code));
    for(const key of ["skybot","mpchecker","sb_ident","horizons"]) {
      const s=providerState(row,key),td=element("td",sourceStates[s.status]||statusText(s.status));
      td.title=s.detail||td.textContent;td.dataset.tone=s.status==="match"?"ok":s.status==="error"?"err":tone(s.status);tr.append(td);
    }
    const last=element("td",row.status?statusText(row.status):"待核查");last.dataset.tone=tone(row.status);tr.append(last);return tr;
  }));
  if($("receipts").parentElement.open) rawReceipts(); else $("receipts").textContent="";
}
function rawReceipts() {
  const ev=current?.evidence||{}; $("receipts").textContent=JSON.stringify({sol:ev.sol||null,verification:ev.verification||null,error:ev.error||null},null,2);
}
function astrometryTable() {
  $("epoch-table").replaceChildren(...current.epochs.map((e,i)=>{
    const tr=element("tr"), origin=measurementFor(e)?.measurement;tr.tabIndex=0;tr.dataset.id=e.det_id;
    for(const value of [utc(e),e.obs_code,[e.source,e.det_id].filter(Boolean).join(" / "),
      [roleState(origin),origin?.name,parties[origin?.attribution]].filter(Boolean).join(" · "),
      fmt(e.ra_deg,6),fmt(e.dec_deg,6),fmt(current.residuals?.[i],3)]) tr.append(element("td",value));
    tr.onclick=()=>jumpToPoint(e.det_id);
    tr.onkeydown=event=>{if(["Enter"," "].includes(event.key)){event.preventDefault();jumpToPoint(e.det_id);}};
    return tr;
  }));
}
function drawResiduals() {
  if(!current||$("pane-epochs").hidden) return;
  const c=$("residuals"),{ctx,w,h,ink,line,accent}=setupCanvas(c,145);
  const values=(current.residuals||[]).flatMap((res,i)=>Number.isFinite(res)&&current.epochs[i]?[{res,e:current.epochs[i]}]:[]);
  residualPoints=[];
  if(!values.length) return;
  const time=values.map(p=>p.e.jd_utc),t0=Math.min(...time),span=Math.max(...time)-t0||1;
  const ceil=Math.max(.1,...values.map(p=>p.res))*1.1, left=44,right=w-12,base=h-25,top=14;
  ctx.font="10px monospace";ctx.fillStyle=ink;ctx.strokeStyle=line;
  for(let i=0;i<=2;i++){const y=base-(base-top)*i/2;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();ctx.fillText(fmt(ceil*i/2,2)+"″",3,y+3);}
  ctx.fillText(utc(values[0].e).slice(0,10),left,h-6);ctx.textAlign="right";ctx.fillText(utc(values.at(-1).e).slice(0,10),right,h-6);ctx.textAlign="left";
  residualPoints=values.map(({res,e})=>{
    const x=left+(e.jd_utc-t0)*(right-left)/span,y=base-res*(base-top)/ceil;
    ctx.fillStyle=accent;ctx.beginPath();ctx.arc(x,y,3.5,0,Math.PI*2);ctx.fill();
    if(e.det_id===epochs[epochIndex]?.det_id) {ctx.strokeStyle=ink;ctx.beginPath();ctx.arc(x,y,6,0,Math.PI*2);ctx.stroke();}
    return {x,y,e,res};
  });
}
function nearestPoint(event) {
  const rect=$("residuals").getBoundingClientRect(),x=event.clientX-rect.left,y=event.clientY-rect.top;
  return residualPoints.map(p=>[Math.hypot(p.x-x,p.y-y),p]).sort((a,b)=>a[0]-b[0]).find(a=>a[0]<12)?.[1];
}
function tab(name) {
  chosenTab=name;
  for(const k of ["verdict","epochs","credit"]) {
    $("pane-"+k).hidden=k!==name;const t=$("tab-"+k);t.setAttribute("aria-selected",String(k===name));t.tabIndex=k===name?0:-1;
  }
  if(name==="epochs") drawResiduals();
}
for(const k of ["verdict","epochs","credit"]) $("tab-"+k).onclick=()=>tab(k);
document.querySelector(".evidence-tabs").onkeydown=e=>{
  if(e.key!=="ArrowLeft" && e.key!=="ArrowRight") return;
  e.preventDefault();e.stopPropagation();const keys=["verdict","epochs","credit"],i=keys.indexOf(chosenTab);
  const next=keys[(i+(e.key==="ArrowRight"?1:2))%3];tab(next);$("tab-"+next).focus();
};
$("residuals").onpointermove=e=>{const p=nearestPoint(e);$("residuals").title=p?utc(p.e)+" · "+fmt(p.res,3)+"″":"";};
$("residuals").onclick=e=>{const p=nearestPoint(e);if(p) jumpToPoint(p.e.det_id);};
new ResizeObserver(drawResiduals).observe($("detail"));
new ResizeObserver(()=>{
  const path=$("images").querySelector(".missing-frame > canvas");
  if(path && current) drawSkyPath(path,epochs[epochIndex]);
}).observe($("images"));
const imageDialog=$("inspection-dialog"), inspection=$("inspection"), expandInspection=$("expand-inspection");
expandInspection.onclick=()=>{
  if(imageDialog.open) {imageDialog.close();return;}
  imageDialog.append(inspection);
  imageDialog.showModal();
  expandInspection.textContent="关闭大图";
  expandInspection.setAttribute("aria-expanded","true");
  expandInspection.focus({preventScroll:true});
  drawFrame();
};
imageDialog.addEventListener("close",()=>{
  if(imageDialog.open) return;
  imageDialog.before(inspection);
  expandInspection.textContent="放大查看";
  expandInspection.setAttribute("aria-expanded","false");
  if(current) {expandInspection.focus({preventScroll:true});drawFrame();}
});
matchMedia("(prefers-color-scheme: light)").addEventListener("change",drawResiduals);
$("chart-theme").onchange=()=>{$("residuals").dataset.theme=$("chart-theme").value;drawResiduals();};
$("receipts").parentElement.ontoggle=()=>{if($("receipts").parentElement.open) rawReceipts();};
$("epoch").onchange=()=>{stopBlink();selectFrame(Number($("epoch").value));};
$("marks").onchange=$("mask").onchange=$("zoom").onchange=()=>drawFrame();
$("blink").onclick=toggleBlink;
document.addEventListener("keydown",e=>{
  if(e.defaultPrevented||e.ctrlKey||e.metaKey||e.altKey||e.target.closest("input,select,textarea,[contenteditable=true]")) return;
  const key=e.key.toLowerCase();
  if(key==="l") {e.preventDefault();toggleLog();return;}
  if(!current) return;
  if(key==="arrowleft"||key==="arrowright") {e.preventDefault();stepFrame(key==="arrowright"?1:-1,e.shiftKey);}
  else if(key===" " && !e.target.closest("button,a,summary,[role=tab]")) {e.preventDefault();toggleBlink();}
  else if(key==="m"||key==="k") {e.preventDefault();const el=$(key==="m"?"marks":"mask");el.checked=!el.checked;drawFrame();}
});
for(const [id,action] of [["review-one","review"],["verify-one","verify"],["verify-strict","verify-strict"]]) $(id).onclick=()=>{
  const name=current.runs.includes(run)?run:current.runs[0];
  post("review-one",{gid:selected,name,action},action==="review"?"已提交该轨链的取图与 Sol 复核。":"已提交该轨链的逐夜星历核查。");
};
$("export").onclick=async()=>{
  try {const {download}=await api("/api/linkages/export",{gid:selected});window.location.assign(download);}
  catch(e){msg(e.message,true);}
};
$("download-credit").onclick=()=>{
  if(!current?.credit) return;
  const data={linkage_id:selected,status:current.status,exported_at_utc:new Date().toISOString(),
    observation_epochs:current.epochs.filter(e=>e.det_id && !e.is_missing_pred)
      .map(e=>({id:e.det_id,source:e.source,obs_code:e.obs_code,exposure_midpoint_utc:utc(e)})),
    credit:current.credit};
  const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const a=document.createElement("a");a.href=url;a.download=selected+"-credit.json";a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
$("preliminary").onclick=()=>{
  if(!current)return;
  const data={type:"local_preliminary_review",exported_at_utc:new Date().toISOString(),
    status:current.status,linkage_id:selected,orbit:current.orbit,rms_arcsec:current.rms,
    measured_epochs:current.epochs.filter(e=>e.det_id&&!e.is_missing_pred),residuals_arcsec:current.residuals,
    evidence:current.evidence,credit:current.credit,recovery_warnings:current.recovery_warnings||[]};
  const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const a=document.createElement("a");a.href=url;a.download=selected+"-preliminary.json";a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
$("lookup-discovery").onclick=async()=>{
  const id=selected,button=$("lookup-discovery");
  button.disabled=true;
  try{
    await api("/api/credit/lookup",{gid:id,group:null,candidate:null});
    if(selected===id) await choose(id);
    await refresh();
  } catch(error) {msg(error.message,true);}
  finally {if(selected===id) button.disabled=false;}
};

tab("verdict");
