"use strict";

const el = id => document.getElementById(id);
const canvas = el("canvas");
const ctx = canvas.getContext("2d");
const labels = {
  awaiting_sol: "FITS 轨迹 · 待 Sol 复核",
  pending: "待查重", known_match: "已知天体匹配", ambiguous: "多个可能匹配",
  unmatched: "未匹配已知天体", inconclusive: "证据不足", query_error: "查询失败"
};
let groups = [], group = null, frameIndex = 0, candidateId = null, totalGroups = 0;
let timer = null, stateRequest = null, groupSignature = null, navSignature = null, images = new Map();
let usageLoading = false, usageNextRead = 0;
const pageSize = 50;
let historyRequest = null, historyTotal = 0, historySignature = null, historyLastRead = 0;
let showMarks = true, fit = true, scale = 1, panX = 0, panY = 0, drag = null;
let geometry = null, imageGeneration = 0;
let navOffset = 0, navLimit = 16, overallGroups = 0, focusRoute = true;
const candidateChecks = new Map();
const kindChoices = {all:"全部类型",proposed:"FITS 轨迹待复核",active:"候选及已知天体",candidate:"待确认候选",known:"已知小行星",empty:"无候选记录",rejected:"复核已排除"};
const imageChoices = {all:"全部影像状态",retained:"仅有影像",released:"已释放或仅有记录"};
let collectionNames = {unfiled:"未分组", focus:"重点关注", none:"无候选"};
const creditRoles = {discovery:"发现署名",linkage:"轨道链接",measurement:"独立测量"};
const creditStates = {supported:"有依据",pending:"待补证",not_applicable:"不适用",confirmed:"已有确认"};
const roleChoices = {all:"全部角色",...creditRoles};
const creditChoices = {all:"全部状态",...creditStates};
const creditSummary = assessment => Object.entries(creditRoles)
  .filter(([key])=>assessment?.roles?.[key])
  .map(([key,label])=>label+" · "+creditStates[assessment.roles[key].status]).join("　");
let moveTarget = null;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}

function validNumber(value) {
  return value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
}

function decimal(value, digits) {
  return validNumber(value) ? Number(value).toFixed(digits) : "—";
}

function safeUrl(value, localOnly = false) {
  if (!value) return null;
  try {
    const url = new URL(value, location.href);
    if (!["https:", "http:"].includes(url.protocol) || (localOnly && url.origin !== location.origin)) return null;
    return url.href;
  } catch { return null; }
}

function addLink(container, address, label) {
  const href = safeUrl(address);
  if (!href) return;
  const link = node("a", label + " ↗", "source-link");
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  container.append(link);
}

function addFacts(container, fields) {
  const list = node("dl", null, "facts");
  for (const [key, value] of fields) {
    if (value !== null && value !== undefined && value !== "") list.append(node("dt", key), node("dd", value));
  }
  if (list.childElementCount) container.append(list);
}

function statusTag(code, override) {
  const type = code === "known_match" || code === "done" ? " known" :
    ["ambiguous", "query_error", "unmatched", "inconclusive"].includes(code) ? " attention" : "";
  return node("span", override || labels[code] || "待查重", "status" + type);
}

const frames = () => group?.frames || [];
const currentFrame = () => frames()[frameIndex];
const candidates = () => {
  const collection = filters().collection;
  if (group?.proposals?.length) return collection === "all" ? group.proposals : [];
  return (group?.candidates || []).filter(c => inCollection(c, collection));
};

function inCollection(candidate, collection) {
  const id = candidate.collection || "unfiled";
  return collection === "all" ? id !== "none" : id === collection;
}
const chosenCandidate = () => candidates().find(c => c.id === candidateId);
const measurement = (candidate, frame) => (candidate?.observations || []).find(o => o.frame_id === frame?.id);
function firstMeasuredFrame(c) {
  const eligible = f => f.image_retained !== false && measurement(c,f);
  const supported = frames().findIndex(f => eligible(f) && c?.supported_frames?.includes(f.id));
  return supported >= 0 ? supported : frames().findIndex(eligible);
}
const datePart = utc => String(utc || "").slice(0, 10);
const timePart = utc => String(utc || "").match(/[T ](\d\d:\d\d:\d\d)/)?.[1] || "—";
const roleLabel = role => ({control: "已知天体对照视场", search: "搜索视场"}[role] || "观测视场");
const lacksImages = g => Boolean(g?.released || g?.metadata_only || g?.has_images === false);
const storageLabel = g => g?.released ? "已释放" : lacksImages(g) ? "仅有记录" : "已保留";

const locationParams = () => new URL(location.href).searchParams;
const onLedger = () => locationParams().get("view") === "history";
function pageOffset() {
  const offset = Number(locationParams().get("offset"));
  return Number.isSafeInteger(offset) && offset > 0 ? Math.floor(offset / pageSize) * pageSize : 0;
}

function filters() {
  const p = locationParams();
  const kind = p.get("kind");
  return {kind:Object.hasOwn(kindChoices,kind) && (kind !== "empty" || onLedger()) ? kind : "all",
          images:Object.hasOwn(imageChoices,p.get("images")) ? p.get("images") : "all",
          role:Object.hasOwn(roleChoices,p.get("role")) ? p.get("role") : "all",
          credit_status:Object.hasOwn(creditChoices,p.get("credit_status")) ? p.get("credit_status") : "all",
          collection:p.get("collection") || "all"};
}

function setFilters(url, selection) {
  for (const [key,value] of Object.entries(selection)) {
    if (value === "all") url.searchParams.delete(key);
    else url.searchParams.set(key,value);
  }
  return url;
}

function changeFilters(selection) {
  const url = setFilters(new URL(location.href),selection);
  for (const key of ["offset","seq","group","candidate","frame"]) url.searchParams.delete(key);
  try { localStorage.setItem("ps1-observation-filters",JSON.stringify(selection)); } catch {}
  navigate(url);
}

function initFilters() {
  for (const prefix of ["seq","ledger"]) {
    for (const [name,choices] of [["kind",kindChoices],["images",imageChoices],["role",roleChoices],["credit_status",creditChoices]]) {
      const select = el(prefix+"-"+name);
      for (const [value,label] of Object.entries(choices)) {
        if (prefix !== "seq" || value !== "empty") select.add(new Option(label,value));
      }
      select.addEventListener("change",()=>changeFilters({...filters(),[name]:select.value}));
    }
  }
  const url = new URL(location.href);
  if (!["group","kind","images","collection","role","credit_status"].some(k=>url.searchParams.has(k))) {
    try {
      const saved = JSON.parse(localStorage.getItem("ps1-observation-filters") || "null");
      if (saved && Object.hasOwn(kindChoices,saved.kind) && Object.hasOwn(imageChoices,saved.images))
        history.replaceState(null,"",setFilters(url,{kind:saved.kind,images:saved.images,collection:saved.collection || "all",
          role:Object.hasOwn(roleChoices,saved.role)?saved.role:"all",
          credit_status:Object.hasOwn(creditChoices,saved.credit_status)?saved.credit_status:"all"}));
    } catch {}
  }
  for (const prefix of ["seq","ledger"]) {
    const select = el(prefix+"-collection");
    select.onchange = () => changeFilters({...filters(), collection:select.value});
  }
  showCollections(collectionNames);
  el("ledger-reset").onclick=()=>changeFilters({kind:"all",images:"all",collection:"all",role:"all",credit_status:"all"});
}

function showCollections(names) {
  if (!names) return;
  const changed = JSON.stringify(names) !== JSON.stringify(collectionNames);
  collectionNames = names;
  for (const prefix of ["seq","ledger"]) {
    const select = el(prefix+"-collection");
    if (!select.options.length || changed) {
      select.replaceChildren(new Option("全部分组","all"));
      for (const [id,name] of Object.entries(names)) select.add(new Option(name,id));
    }
    select.value = filters().collection;
  }
}

function matchingTargets(item) {
  const {kind, collection}=filters();
  return (item.targets || []).filter(t => {
    if (!inCollection(t, collection)) return false;
    if (["known","candidate","rejected"].includes(kind)) return t.kind === kind;
    return kind === "all" || (kind === "active" && t.kind !== "rejected");
  });
}

function groupLink(id, target=null) {
  const url = new URL("/", location.href);
  setFilters(url,filters());
  if (url.searchParams.get("kind") === "empty") url.searchParams.delete("kind");
  if (id) url.searchParams.set("group", id);
  if (target?.id) url.searchParams.set("candidate",target.id);
  if (target?.frame) url.searchParams.set("frame",target.frame);
  return url;
}

function ledgerLink(offset) {
  const url = groupLink(group?.id || locationParams().get("group"),{id:candidateId,frame:currentFrame()?.id});
  setFilters(url,filters());
  url.searchParams.set("view", "history");
  if (offset > 0) url.searchParams.set("offset", String(offset));
  return url;
}

