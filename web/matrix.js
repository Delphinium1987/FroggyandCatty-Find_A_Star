"use strict";
const byId = id => document.getElementById(id);
const verdicts = {moving:"可见运动", suspect:"疑似", reject:"已排除"};
let result, epoch = 0, count = 0, selected, timer;
const previews = new Map(), cards = new Map();

function imageAt(url) {
  if (!previews.has(url)) {
    const img = new Image();
    img.onload = draw;
    img.onerror = draw;
    previews.set(url,img);
    img.src = url;
  }
  return previews.get(url);
}
function draw() {
  if (!result) return;
  byId("matrix-status").textContent = result.model + " · " + result.cells.length + " 个候选位置 · 曝光 " + (epoch+1) + " / " + count;
  for (const c of result.cells) {
    const {button,canvas,msg} = cards.get(c.cell);
    const f = c.frames[epoch], [x,y,x1,y1] = c.crop;
    const w = x1-x, h = y1-y;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0,0,w,h);
    const img = f?.image ? imageAt(f.image) : null;
    const ready = img && img.complete && img.naturalWidth>0;
    if (ready) {
      ctx.drawImage(img,x,y,w,h,0,0,w,h);
      if (f.point && byId("mcircles").checked) {
        ctx.beginPath();ctx.arc(f.point.x-x+.5,f.point.y-y+.5,6,0,2*Math.PI);
        ctx.lineWidth=1.2;ctx.strokeStyle="#ff504d";ctx.stroke();
      }
    }
    msg.textContent = !f ? "此格无曝光" : !f.image ? "影像已释放" : ready ? "" : img.complete ? "载入失败" : "载入中…";
    button.setAttribute("aria-pressed", String(c.cell===selected.cell));
  }
  byId("mheading").textContent = "格 " + selected.cell + " · " + verdicts[selected.verdict];
  byId("mreason").textContent = selected.reason;
  byId("mepoch").textContent = selected.frames[epoch]?.utc || "";
  byId("mlink").href = "/?group=" + encodeURIComponent(selected.group);
  byId("mlink").hidden = false;
}
function tick(delta) { if (count) { epoch = (epoch+delta+count)%count; draw(); } }
function stop() {clearInterval(timer);timer = null;byId("mplay").textContent="闪烁播放";}
byId("mprev").onclick=()=>{stop();tick(-1);};
byId("mnext").onclick=()=>{stop();tick(1);};
byId("mplay").onclick=()=>{
  if (timer) return stop();
  if (!count) return;
  timer=setInterval(()=>tick(1),650);byId("mplay").textContent="暂停播放";
};
byId("mcircles").onchange=draw;
document.addEventListener("visibilitychange",()=>{if(document.hidden) stop();});
async function load() {
  const response=await fetch("/api/matrix"+location.search,{cache:"no-store"});
  if (!response.ok) throw Error("没有找到该次矩阵回执");
  result=await response.json();
  count=Math.max(...result.cells.map(c=>c.frames.length));
  selected=result.cells.find(c=>c.verdict!=="reject") || result.cells[0];
  for (let i=1;i<=16;i++) {
    const c=result.cells.find(cell=>cell.cell===i);
    const button=document.createElement("button");
    button.className="matrix-cell";
    byId("matrix-grid").append(button);
    if (!c) {button.disabled=true;button.textContent="空格";continue;}
    const label=document.createElement("span"), canvas=document.createElement("canvas"), msg=document.createElement("small");
    label.textContent=String(i).padStart(2,"0")+" · "+verdicts[c.verdict];
    canvas.width=c.crop[2]-c.crop[0];canvas.height=c.crop[3]-c.crop[1];
    button.append(label,canvas,msg);
    button.onclick=()=>{selected=c;draw();};
    cards.set(i,{button,canvas,msg});
  }
  draw();
}
load().catch(error=>{byId("matrix-status").textContent=error.message;});
