"use strict";
const el=id=>document.getElementById(id);
const params=new URLSearchParams(location.search);
const target={gid:params.get("id"),group:params.get("group"),candidate:params.get("candidate")};
const roles={discovery:"正式发现者",linkage:"轨道链接贡献",measurement:"天体测量者"};
const labels={confirmed:"官方已确认",supported:"有依据",pending:"证据待补",not_applicable:"本次不适用"};
const names={submitted:"实际提交",received:"收到材料",accepted:"处理接受",designation:"已有或一般编号",new_designation:"MPC 新分配编号",
  discovery_credit:"官方发现归属",linkage_credit:"官方链接归属",measurement_credit:"官方测量归属",
  correction_credit:"官方更正测量归属",published:"观测发表",archived:"观测归档"};
let model=null, saving=false;
function create(tag,text){const n=document.createElement(tag);n.textContent=text;return n;}
function stringify(v){return v==null || v==="" ? "—":typeof v==="string"?v:JSON.stringify(v);}
async function request(path,opts){
  const r=await fetch(path,opts),d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||("请求失败 "+r.status));return d;
}
function notify(s){el("feedback").textContent=s;}
function part(parent,title,r){
  const block=create("article","");block.append(create("h3",title),create("strong",labels[r.status]||r.status));
  if(r.name)block.append(create("p",(r.attribution==="external"?"第三方署名 · ":"")+r.name));
  block.append(create("p",r.reason));
  if(r.evidence?.length)block.append(create("small",r.evidence.join(" · ")));parent.append(block);
}
function checks(form,key,rec){
  form.elements[key].value=rec?.status||"unknown";
  form.elements[key+"_evidence"].value=rec?.evidence||"";
}
function readCheck(form,key){
  const evidence=form.elements[key+"_evidence"].value.trim();
  return Object.assign({status:form.elements[key].value},evidence?{evidence}:{});
}
function measurement(){
  const f=el("measure-form"),id=f.elements.epoch.value;
  const m=model.records.measurements?.[id]||{};
  for(const k of ["name","ra","dec","image","method","astCat","jd_utc"]) f.elements[k].value=m[k]??"";
  if(!m.jd_utc)f.elements.jd_utc.value=model.assessment.epochs.find(e=>e.id===id)?.jd_utc??"";
  for(const k of ["itf","published"])checks(f,k,m[k]);
}
function contribution(){
  const form=el("link-form"),rec=model.records[form.elements.role.value];
  form.elements.name.value=rec?.name||"";form.elements.evidence.value=rec?.evidence||"";
  checks(form,"prior",rec?.prior);
}
function render(){
  const a=model.assessment, rec=model.records, fullId=target.gid||[target.group,target.candidate].join(" / ");
  el("heading").textContent=fullId+" · 署名记录";
  if(target.group)el("back").href="/?group="+encodeURIComponent(target.group);
  else if(model.readonly)el("back").href="/linkages?control=shindo";
  el("roles").replaceChildren();for(const [key,title] of Object.entries(roles))part(el("roles"),title,a.roles[key]);
  el("submitter").textContent="实际提交者 · "+(a.submitter?.name||"待核实")+" · "+(a.submitter?.reason||"");
  el("mpc-lookup").hidden=!a.mpc_number || model.readonly;
  const official=a.discovery_source;
  el("mpc-source").textContent=official?.name?"MPC 原发现者 · "+official.name+" · 发现观测日 "+(official.discovery_date||"未知"):"";
  if(official?.source_url && /^https:\/\/(?:[^/]+\.)?minorplanetcenter\.net\//.test(official.source_url)){
    const link=create("a"," 查看 MPC 原始记录");link.href=official.source_url;el("mpc-source").append(link);
  }
  el("epochs").replaceChildren(...a.epochs.map(e=>{
    const tr=document.createElement("tr");
    const duplicate={yes:"已有该观测",unknown:"待核对",no_match:"已查无重复"}[e.already_reported]||"待核对";
    const exposure=e.exposure||e.exposure_id||e.tracklet_id||e.id;
    for(const v of [e.id,e.source+" · "+stringify(exposure),e.obs_code,duplicate,
      e.facts?.name||e.measurement?.name||e.original_measurer||"未登记",[e.submitter,e.submitted_at,e.receipt].filter(Boolean).join(" · ")])
      tr.append(create("td",stringify(v)));return tr;
  }));
  el("audit").textContent=JSON.stringify(a,null,2);
  el("editor").hidden=model.readonly;
  if(model.readonly)return;
  const lf=el("link-form"),m=el("measure-form"),event=el("event-form");
  contribution();
  const selected=m.elements.epoch.value;
  m.elements.epoch.replaceChildren(...a.epochs.map(e=>new Option(e.id+" · "+e.night,e.id)));
  if(a.epochs.some(e=>e.id===selected))m.elements.epoch.value=selected;
  measurement();
  event.elements.epochs.replaceChildren(...a.epochs.map(e=>new Option(e.id+" · "+e.night,e.id)));
  el("events").replaceChildren(...(a.events||[]).map(e=>create("li",[names[e.kind]||e.kind,
    ({discovery_observation:"发现观测日",reference_checked:"查询日"}[e.date_basis]||"事件日")+" "+e.date,
    e.name,e.designation,e.reference].filter(Boolean).join(" · "))));
}
async function save(edit){
  if(saving||model.readonly)return;
  saving=true;const buttons=el("editor").querySelectorAll("button");buttons.forEach(b=>b.disabled=true);
  try{
    const records=structuredClone(model.records);
    edit(records);
    model=await request("/api/credit/save",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...target,revision:model.revision,records})});
    render();notify("署名证据已保存。");
  }catch(e){notify(e.message);}
  finally{buttons.forEach(b=>b.disabled=false);saving=false;}
}
const lf=el("link-form"),mf=el("measure-form"),ef=el("event-form");
ef.elements.kind.add(new Option("官方具名接受更正测量","correction_credit"));
for(const k of ["itf","published"])mf.elements[k].replaceChildren(new Option("待查","unknown"),new Option("已查无同一测量","clear"),new Option("同一观测已有记录","match"));
mf.elements.epoch.onchange=measurement;lf.elements.role.onchange=contribution;
lf.onsubmit=e=>{e.preventDefault();save(r=>{const role=lf.elements.role.value;
  r[role]={...r[role],name:lf.elements.name.value,evidence:lf.elements.evidence.value,prior:{...r[role]?.prior,...readCheck(lf,"prior")}};});};