function navigate(url) {
  if (url.href !== location.href) history.pushState(null, "", url);
  updateRoute();
}

function useLocalLink(anchor) {
  anchor.addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(new URL(anchor.href));
  });
}

function storageText(bytes) {
  const gb = bytes / 1e9;
  if (gb === 0) return "0";
  if (gb < 0.0001) return "<0.0001";
  return Number(gb.toFixed(gb < 1 ? 4 : 2)).toString();
}

const resumableStatuses = new Set(["paused", "interrupted"]);
const pausableStatuses = new Set(["running", "waiting", "draining", "verifying"]);
const taskStatus = {idle:"待启动", starting:"正在启动", running:"运行中", waiting:"等待中", verifying:"星历查证中",
  draining:"正在收尾", complete:"已完成", paused:"已暂停", pausing:"正在暂停", stopping:"正在终止",
  stopped:"已终止", interrupted:"运行中断"};
const runGeneration = batch => batch?.generation ?? batch?.download_generation ?? null;

function throughput(panel, batch) {
  let rate = batch?.groups_per_second, seconds = batch?.seconds_per_group;
  if (!validNumber(rate) && batch?.last_run_started && batch?.updated && validNumber(batch.run_start_completed)) {
    const elapsed = (Date.parse(batch.updated) - Date.parse(batch.last_run_started)) / 1000;
    const count = batch.completed - batch.run_start_completed;
    if (elapsed > 0 && count >= 0) {
      rate = count / elapsed;
      seconds = count ? elapsed / count : null;
    }
  }
  const format = value => validNumber(value) ? Number(value).toLocaleString("zh-CN", {
    maximumSignificantDigits: 3, useGrouping: false
  }) : "—";
  panel("speed").textContent = format(rate) + " 组/s";
  panel("duration").textContent = format(seconds) + " s/组";
}

async function postTask(route, operation, data) {
  const response = await fetch("/api/" + route + "/" + operation, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
  });
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("工作台未能接受操作，请刷新页面。");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "操作失败，请重试。");
  return result;
}

function taskPanel(id, route, defaults) {
  const field = name => el(id + "-" + name);
  const reviewTask = route === "review";
  const form = field("settings-form"), inputs = [...form.querySelectorAll("input")];
  const target = field("target"), edits = new Set();
  let batch = null, available = 0, targetEdited = false, request = null, action = null;
  let taskError = "", settingsError = "", saved = false;
  const values = fields => Object.fromEntries(fields.map(input => [input.name, input.valueAsNumber]));

  function controls() {
    const status = batch?.status || "idle", resumable = resumableStatuses.has(status);
    const idle = ["idle", "complete", "stopped"].includes(status);
    const canStart = resumable || (idle && (!reviewTask || available > 0));
    const requested = batch?.concurrency_requested;
    const canTune = Boolean(requested && !action);
    if (!targetEdited || !idle) target.value = idle && reviewTask ? "" : batch?.target ?? 1000;
    target.disabled = !idle || Boolean(request);
    field("start").textContent = resumable ? "继续" : "启动";
    field("start").disabled = !canStart || Boolean(request || action);
    field("pause").disabled = !pausableStatuses.has(status) || Boolean(request || action);
    field("stop").disabled = !(pausableStatuses.has(status) || resumable || status === "pausing") ||
      Boolean(request) || action === "stop";
    for (const input of inputs) {
      if (!edits.has(input.name)) input.value = requested?.[input.name] ?? batch?.[input.name] ?? defaults[input.name];
    }
    field("settings-fields").disabled = !(idle || resumable || canTune) || Boolean(request);
    field("settings-apply").disabled = !canTune || !edits.size || Boolean(request);
    const applying = requested && inputs.some(input => requested[input.name] !== batch[input.name]);
    let message = settingsError;
    if (!message) {
      if (request === "concurrency") message = "正在提交并发设置。";
      else if (applying) message = "已提交，等待任务应用。";
      else if (saved) message = "并发设置已应用。";
      else if (idle || resumable) message = "启动或继续时应用这些设置。";
    }
    field("settings-status").textContent = message;
    const feedback = taskError || (action === "stop" ? "正在终止，等待在途任务结束。"
      : action === "pause" ? "正在暂停，等待在途任务结束。" : "");
    field("run-status").hidden = !feedback;
    field("run-status").textContent = feedback;
  }

  function show(next, queue, preferredSol) {
    if (queue) {
      available = queue.groups;
      el("sol-backlog").textContent = "待复核 " + queue.awaiting_sol + " 组 · 待判轨迹 " + queue.tracks +
        " 条 · 待查证或收尾 " + queue.awaiting_check + " 组";
    }
    if (reviewTask && validNumber(preferredSol)) defaults.sol_slots = preferredSol;
    if (next?.name !== batch?.name || runGeneration(next) !== runGeneration(batch)) {
      edits.clear();
      targetEdited = saved = false;
      settingsError = taskError = "";
      action = null;
    }
    batch = next;
    const b = next || {}, status = b.status || "idle";
    if (["complete", "stopped", "paused", "interrupted"].includes(status)) action = null;
    if (status === "stopping") action = "stop";
    if (status === "pausing" && action !== "stop") action = "pause";
    controls();
    field("status").textContent = taskStatus[status] || status;
    field("name").textContent = b.name || "";
    field("progress").max = Math.max(1, b.target || 0);
    field("progress").value = b.completed || 0;
    field("count").textContent = (b.completed || 0) + " / " + (b.target ?? "—") + " 组";
    throughput(field, next);
    const stats = [];
    if (!reviewTask) {
      if (validNumber(b.tile_slots)) stats.push("取图天区 " + (b.tile_active || 0) + "/" + b.tile_slots);
      if (validNumber(b.download_slots)) stats.push("共享下载 " + (b.download_active || 0) + "/" + b.download_slots);
      if (b.archive_window_seconds >= 10) stats.push((b.archive_cutouts_received / b.archive_window_seconds).toFixed(1) + " 张裁图/s");
      if (b.archive_errors) stats.push("档案请求失败 " + b.archive_errors);
      if (b.archive_429) stats.push("档案限流 " + b.archive_429);
      if (validNumber(b.screen_slots)) stats.push("FITS " + (b.screen_active || 0) + "/" + b.screen_slots +
        " · 待筛 " + (b.screen_waiting || 0) + " · 峰值 " + (b.screen_peak || 0));
      if (validNumber(b.program_only)) stats.push("零轨迹 " + b.program_only + " 组");
      if (validNumber(b.awaiting_sol)) stats.push("本批待复核 " + b.awaiting_sol + " 组");
    } else if (next) {
      stats.push("Sol " + (b.sol_active || 0) + "/" + b.sol_slots);
      stats.push("Sol 已判 " + (b.reviewed || 0) + " 组");
      stats.push("星历查证中 " + (b.verifying || 0) + " 组");
      for (const [key,label] of [["candidates","候选"], ["known","已知"], ["unmatched","未匹配"], ["verification_pending","待查证"]]) {
        if (validNumber(b[key])) stats.push(label + " " + b[key]);
      }
      if (b.query_errors) stats.push("查询失败 " + b.query_errors);
      if (b.sol_retries) stats.push("Sol 重试 " + b.sol_retries);
    }
    field("results").textContent = stats.join(" · ");
    field("detail").hidden = !b.detail;
    field("detail").textContent = b.detail || "";
  }

  target.addEventListener("input", () => { targetEdited = true; });
  form.addEventListener("input", event => {
    if (!event.target.name) return;
    edits.add(event.target.name);
    settingsError = "";
    saved = false;
    controls();
  });
  async function submit(operation, payload) {
    const gen = runGeneration(batch);
    request = operation;
    if (operation === "concurrency") settingsError = "";
    else taskError = "";
    controls();
    try {
      const result = await postTask(route, operation, payload);
      if (operation === "start") show(result.batch);
      else if (runGeneration(batch) === gen) {
        if (operation === "action") action = payload.action;
        else {
          batch.concurrency_requested = result.settings;
          edits.clear();
          saved = true;
        }
      }
    } catch (error) {
      if (operation === "concurrency") settingsError = error.message;
      else taskError = error.message;
    } finally {
      request = null;
      controls();
      loadState(true);
    }
  }
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!field("settings-apply").disabled) {
      submit("concurrency", {name: batch.name, generation: runGeneration(batch), changes: values(inputs.filter(i => edits.has(i.name)))});
    }
  });
  field("run-form").addEventListener("submit", event => {
    event.preventDefault();
    if (field("start").disabled) return;
    if (inputs.some(input => !input.validity.valid)) {
      form.closest("details").open = true;
      form.reportValidity();
      return;
    }
    const resume = resumableStatuses.has(batch?.status);
    submit("start", {target: target.value === "" ? null : target.valueAsNumber, name: resume ? batch.name : null,
      generation: resume ? runGeneration(batch) : null, changes: values(inputs)});
  });
  for (const value of ["pause", "stop"]) {
    field(value).addEventListener("click", () => {
      if (!field(value).disabled) submit("action", {name: batch.name, generation: runGeneration(batch), action: value});
    });
  }
  return show;
}

const showScreen = taskPanel("batch", "campaign", {tile_slots:6, download_slots:6, screen_slots:4});
const showReview = taskPanel("sol", "review", {sol_slots:2});

function renderUsage(state) {
  const bytes = Number(state.bytes) || 0, limit = Number(state.limit_bytes) || 50e9;
  const used = Math.max(0, Number(state.used) || 0);
  el("usage").textContent = storageText(bytes) + " / " + storageText(limit) + " GB";
  el("usage").parentElement.title = "FITS 与 PNG 共 " + used + " 个文件，" + bytes.toLocaleString() + " 字节。1 GB = 1,000,000,000 字节。";
  el("usage-bar").style.width = Math.max(0, Math.min(100, 100 * bytes / limit)) + "%";
}

async function loadUsage() {
  if (usageLoading || Date.now() < usageNextRead) return;
  usageLoading = true;
  try {
    const response = await fetch("/api/usage", {cache:"no-store"});
    if (!response.ok) throw new Error("HTTP " + response.status);
    renderUsage(await response.json());
    usageNextRead = Date.now() + 60000;
  } catch {
    el("usage").parentElement.title = "暂时无法更新影像存储用量。";
    usageNextRead = Date.now() + 5000;
  } finally {
    usageLoading = false;
  }
}

function renderOverview(state) {
  el("task-grid").hidden = false;
  showScreen(state.batch);
  showReview(state.review_task, state.review_queue || {groups:0, awaiting_sol:0, tracks:0, awaiting_check:0}, state.batch?.sol_slots);
}

async function loadState(force = false) {
  if (stateRequest && !force) return;
  stateRequest?.abort();
  const request = new AbortController();
  stateRequest = request;
  try {
    const url = new URL("/api/state", location.href);
    url.searchParams.set("usage","0");
    setFilters(url,filters());
    const id = locationParams().get("group");
    if (id) url.searchParams.set("group", id);
    else if (!focusRoute && group?.id) url.searchParams.set("prefer", group.id);
    if (locationParams().has("seq")) url.searchParams.set("offset",locationParams().get("seq"));
    const response = await fetch(url, {cache: "no-store", signal: request.signal});
    if (!response.ok) throw new Error("HTTP " + response.status);
    const state = await response.json();
    if (stateRequest !== request) return;
    if (!Array.isArray(state.groups)) throw new Error("数据格式异常");
    showCollections(state.collections);
    el("network-alert").hidden = true;
    renderOverview(state);
    loadUsage();
    const previousGroup = group, previousFrame = currentFrame()?.id;
    const detail = state.groups.find(g => g.id === id) || state.groups[0] || null;
    const newSignature = JSON.stringify(detail);
    if (newSignature !== groupSignature || focusRoute) {
      group = detail;
      if (previousGroup?.id !== group?.id || lacksImages(previousGroup) !== lacksImages(group)) resetView();
      const oldIndex = frames().findIndex(f => f.id === previousFrame);
      frameIndex = oldIndex >= 0 ? oldIndex : Math.max(0, frames().findIndex(f => f.image_retained !== false));
      if (focusRoute || !chosenCandidate()) {
        const requested = locationParams().get("candidate"), kind=filters().kind;
        const type = c => c.follow_up?.status==="rejected_artifact" ? "rejected" :
          (c.verification?.status || c.status)==="known_match" ? "known" : "candidate";
        const c = candidates().find(c=>c.id===requested) || candidates().find(c=>type(c)===kind)
          || candidates().find(c=>type(c)!=="rejected") || candidates()[0];
        candidateId = c?.id ?? null;
        if (focusRoute) {
          const requestedFrame=locationParams().get("frame");
          const preferred=frames().findIndex(f=>f.id===requestedFrame && f.image_retained!==false && (!c || measurement(c,f)));
          const measured=firstMeasuredFrame(c);
          if (preferred>=0 || measured>=0) frameIndex=preferred>=0 ? preferred : measured;
        }
      }
      if (frames().length < 2 || lacksImages(group)) stopPlayback();
      groupSignature = newSignature;
      if (!onLedger()) renderAll();
    }
    focusRoute = false;
    groups = state.recent || state.groups.slice(0,16);
    totalGroups = Number(state.total_groups ?? groups.length);
    overallGroups = Number(state.overall_groups ?? totalGroups);
    navOffset = Number(state.nav_offset || 0); navLimit=Number(state.nav_limit || 16);
    const nextNav = JSON.stringify([groups,totalGroups,overallGroups,navOffset,filters(),group?.id]);
    if (nextNav !== navSignature) { renderNavigation(); navSignature = nextNav; }
    el("ledger-link").href = ledgerLink(0);
    el("return-viewer").href = groupLink(group?.id,{id:candidateId,frame:currentFrame()?.id});
  } catch (error) {
    if (request.signal.aborted) return;
    el("network-alert").textContent = "无法更新本地数据（" + error.message + "）。可点击右上角刷新重试。";
    el("network-alert").hidden = false;
    if (!group) setStageMessage("未连接本地观测数据");
  } finally { if (stateRequest === request) stateRequest = null; }
}

function resetView() {
  stopPlayback();
  fit = true;
  panX = panY = 0;
  drag = null;
  el("pixel-readout").hidden = true;
  imageGeneration++;
  images.clear();
}

function selectFrame(index) {
  if (!frames().length) return;
  frameIndex = (index + frames().length) % frames().length;
  for (const [i, thumb] of Array.from(el("frame-strip").children).entries()) {
    thumb.setAttribute("aria-current", String(i === frameIndex));
  }
  const strip = el("frame-strip"), thumb = strip.children[frameIndex];
  if (thumb) {
    const rect = thumb.getBoundingClientRect(), boundary = strip.getBoundingClientRect();
    if (rect.right > boundary.right) strip.scrollLeft += rect.right - boundary.right + 2;
    else if (rect.left < boundary.left) strip.scrollLeft -= boundary.left - rect.left + 2;
  }
  renderFrameInfo();
  renderCandidateDetail();
  draw();
}

function renderNavigation() {
  el("group-count").textContent = totalGroups===overallGroups ? totalGroups : totalGroups+" / "+overallGroups;
  el("seq-page").textContent = Math.floor(navOffset/navLimit)+1+" / "+Math.max(1,Math.ceil(totalGroups/navLimit));
  el("seq-prev").disabled = navOffset===0;
  el("seq-next").disabled = navOffset+navLimit>=totalGroups;
  const list = el("group-list");
  list.replaceChildren();
  for (const g of groups) {
    const button = node("a", null, "group-item");
    button.setAttribute("aria-current", String(g.id === group?.id));
    button.append(node("strong", g.label || g.id));
    if (validNumber(g.ra) && validNumber(g.dec)) {
      const coordinates = "RA " + decimal(g.ra, 4) + "°  Dec " + decimal(g.dec, 4) + "°";
      button.append(node("small", coordinates, "group-location"));
      button.title = (g.label || g.id) + "\n" + coordinates;
    }
    const firstTime = g.frames?.[0]?.utc;
    button.append(node("small", [(g.exposures ?? g.frames?.length ?? 0) + " 帧", lacksImages(g) ? storageLabel(g) : firstTime && timePart(firstTime) + " UTC"].filter(Boolean).join(" · ")));
    const targets=matchingTargets(g), target=targets.find(t=>t.frame) || targets[0];
    if (g.stage === "awaiting_sol") button.append(node("small", g.proposals + " 条 FITS 轨迹待复核", "nav-target"));
    if (target) button.append(node("small", (target.collection==="none" ? "无候选 · "+target.name : target.kind==="known" ? "已知 · "+target.name :
      target.kind==="rejected" ? "复核已排除" : "待确认 · "+target.name) + (targets.length>1 ? " 等 "+targets.length+" 个" : ""), "nav-target"));
    if (targets.length===1 && target.credit) button.append(node("small",creditSummary(target.credit),"credit-brief"));
    button.href=groupLink(g.id,target);
    useLocalLink(button);
    list.append(button);
  }
  if (!groups.length) list.append(node("p", "没有符合筛选条件的序列。", "empty"));
}