mf.onsubmit=e=>{e.preventDefault();save(r=>{
  const f=new FormData(mf),id=f.get("epoch");r.measurements||={};
  const m={...r.measurements[id]};
  for(const k of ["name","image","method","astCat"])m[k]=f.get(k);
  for(const k of ["ra","dec","jd_utc"])m[k]=Number(f.get(k));
  for(const k of ["itf","published"])m[k]={...m[k],...readCheck(mf,k)};
  r.measurements[id]=m;
});};
ef.onsubmit=e=>{e.preventDefault();save(r=>{
  const f=new FormData(ef),ev={kind:f.get("kind"),date:f.get("date").trim(),date_basis:f.get("date_basis"),reference:f.get("reference").trim()};
  if(f.get("name").trim()){ev.name=f.get("name").trim();ev.party=f.get("party");}
  if(f.get("designation").trim())ev.designation=f.get("designation").trim();
  const ids=f.getAll("epochs");if(ids.length)ev.epochs=ids;
  r.events||=[];r.events.push(ev);
});};
ef.elements.kind.onchange=()=>{el("actor-label").textContent=
  ["submitted","received"].includes(ef.elements.kind.value)?"回执中明确列名的实际提交者":"记录中列名的人员或团队";};
el("mpc-lookup").onclick=async()=>{
  if(saving)return;
  saving=true;el("mpc-lookup").disabled=true;
  try{model=await request("/api/credit/lookup",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(target)});
    render();notify(model.lookup.status==="found"?"已核对 MPC 编号名录。":(model.lookup.error||"本次查询未取得官方归属记录。"));
  }catch(e){notify(e.message);}finally{saving=false;el("mpc-lookup").disabled=false;}
};
if(target.gid || target.group) {
  request("/api/credit?"+params.toString()).then(data=>{model=data;render();}).catch(e=>notify(e.message));
} else {
  el("heading").textContent="署名证据";
  document.querySelectorAll(".credit-space > section").forEach(section=>section.hidden=true);
  notify("请从跨夜轨链或单夜候选进入，查看及登记对应的署名证据。");
}