function renderAll() {
  el("group-title").textContent = group?.label || group?.id || "等待观测序列";
  el("field-role").textContent = roleLabel(group?.field_role) + (lacksImages(group) ? " · " + storageLabel(group) : "");
  el("group-coords").textContent = group && validNumber(group.ra) && validNumber(group.dec) ?
    "RA " + decimal(group.ra, 5) + "°\nDec " + decimal(group.dec, 5) + "°" : "";
  renderStrip();
  renderCandidates();
  const review = el("review");
  const stage = group?.review?.stage;
  review.replaceChildren(statusTag(group?.reviewed ? "done" : "pending", stage==="program_only" ? "程序筛完 · 无轨迹" :
    stage==="matrix" ? "Sol 已完成 4×4 复核" : group?.reviewed ? "已判读" :
    group?.proposals?.length ? group.proposals.length + " 条 FITS 轨迹待复核" : "待判读"));
  if (validNumber(group?.screening_summary?.elapsed_seconds)) {
    addFacts(review, [["本组 FITS 筛选耗时", decimal(group.screening_summary.elapsed_seconds, 3) + " s"]]);
  }
  if (group?.review?.model) addFacts(review, [["本组判读模型", group.review.model]]);
  for (const call of group?.review?.matrix_calls || []) {
    const seconds = group.matrix_seconds?.[call];
    const label = validNumber(seconds) ? "打开 4×4 复核矩阵 · " + decimal(seconds, 1) + " s" : "打开 4×4 复核矩阵";
    addLink(review, "/matrix?call=" + encodeURIComponent(call), label);
  }
  for (const [run, calls] of Object.entries(group?.matrix_replays || {}))
    for (const call of calls) addLink(review, "/matrix?" + new URLSearchParams({call, validation:run}), "打开回放验证矩阵");
  if (group?.note) review.append(node("p", group.note));
  for (const id of ["prev-frame", "next-frame"]) el(id).disabled = frames().length < 2;
  for (const id of ["play", "interval"]) el(id).disabled = frames().length < 2 || lacksImages(group);
  for (const id of ["zoom-in", "zoom-out", "zoom-fit", "zoom-native"]) el(id).disabled = !frames().length || lacksImages(group);
  el("marks").disabled = !candidates().length || lacksImages(group);
  renderFrameInfo();
  draw();
}

function renderHistory(data, offset) {
  const rows = el("ledger-rows");
  rows.replaceChildren();
  for (const item of data.items) {
    const tr = node("tr"), name = node("td"), link = node("a", item.label || item.id);
    const targets=matchingTargets(item);
    link.href = groupLink(item.id,targets.find(t=>t.frame)||targets[0]);
    useLocalLink(link);
    name.append(link, node("small", roleLabel(item.field_role) + " · " + item.id));
    const coordinates = node("td", "RA " + decimal(item.ra, 5) + "°", "numbers");
    coordinates.append(node("small", "Dec " + decimal(item.dec, 5) + "°"));
    const count = Array.isArray(item.candidates) ? item.candidates.length : item.candidates;
    const targetCell=node("td",null,"ledger-targets");
    for (const t of targets) {
      const prefix=t.collection==="none" ? "无候选 · " : t.kind==="known" ? "" : t.kind==="rejected" ? "已排除 · " : "待确认 · ";
      const a=node("a",prefix+t.name,"target-link");
      const targetLabel=t.frame && t.kind!=="rejected" ? "影像比对" : "候选记录";
      a.append(node("span",targetLabel+" →")); a.href=groupLink(item.id,t);
      a.setAttribute("aria-label","查看 "+t.name+" 的"+targetLabel);
      useLocalLink(a); targetCell.append(a);
      if (t.credit) targetCell.append(node("small",creditSummary(t.credit),"credit-brief"));
    }
    if (item.stage === "awaiting_sol" && !targets.length) {
      const link = node("a", "查看 FITS 轨迹", "target-link");
      link.href = groupLink(item.id);
      useLocalLink(link);
      targetCell.append(link);
    } else if (!targets.length) targetCell.textContent = !count ? "无候选" :
      item.targets?.some(t=>t.kind==="rejected") ? "复核已排除" : count+" 个候选记录";
    const local = node("td");
    local.append(statusTag(lacksImages(item) ? "pending" : "done", storageLabel(item)));
    tr.append(name, coordinates, node("td", item.night || "—", "numbers"),
      node("td", item.exposures ?? item.frames?.length ?? "—"), targetCell,
      node("td", item.stage==="program_only" ? "程序筛完" : item.stage==="matrix" ? "Sol 矩阵复核" :
        item.stage==="awaiting_sol" ? item.proposals + " 条轨迹待 Sol 复核" : item.reviewed ? "已判读" : "待判读"), local);
    rows.append(tr);
  }
  const pages = Math.max(1, Math.ceil(historyTotal / pageSize));
  const page = Math.floor(offset / pageSize) + 1;
  const all = Number(data.overall ?? historyTotal);
  el("ledger-summary").textContent = historyTotal ?
    (historyTotal===all ? "共 "+all+" 组" : "符合筛选 "+historyTotal+" 组 / 全部 "+all+" 组") +
    " · 当前显示第 " + (offset + 1) + " 至 " + (offset + data.items.length) + " 组" :
    (all ? "没有符合筛选条件的图组（共 "+all+" 组）。" : "尚无观测记录。");
  el("ledger-pages").textContent = pages;
  if (document.activeElement !== el("ledger-page")) el("ledger-page").value = page;
  el("ledger-page").max = pages;
  el("ledger-prev").disabled = page <= 1;
  el("ledger-next").disabled = page >= pages;
}

async function loadHistory(force = false) {
  if (!onLedger() || (historyRequest && !force)) return;
  historyRequest?.abort();
  const request = new AbortController(), offset = pageOffset();
  historyRequest = request;
  try {
    const url = new URL("/api/history", location.href);
    setFilters(url,filters());
    url.searchParams.set("offset", offset);
    url.searchParams.set("limit", pageSize);
    const res = await fetch(url, {cache:"no-store", signal:request.signal});
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    if (request !== historyRequest || !onLedger()) return;
    if (!Array.isArray(data.items) || !validNumber(data.total)) throw new Error("台账格式异常");
    historyTotal = Number(data.total);
    const maxOffset = Math.max(0, (Math.ceil(historyTotal / pageSize) - 1) * pageSize);
    if (offset > maxOffset) {
      history.replaceState(null, "", ledgerLink(maxOffset));
      return loadHistory(true);
    }
    const signature = JSON.stringify([offset,data.items,historyTotal,data.overall,filters()]);
    if (signature !== historySignature) {
      renderHistory(data, offset);
      historySignature = signature;
    }
    historyLastRead = Date.now();
  } catch (error) {
    if (!request.signal.aborted) {
      el("ledger-summary").textContent = "台账读取失败（" + error.message + "），可点击右上角刷新。";
      historySignature = null;
    }
  } finally { if (historyRequest === request) historyRequest = null; }
}

function updateRoute() {
  const showLedger = onLedger();
  focusRoute = true;
  for (const prefix of ["seq","ledger"]) {
    for (const [key,value] of Object.entries(filters())) el(prefix+"-"+key).value=value;
  }
  el("ledger-reset").disabled=Object.values(filters()).every(value => value === "all");
  el("ledger").hidden = !showLedger;
  el("workbench").hidden = showLedger;
  el("ledger-link").setAttribute("aria-current", showLedger ? "page" : "false");
  stopPlayback();
  if (showLedger) {
    historySignature = null;
    el("ledger-summary").textContent = "正在读取观测记录…";
    el("ledger-rows").replaceChildren();
    loadHistory(true);
  } else {
    historyRequest?.abort();
    if (locationParams().get("group") !== group?.id) {
      resetView();
      group = null;
      candidateId = null;
      frameIndex = 0;
      groupSignature = null;
    }
    renderAll();
  }
  loadState(true);
}

function renderStrip() {
  const strip = el("frame-strip");
  strip.replaceChildren();
  const sequence = frames();
  const start = Date.parse(sequence[0]?.utc), end = Date.parse(sequence.at(-1)?.utc);
  const span = end - start;
  el("frame-span").textContent = sequence.length ? sequence.length + " 帧" +
    (Number.isFinite(span) && span > 0 ? " · 跨度 " + (span / 60000).toFixed(1) + " 分钟" : "") : "";
  for (const [i, frame] of sequence.entries()) {
    const button = node("button", null, "thumb");
    button.setAttribute("aria-current", String(i === frameIndex));
    button.setAttribute("aria-label", "第 " + (i + 1) + " 帧，" + (frame.utc || "") + " UTC");
    const area = node("div", null, "thumb-image");
    const plate = node("div", null, "thumb-plate");
    const ratio = Number(frame.width) / Number(frame.height);
    plate.style.setProperty("--ratio", Number.isFinite(ratio) && ratio > 0 ? ratio : 1);
    const image = node("img");
    image.alt = "";
    const src = safeUrl(frame.image_url, true);
    const available = !lacksImages(group) && frame.image_retained !== false;
    if (src && available) image.src = src;
    if (available) plate.append(image);
    if (available && Number(frame.width) > 0 && Number(frame.height) > 0) {
      for (const candidate of candidates()) {
        const point = measurement(candidate, frame);
        if (!point || !validNumber(point.x) || !validNumber(point.y)) continue;
        const marker = node("span", null, "thumb-marker");
        marker.style.left = 100 * (Number(point.x) + .5) / frame.width + "%";
        marker.style.top = 100 * (Number(point.y) + .5) / frame.height + "%";
        plate.append(marker);
      }
    }
    if (!available) { area.classList.add("archived-thumb"); area.append(node("span", "已释放")); }
    else area.append(plate);
    area.append(node("span", String(i + 1).padStart(2, "0"), "thumb-number"));
    const caption = node("span", timePart(frame.utc), "thumb-caption");
    caption.append(node("span", frame.filter || "", "thumb-band"));
    button.append(area, caption);
    button.addEventListener("click", () => { stopPlayback(); selectFrame(i); });
    strip.append(button);
  }
}

function renderCandidates() {
  const list = el("candidate-list");
  list.replaceChildren();
  el("candidate-heading").textContent = group?.proposals?.length ? "FITS 初筛轨迹" : "候选对象";
  el("candidate-count").textContent = candidates().length;
  if (!candidates().length) list.append(node("p", !group ? "等待观测序列" : group.reviewed ? "本组未记录候选。" : "等待 Codex 比对本组曝光。", "empty"));
  for (const c of candidates()) {
    const button = node("button", null, "candidate-item");
    button.setAttribute("aria-pressed", String(c.id === candidateId));
    const meta = node("small");
    meta.append(node("span", (c.observations?.length || 0) + " 帧标记"), node("span", labels[c.verification?.status || c.status] || "待查重"));
    button.append(node("strong", c.label || c.id), meta);
    if (c.credit) button.append(node("small",creditSummary(c.credit),"credit-brief"));
    if (c.collection && c.collection !== "unfiled") button.append(node("small", collectionNames[c.collection] || c.collection, "follow-up-label"));
    if (c.follow_up?.label) button.append(node("small", "复核 · " + c.follow_up.label, "follow-up-label"));
    button.addEventListener("click", () => {
      candidateId = c.id;
      const visible = measurement(c, currentFrame());
      if (!visible || currentFrame()?.image_retained===false) {
        const first = firstMeasuredFrame(c);
        if (first >= 0) { stopPlayback(); selectFrame(first); }
      }
      renderCandidates();
      draw();
    });
    list.append(button);
  }
  renderCandidateDetail();
}

function renderFollowUp(container, followUp) {
  if (!followUp) return;
  const section = node("section", null, "follow-up");
  const heading = node("h3", "后续复核");
  section.append(heading);
  if (followUp.label) section.append(node("strong", followUp.label, "follow-up-label"));
  if (followUp.summary) section.append(node("p", followUp.summary));
  if (followUp.checked_at) addFacts(section, [["复核时间", followUp.checked_at]]);
  if (Array.isArray(followUp.measurements) && followUp.measurements.length) {
    const details = node("details", null, "check-details");
    details.append(node("summary", "逐帧复核测量（" + followUp.measurements.length + "）"));
    const scroll = node("div", null, "follow-up-measurements");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "逐帧复核测量，可横向滚动");
    const table = node("table"), header = table.createTHead().insertRow(), body = table.createTBody();
    for (const label of ["帧", "像素 x, y", "净通量", "局部散布倍数", "孔径内掩膜像素数"]) {
      const th = node("th", label);
      th.scope = "col";
      header.append(th);
    }
    const number = value => validNumber(value) ? Number(value).toLocaleString("zh-CN", {maximumSignificantDigits: 6, useGrouping:false}) : "—";
    for (const m of followUp.measurements) {
      const row = body.insertRow();
      row.append(node("td", m.frame_id), node("td", number(m.x) + ", " + number(m.y)), node("td", number(m.net_flux)),
        node("td", number(m.local_scatter_units)), node("td", number(m.flagged_aperture_pixels)));
    }
    scroll.append(table);
    details.append(scroll);
    section.append(details);
  }
  if (Array.isArray(followUp.links)) {
    const links = node("div", null, "follow-up-links");
    for (const link of followUp.links) {
      if (link?.label) addLink(links, link.url, link.label);
    }
    if (links.childElementCount) section.append(links);
  }
  container.append(section);
}

async function runCandidateCheck(gid, cid, mode) {
  const key = gid + "/" + cid;
  if (candidateChecks.get(key)?.busy) return;
  const endpoint = mode === "deep" ? "deep-verify" : "recheck";
  candidateChecks.set(key, {
    busy: true,
    mode,
    message: mode === "deep"
      ? "正在执行深度检测（SkyBoT + MPC MPChecker + JPL SB-Ident / Horizons），请稍候…"
      : "正在重新执行 SkyBoT 星历查重…",
    error: false,
  });
  renderCandidateDetail();
  try {
    const response = await postTask("candidate", endpoint, {group: gid, candidate: cid});
    const outcome = response?.result || {};
    const statusText = mode === "deep"
      ? (outcome.deep_verification?.label || "深度检测已完成")
      : (outcome.label || "重新检测已完成");
    candidateChecks.set(key, {busy: false, mode, message: statusText, error: false});
    await loadState(true);
    if (onLedger()) loadHistory(true);
  } catch (error) {
    candidateChecks.set(key, {busy: false, mode, message: error.message || "检测失败，请重试。", error: true});
    renderCandidateDetail();
  }
}

function updateCollectionForm() {
  const destination = el("collection-destination").value;
  const creating = !moveTarget || destination === "new";
  const dismissing = moveTarget && destination === "none";
  el("collection-name-label").hidden = !creating;
  el("collection-name").required = creating;
  el("collection-warning").hidden = !dismissing;
  el("collection-submit").textContent = dismissing ? "确认清理影像" : !moveTarget ? "创建" : creating ? "创建并移动" : "移动";
}

function openCollectionDialog(candidate = null) {
  stopPlayback();
  moveTarget = candidate ? {group:group.id, candidate:candidate.id, expected:candidate.collection_revision || candidate.collection || "unfiled",
                            review_id:group.review.id ?? null} : null;
  const select = el("collection-destination");
  select.replaceChildren();
  for (const [id,name] of Object.entries(collectionNames)) select.add(new Option(name,id));
  select.add(new Option("新建分组…","new"));
  select.value = candidate ? candidate.collection || "unfiled" : "new";
  el("destination-label").hidden = !moveTarget;
  el("collection-name").value = "";
  el("collection-title").textContent = candidate ? "移动 " + (candidate.label || candidate.id) : "新建候选分组";
  el("collection-error").hidden = true;
  updateCollectionForm();
  el("collection-dialog").showModal();
  (candidate ? select : el("collection-name")).focus();
}

el("new-collection").onclick = () => openCollectionDialog();
el("collection-destination").onchange = updateCollectionForm;
el("collection-cancel").onclick = () => el("collection-dialog").close();
el("collection-dialog").addEventListener("cancel", event => {
  if (el("collection-submit").disabled) event.preventDefault();
});
el("collection-form").onsubmit = async event => {
  event.preventDefault();
  const submit = el("collection-submit");
  if (submit.disabled) return;
  const target = moveTarget;
  let destination = el("collection-destination").value;
  submit.disabled = el("collection-cancel").disabled = true;
  el("collection-error").hidden = true;
  try {
    if (!target || destination === "new") {
      const result = await postTask("collections","create",{name:el("collection-name").value});
      showCollections(result.collections);
      destination = result.id;
    }
    if (target) {
      const result = await postTask("candidate","move",{...target, collection:destination});
      const message = target.candidate + " 已移至「" + collectionNames[destination] + "」。";
      el("collection-message").textContent = destination === "none" ? message + "已清理 " + result.files + " 个影像文件。" : message;
      images.clear();
      usageNextRead = 0;
      const selection = filters();
      if (!inCollection({collection:destination}, selection.collection)) changeFilters(selection);
      else await loadState(true);
    } else {
      changeFilters({kind:"all",images:"all",collection:destination,role:"all",credit_status:"all"});
      el("collection-message").textContent = "已打开「" + collectionNames[destination] + "」。";
    }
    el("collection-dialog").close();
  } catch (error) {
    el("collection-error").textContent = error.message;
    el("collection-error").hidden = false;
  } finally {
    submit.disabled = el("collection-cancel").disabled = false;
  }
};

function renderDeepVerification(container, deep, currentFrameId, skybotCheckedAt, openDetails) {
  if (!deep) return;
  const section = node("section", null, "deep-check");
  const header = node("div", null, "deep-check-header");
  header.append(node("h3", "多重深度验证"), statusTag(deep.status, deep.label));
  section.append(header);
  if (deep.summary) section.append(node("p", deep.summary));
  if (skybotCheckedAt && deep.checked_at && Date.parse(skybotCheckedAt) > Date.parse(deep.checked_at)) {
    section.append(node("p", "注：此深度检测早于最近一次 SkyBoT 重新检测，可重新点击深度检测更新。", "deep-note"));
  }
  if (Array.isArray(deep.sources_summary) && deep.sources_summary.length) {
    const sources = node("div", null, "deep-sources");
    for (const src of deep.sources_summary) {
      const row = node("div", null, "deep-source-row");
      const name = node("span", null, "deep-source-name");
      name.append(node("span", null, "deep-dot " + (src.status || "")), document.createTextNode(src.name || src.id));
      row.append(name, node("span", src.detail || "—", "deep-source-detail"));
      sources.append(row);
    }
    section.append(sources);
  }
  const facts = [];
  if (deep.matched_object) facts.push(["确认天体", deep.matched_object]);
  if (validNumber(deep.max_residual_arcsec)) {
    const rmsPart = validNumber(deep.rms_residual_arcsec) ? " / RMS " + decimal(deep.rms_residual_arcsec, 2) + "″" : "";
    facts.push(["Horizons 残差", "最大 " + decimal(deep.max_residual_arcsec, 2) + "″" + rmsPart]);
  }
  const kin = deep.kinematics;
  if (kin) {
    facts.push(["实测角速度", decimal(kin.speed_arcsec_h, 2) + "″/h (" + decimal(kin.speed_deg_day, 4) + "°/d) · PA " + decimal(kin.pa_deg, 1) + "°"]);
    facts.push(["线性拟合残差", "RMS " + decimal(kin.linear_rms_arcsec, 3) + "″ · 最大 " + decimal(kin.max_fit_residual_arcsec, 3) + "″"]);
    facts.push(["黄道坐标", "λ " + decimal(kin.ecliptic_lon_deg, 2) + "° · β " + decimal(kin.ecliptic_lat_deg, 2) + "°"]);
  }
  const sbdb = deep.jpl_sbdb;
  if (sbdb) {
    const cls = [sbdb.orbit_class, sbdb.condition_code !== null && sbdb.condition_code !== undefined ? "U=" + sbdb.condition_code : null].filter(Boolean).join(" · ");
    if (cls) facts.push(["轨道类型", cls]);
    if (validNumber(sbdb.a_au) && validNumber(sbdb.e) && validNumber(sbdb.i_deg)) {
      facts.push(["轨道根数", "a " + decimal(sbdb.a_au, 2) + " AU · e " + decimal(sbdb.e, 3) + " · i " + decimal(sbdb.i_deg, 2) + "°"]);
    }
    const phys = [validNumber(sbdb.H) ? "H " + decimal(sbdb.H, 2) : null, validNumber(sbdb.rot_per_h) ? "自转 " + decimal(sbdb.rot_per_h, 2) + " h" : null].filter(Boolean).join(" · ");
    if (phys) facts.push(["物理参数", phys]);
    if (sbdb.first_obs && sbdb.last_obs) {
      const arc = sbdb.first_obs + " ~ " + sbdb.last_obs + (sbdb.n_obs_used ? " (" + sbdb.n_obs_used + " 次)" : "");
      facts.push(["观测弧段", arc]);
    }
  }
  if (deep.checked_at) facts.push(["深度检测 UTC", deep.checked_at]);
  addFacts(section, facts);

  const primaryHorizons = (deep.jpl_horizons || []).find(h => h.status === "ok" && Array.isArray(h.frames) && h.frames.length);
  if (primaryHorizons) {
    const details = node("details", null, "check-details deep-horizons-details");
    details.open = Boolean(openDetails);
    details.append(node("summary", "Horizons 逐帧 O−C 残差 · " + primaryHorizons.designation));
    const wrap = node("div", null, "deep-table-wrap");
    const table = node("table"), head = table.createTHead().insertRow(), body = table.createTBody();
    for (const label of ["帧", "ΔRA·cosδ", "ΔDec", "总残差", "V"]) {
      const th = node("th", label);
      th.scope = "col";
      head.append(th);
    }
    const signed = v => validNumber(v) ? (Number(v) >= 0 ? "+" : "") + decimal(v, 2) + "″" : "—";
    for (const row of primaryHorizons.frames) {
      const tr = body.insertRow();
      if (row.frame_id === currentFrameId) tr.className = "current-frame";
      tr.append(
        node("td", row.frame_id),
        node("td", signed(row.dra_cosd_arcsec)),
        node("td", signed(row.ddec_arcsec)),
        node("td", decimal(row.separation_arcsec, 2) + "″"),
        node("td", decimal(row.v_mag, 2))
      );
    }
    wrap.append(table);
    details.append(wrap);
    section.append(details);
  }

  const links = node("div", null, "deep-links");
  if (sbdb?.sbdb_url) addLink(links, sbdb.sbdb_url, "JPL SBDB");
  if (sbdb?.mpc_url) addLink(links, sbdb.mpc_url, "MPC 档案");
  if (primaryHorizons?.url) addLink(links, primaryHorizons.url, "Horizons 星历");
  if (deep.mpc_mpchecker?.url) addLink(links, deep.mpc_mpchecker.url, "MPC MPChecker");
  if (links.childElementCount) section.append(links);
  container.append(section);
}

function renderCredit(panel, candidate, epochsOpen) {
  const assessment = candidate.credit;
  if (!assessment) return;
  const section = node("section",null,"candidate-credit");
  const header = node("div",null,"panel-heading");
  const edit = node("a","登记与查看证据","source-link");
  const url = new URL("/credit",location.href);
  url.searchParams.set("group",group.id);
  url.searchParams.set("candidate",candidate.id);
  edit.href=url;
  header.append(node("h3","署名判定"),edit);
  section.append(header);
  const official = assessment.discovery_source;
  if (official) {
    const box=node("div",null,"credit-epoch");
    box.append(node("strong","MPC 发现记录 · ("+official.number+")"));
    addFacts(box,[["原发现者",official.name || "待核实"],["发现观测日",official.discovery_date],
      ["发现地点",official.location],["观测台站",official.obs_code],["正式发表日期",official.publication_date || "未取得"],
      ["查询时间",official.checked_at],["查询异常",official.error]]);
    if (official.source_url) addLink(box,official.source_url,"MPC 发现归属表");
    section.append(box);
  }
  for (const [key,title] of Object.entries({...creditRoles,submitter:"提交者"})) {
    const role = key === "submitter" ? assessment.submitter : assessment.roles[key];
    if (!role) continue;
    const row = node("div",null,"credit-role");
    const name = role.name || "姓名未登记";
    const party = {team:"本团队",external:"外部",unknown:""}[role.attribution];
    row.append(node("strong",title),node("span",creditStates[role.status]||role.status,"credit-state "+role.status));
    row.append(node("span",[name,party].filter(Boolean).join(" · "),"credit-name"));
    if (role.reason) row.append(node("p",role.reason));
    if (role.evidence?.length) {
      const refs=node("p",null,"credit-references");
      for (const [i,ref] of role.evidence.entries()) {
        if (i) refs.append(document.createTextNode(" · "));
        if (/^https?:\/\//i.test(ref)) addLink(refs,ref,"来源 "+(i+1));
        else refs.append(document.createTextNode(ref));
      }
      row.append(refs);
    }
    section.append(row);
  }
  const epochs = assessment.epochs || [];
  if (epochs.length) {
    const details = node("details",null,"credit-epochs");
    details.open=epochsOpen;
    details.append(node("summary","逐帧来源与测量署名（"+epochs.length+"）"));
    for (const epoch of epochs) {
      const f = frames().find(frame=>frame.id === epoch.id);
      const div = node("div",null,"credit-epoch");
      const source = {legacy_pixel:"PS1 存档影像",ps1:"PS1 DR2 星表",itf:"MPC ITF",unknown:"来源待核"}[epoch.source] || epoch.source;
      div.append(node("strong",[epoch.id,epoch.exposure_utc||epoch.utc||f?.utc||epoch.night].filter(Boolean).join(" · ")));
      const facts = epoch.facts || {};
      const measurement = epoch.measurement || {};
      const checks = {clear:"已查无匹配",match:"已匹配",unknown:"待核实"};
      const check = value => value && [checks[value.status]||value.status,value.evidence].filter(Boolean).join(" · ");
      const report = {yes:"已报告",no_match:"两项查重无匹配",unknown:"待核实"};
      addFacts(div,[["数据来源",source],["曝光标识",epoch.exposure_id],["原始观测台站",epoch.obs_code || "待核实"],
        ["原测量者",epoch.original_measurer || "待核实"],["原提交者",epoch.original_submitter || "待核实"],
        ["原提交时间",epoch.original_submitted_at],["既有报告",report[epoch.already_reported]],
        ["ITF 入档时间",epoch.archived_at],["发表日期",epoch.published_at],
        ["本地独立测量者",facts.name || (measurement.attribution==="team" && measurement.name) || "姓名未登记"],
        ["本地测量时间",epoch.measured_at],["测量署名",creditStates[measurement.status]],
        ["依据",measurement.reason],["原始影像",facts.image||f?.filename],["测量方法",facts.method],
        ["参考星表",facts.astCat],["ITF 轨迹比对",check(epoch.report_checks?.itf||facts.itf)],
        ["已发表测量比对",check(epoch.report_checks?.published||facts.published)],["提交者",epoch.submitter],
        ["提交时间",epoch.submitted_at],["回执",epoch.receipt],["回执时间",epoch.receipt_at]]);
      if (epoch.source_url || f?.source_url) addLink(div,epoch.source_url||f.source_url,"原始曝光");
      details.append(div);
    }
    section.append(details);
  }
  panel.append(section);
}

function renderCandidateDetail() {
  const panel = el("candidate-detail"), candidate = chosenCandidate(), frame = currentFrame();
  const key = candidate ? group.id + "/" + candidate.id : "";
  const sameCandidate = panel.dataset.candidate === key;
  const measurementsOpen = sameCandidate && panel.querySelector(".follow-up details")?.open;
  const checkOpen = sameCandidate && panel.querySelector(":scope > .check-details")?.open;
  const deepHorizonsOpen = sameCandidate && panel.querySelector(".deep-horizons-details")?.open;
  const epochsOpen = sameCandidate && panel.querySelector(".credit-epochs")?.open;
  panel.dataset.candidate = key;
  panel.replaceChildren();
  if (!candidate) return;
  renderCredit(panel,candidate,Boolean(epochsOpen));
  if (group.reviewed && group.review) {
    const move = node("button", "移动分组", "view-link");
    move.type = "button";
    move.id = "candidate-move";
    move.onclick = () => openCollectionDialog(candidate);
    panel.append(move);
  }
  const check = candidate.verification || {};
  const observation = measurement(candidate, frame);
  if (candidate.follow_up) {
    renderFollowUp(panel, candidate.follow_up);
    const measurements = panel.querySelector(".follow-up details");
    if (measurementsOpen && measurements) measurements.open = true;
    panel.append(node("h3", "原始查重记录", "verification-heading"));
  }
  const statusRow = node("div", null, "candidate-status-row");
  statusRow.append(statusTag(check.status || candidate.status, check.label));
  const checkState = candidateChecks.get(key);
  const canCheck = candidate.status !== "awaiting_sol" && (candidate.observations?.length || 0) >= 3;
  if (canCheck) {
    const actions = node("div", null, "candidate-actions");
    const recheckBtn = node("button", checkState?.busy && checkState.mode === "recheck" ? "检测中…" : "重新检测", "check-action");
    recheckBtn.type = "button";
    recheckBtn.id = "candidate-recheck";
    recheckBtn.title = "再次执行 SkyBoT 星历查重（600″ 检索半径）";
    recheckBtn.disabled = Boolean(checkState?.busy);
    recheckBtn.addEventListener("click", () => runCandidateCheck(group.id, candidate.id, "recheck"));
    const deepBtn = node("button", checkState?.busy && checkState.mode === "deep" ? "深度检测中…" : "深度检测", "check-action deep");
    deepBtn.type = "button";
    deepBtn.id = "candidate-deep-verify";
    deepBtn.title = "执行多重交叉验证（SkyBoT + MPC MPChecker + JPL SB-Ident / Horizons 精确星历）";
    deepBtn.disabled = Boolean(checkState?.busy);
    deepBtn.addEventListener("click", () => runCandidateCheck(group.id, candidate.id, "deep"));
    actions.append(recheckBtn, deepBtn);
    statusRow.append(actions);
  }
  panel.append(statusRow);
  if (checkState?.message) {
    const notice = node("p", checkState.message, "candidate-check-status" + (checkState.error ? " error" : ""));
    notice.setAttribute("role", "status");
    panel.append(notice);
  }
  const fields = [];
  if (candidate.verdict) {
    fields.push(["Sol 复核", candidate.verdict === "moving" ? "可见运动" : "疑似，保留"]);
    fields.push(["Sol 支持的曝光", (candidate.supported_frames || []).join("、") || "仍待确认"]);
  }
  if (check.matched_object) fields.push(["天体", check.matched_object]);
  if (observation) {
    fields.push(["像素 x, y", decimal(observation.x, 1) + ", " + decimal(observation.y, 1)]);
    if (validNumber(observation.ra) && validNumber(observation.dec))
      fields.push(["RA, Dec (°)", decimal(observation.ra, 6) + ", " + decimal(observation.dec, 6)]);
  } else panel.append(node("p", "当前曝光无此对象的测量。"));
  addFacts(panel, fields);
  if (candidate.evidence) panel.append(node("p", candidate.evidence));
  if (check.summary) panel.append(node("p", check.summary));
  if (candidate.deep_verification) {
    renderDeepVerification(panel, candidate.deep_verification, frame?.id, check.checked_at, deepHorizonsOpen);
  }
  const match = check.frames?.find(result => result.frame_id === frame?.id);
  if (match) {
    const details = node("details", null, "check-details");
    details.open = Boolean(checkOpen);
    details.append(node("summary", "本帧查重详情"));
    const named = (match.objects || []).find(o => (o.number ? "(" + o.number + ") " : "") + o.name === check.matched_object);
    addFacts(details, [
      ["台站", check.observer], ["搜索半径", validNumber(check.radius_arcsec) ? check.radius_arcsec + "″" : null],
      ["位置容差", validNumber(check.tolerance_arcsec) ? check.tolerance_arcsec + "″" : null],
      ["视场内目录对象", match.status === "ok" ? match.objects?.length : null],
      ["本帧位置残差", named && validNumber(named.separation_arcsec) ? decimal(named.separation_arcsec, 2) + "″" : null],
      ["查重时间 UTC", check.checked_at]
    ]);
    if (match.error) details.append(node("p", match.error));
    addLink(details, match.url, "打开 SkyBoT 原始查询");
    panel.append(details);
  }
}

function renderFrameInfo() {
  const frame = currentFrame(), panel = el("frame-info");
  panel.replaceChildren();
  el("frame-counter").textContent = frame ? "当前帧 " + (frameIndex + 1) + " / " + frames().length : "当前帧 —";
  const meta = el("stage-meta");
  meta.hidden = !frame;
  if (!frame) { panel.append(node("p", "等待曝光数据", "empty")); return; }
  meta.textContent = [datePart(frame.utc), timePart(frame.utc) + " UTC", frame.filter && frame.filter + " 波段"].filter(Boolean).join("  ·  ");
  addFacts(panel, [
    ["曝光中点 UTC", frame.utc], ["波段", frame.filter],
    ["图像尺寸", frame.width && frame.height ? frame.width + " × " + frame.height + " px" : null],
    ["有效像素", validNumber(frame.valid_fraction) ? decimal(100 * frame.valid_fraction, 1) + "%" : null],
    ["曝光时长", validNumber(frame.exptime) ? frame.exptime + " s" : null], ["档案曝光", frame.exposure || frame.shortname || frame.id]
  ]);
  addLink(panel, frame.source_url, "原始曝光来源");
}

function setStageMessage(message) {
  el("stage-message").textContent = message;
  el("stage-message").hidden = !message;
}

function drawable(frame) {
  if (frame.image_retained === false) return {failed: true};
  const src = safeUrl(frame.image_url, true);
  if (!src) return {failed: true};
  if (images.has(src)) return images.get(src);
  const generation = imageGeneration, image = new Image(), record = {image, ready: false, failed: false};
  const update = () => {
    if (generation === imageGeneration && currentFrame()?.image_url === frame.image_url) draw();
  };
  image.onload = () => { record.ready = true; update(); };
  image.onerror = () => { record.failed = true; update(); };
  images.set(src, record);
  image.src = src;
  return record;
}

function draw() {
  const width = canvas.clientWidth, height = canvas.clientHeight, dpr = window.devicePixelRatio || 1;
  if (width <= 0 || height <= 0) return;
  if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  geometry = null;
  const frame = currentFrame();
  if (frame?.image_retained === false && !lacksImages(group)) {
    setStageMessage("此帧影像已释放，曝光记录已保留。");
    return;
  }
  if (lacksImages(group)) {
    setStageMessage((group.released ? "本组影像已释放。" : "本组仅保留元数据。") + "可逐帧查看已保存的曝光和测量记录。");
    return;
  }
  if (!frame) { setStageMessage("等待下载同一天区的曝光序列"); return; }
  const record = drawable(frame);
  if (!record.ready) { setStageMessage(record.failed ? "本帧图像读取失败" : "正在载入曝光…"); return; }
  setStageMessage("");
  const iw = record.image.naturalWidth, ih = record.image.naturalHeight;
  if (fit) { scale = Math.min(width / iw, height / ih); panX = panY = 0; }
  // Limit the pan so that at least a small part of the image remains in the viewport.
  const maxX = Math.max(0, (width + iw * scale) / 2 - 26), maxY = Math.max(0, (height + ih * scale) / 2 - 26);
  panX = Math.min(maxX, Math.max(-maxX, panX));
  panY = Math.min(maxY, Math.max(-maxY, panY));
  const left = (width - iw * scale) / 2 + panX, top = (height - ih * scale) / 2 + panY;
  geometry = {left, top, iw, ih};
  ctx.imageSmoothingEnabled = scale < 1;
  ctx.drawImage(record.image, left, top, iw * scale, ih * scale);
  el("zoom-fit").textContent = Math.round(100 * scale) + "%";
  if (!showMarks) return;
  ctx.save();
  ctx.beginPath(); ctx.rect(left, top, iw * scale, ih * scale); ctx.clip();
  for (const candidate of candidates()) {
    const point = measurement(candidate, frame);
    if (!point || !validNumber(point.x) || !validNumber(point.y)) continue;
    const selected = candidate.id === candidateId;
    // Integer pixel coordinates identify pixel centers in the displayed PNG.
    const x = left + (Number(point.x) + .5) * scale, y = top + (Number(point.y) + .5) * scale;
    const radius = Math.max(8, Math.min(35, 6 * scale));
    ctx.strokeStyle = selected ? "#ff4f48" : "#ec6e69";
    ctx.lineWidth = selected ? 2 : 1.5;
    ctx.beginPath(); ctx.arc(x, y, radius, 0, 2 * Math.PI); ctx.stroke();
    if (selected) {
      const name = String(candidate.label || candidate.id);
      ctx.font = "11px 'Microsoft YaHei UI',sans-serif";
      const tw = ctx.measureText(name).width, tx = Math.max(left + 3, Math.min(left + iw * scale - tw - 6, x + radius + 4));
      const ty = Math.max(top + 14, Math.min(top + ih * scale - 2, y - radius - 1));
      ctx.fillStyle = "#170b0bde"; ctx.fillRect(tx - 2, ty - 11, tw + 4, 15);
      ctx.fillStyle = "#ffb8b3"; ctx.fillText(name, tx, ty);
    }
  }
  ctx.restore();
}

function zoomTo(nextScale, anchor) {
  if (!geometry) return;
  const oldScale = scale;
  const a = anchor || {x: canvas.clientWidth / 2, y: canvas.clientHeight / 2};
  const x = (a.x - geometry.left) / oldScale, y = (a.y - geometry.top) / oldScale;
  fit = false;
  scale = Math.max(.02, Math.min(32, nextScale));
  panX = a.x - x * scale - (canvas.clientWidth - geometry.iw * scale) / 2;
  panY = a.y - y * scale - (canvas.clientHeight - geometry.ih * scale) / 2;
  draw();
}

function pointer(event) {
  const rect = canvas.getBoundingClientRect();
  return {x: event.clientX - rect.left, y: event.clientY - rect.top};
}

canvas.addEventListener("wheel", event => {
  if (!geometry) return;
  event.preventDefault();
  zoomTo(scale * (event.deltaY < 0 ? 1.2 : 1 / 1.2), pointer(event));
}, {passive: false});
canvas.addEventListener("pointerdown", event => {
  if (event.button !== 0 || !geometry) return;
  drag = pointer(event);
  canvas.setPointerCapture(event.pointerId);
});
canvas.addEventListener("pointermove", event => {
  if (!geometry) return;
  const pos = pointer(event);
  if (drag && (drag.x !== pos.x || drag.y !== pos.y)) {
    fit = false;
    panX += pos.x - drag.x;
    panY += pos.y - drag.y;
    drag = pos;
    canvas.classList.add("panning");
    draw();
  }
  const x = Math.floor((pos.x - geometry.left) / scale), y = Math.floor((pos.y - geometry.top) / scale);
  el("pixel-readout").hidden = x < 0 || y < 0 || x >= geometry.iw || y >= geometry.ih;
  el("pixel-readout").textContent = "x " + x + " · y " + y;
});
canvas.addEventListener("lostpointercapture", () => { drag = null; canvas.classList.remove("panning"); });
canvas.addEventListener("pointerleave", () => { el("pixel-readout").hidden = true; });

function stopPlayback() {
  clearInterval(timer);
  timer = null;
  el("play-icon").textContent = "▶";
  el("play-label").textContent = "闪烁播放";
  el("play").setAttribute("aria-pressed", "false");
}

function startPlayback() {
  if (frames().length < 2 || lacksImages(group)) return;
  stopPlayback();
  const playable = frames().map((f,i)=>f.image_retained!==false ? i : -1).filter(i=>i>=0);
  if (playable.length<2) return;
  for (const i of playable) drawable(frames()[i]);
  el("play-icon").textContent = "Ⅱ";
  el("play-label").textContent = "暂停播放";
  el("play").setAttribute("aria-pressed", "true");
  timer = setInterval(() => selectFrame(playable[(playable.indexOf(frameIndex)+1)%playable.length]), Number(el("interval").value));
}

const togglePlayback = () => timer === null ? startPlayback() : stopPlayback();
el("play").addEventListener("click", togglePlayback);
el("prev-frame").addEventListener("click", () => { stopPlayback(); selectFrame(frameIndex - 1); });
el("next-frame").addEventListener("click", () => { stopPlayback(); selectFrame(frameIndex + 1); });
el("interval").addEventListener("change", () => { if (timer !== null) startPlayback(); });
el("marks").addEventListener("click", () => {
  showMarks = !showMarks;
  el("marks").setAttribute("aria-pressed", String(showMarks));
  el("frame-strip").classList.toggle("hide-marks", !showMarks);
  draw();
});
el("zoom-fit").addEventListener("click", () => { fit = true; draw(); });
el("zoom-native").addEventListener("click", () => zoomTo(1));
el("zoom-in").addEventListener("click", () => zoomTo(scale * 1.4));
el("zoom-out").addEventListener("click", () => zoomTo(scale / 1.4));
el("refresh").addEventListener("click", () => {
  images.clear();
  usageNextRead = 0;
  loadState(true);
  if (onLedger()) loadHistory(true); else draw();
});
useLocalLink(el("ledger-link"));
useLocalLink(el("return-viewer"));
function navPage(step) {
  const url = setFilters(new URL("/",location.href),filters());
  url.searchParams.set("seq",String(Math.max(0,navOffset+step*navLimit)));
  navigate(url);
}
el("seq-prev").onclick=()=>navPage(-1);
el("seq-next").onclick=()=>navPage(1);
el("ledger-prev").addEventListener("click", () => navigate(ledgerLink(Math.max(0, pageOffset() - pageSize))));
el("ledger-next").addEventListener("click", () => navigate(ledgerLink(pageOffset() + pageSize)));
el("ledger-jump").addEventListener("submit", event => {
  event.preventDefault();
  const page = Number(el("ledger-page").value);
  if (Number.isInteger(page) && page > 0 && (page - 1) * pageSize < historyTotal) navigate(ledgerLink((page - 1) * pageSize));
});
document.addEventListener("keydown", event => {
  if (onLedger() || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || frames().length < 2) return;
  if (event.target.closest("input,select,textarea,a,button,summary,[contenteditable=true]")) return;
  if (event.code === "Space") { event.preventDefault(); togglePlayback(); }
  if (event.code === "ArrowLeft" || event.code === "ArrowRight") {
    event.preventDefault(); stopPlayback(); selectFrame(frameIndex + (event.code === "ArrowLeft" ? -1 : 1));
  }
});
function refreshVisible() {
  if (document.hidden) return;
  loadState();
  if (onLedger() && Date.now() - historyLastRead > 15000) loadHistory();
}
document.addEventListener("visibilitychange", () => { if (document.hidden) stopPlayback(); else refreshVisible(); });
window.addEventListener("popstate", updateRoute);
new ResizeObserver(draw).observe(canvas);
initFilters();
// A viewer started before the upgrade still serves these shared static assets.
if (location.port === "8765") {
  fetch("/api/version").then(response => {
    if (response.status === 404) {
      const destination = new URL("/linkages", location.href);
      destination.port = "8766";
      el("cross-night-link").href = destination.href;
    }
  }).catch(() => {});
}
updateRoute();
setInterval(refreshVisible, 5000);
