(async function(){
'use strict';
try{
 const catalogData=await Archive.start();

'use strict';
let mpcLive=window.MPC_LIVE||{groups:{},notices:{},events:[]};
const mpcNames={itf:'仍在 ITF',identified:'关联已确认',numbered:'已获永久编号',partial:'部分归属',conflict:'归属需复核',other:'状态待核对',error:'查询未完成',returned:'已退回',rejected:'已拒收',failed:'自动处理未通过',accepted:'通知确认接受',clear:'撤销登记'};
const localTime=t=>t?t.slice(0,19).replace('T',' '):'暂无记录';
const mpcText=a=>a?[(mpcNames[a.kind]||a.kind),a.permid?'('+a.permid+')':'',a.designation,a.name].filter(Boolean).join(' '):'尚未查询';
function latestOf(x){const v=mpcLive.groups[x.number];return v&&v.id===x.id?v:null}
function mpcKind(x){
 const a=latestOf(x),m=mpcLive.notices[x.number];
 if(!m)return a?.kind||'';
 if(['identified','numbered'].includes(a?.kind))return ['returned','rejected'].includes(m.kind)?'conflict':a.kind;
 return m.kind
}
function mpcLabel(x){
 const a=latestOf(x),kind=mpcKind(x);
 if(x.review.mpc?.duplicate)return '重复 · '+(a?.permid?'('+a.permid+')':a?.designation||x.review.mpc.designation);
 if(['numbered','identified'].includes(kind))return kind==='numbered'?'已编号 · '+a.permid:'已确认 · '+a.designation;
 return kind&&kind!=='itf'?mpcNames[kind]:x.label
}
function mpcTone(x){
 if(x.review.mpc?.duplicate)return 'dup';
 const k=mpcKind(x);
 return ['numbered','identified','accepted'].includes(k)?'verified':['rejected','returned','failed'].includes(k)?'adverse':['partial','conflict','other'].includes(k)?'unclear':x.review.mpc?.auto_rejection_risk?'risk':x.group
}
function mpcFilterOptions(){
 return [['liveID','确认关联或编号',x=>['identified','numbered','accepted'].includes(mpcKind(x))&&!isDup(x)],['liveNo','获得永久编号',x=>!!latestOf(x)?.permid],['liveWait','仍在 ITF',x=>mpcKind(x)==='itf'],['liveProblem','退回 / 拒收 / 自动失败',x=>['rejected','returned','failed'].includes(mpcKind(x))],['livePart','归属需复核',x=>['partial','conflict','other'].includes(mpcKind(x))],['liveErr','查询未完成',x=>!!(latestOf(x)?.error||latestOf(x)?.lookupWarning)]]
}
function mpcTerms(x){
 const a=latestOf(x);return [a&&mpcText(a),mpcNames[mpcKind(x)],a?.designation?.replaceAll(' ','')].join(' ').toLowerCase()
}
function liveBrief(x){
 if(x.group!=='submitted')return '';
 const a=latestOf(x),n=mpcLive.notices[x.number];
 return `<span class="liveSummary">${esc(mpcText(a))}${n?'　·　通知登记 '+esc(mpcNames[n.kind]):''}${a?'　<span class="caption">'+localTime(a.checked)+' 北京时间</span>':''}${a?.error||a?.lookupWarning?'<strong class="gold">　查询不完整</strong>':''}</span><div class="liveControls"><button data-sync="snapshot">快照详情</button></div>`
}
function liveResult(x){
 if(x.group!=='submitted')return '';
 const a=latestOf(x),n=mpcLive.notices[x.number];if(!a&&!n)return '';
 const known=['identified','numbered'].includes(a?.kind);
 const desc=!a?'尚无公开归属查询记录。':a.kind==='itf'?'全组记录仍在 ITF。仅凭公开归属无法确认申请是否已处理。':known?'全组测点已归入同一天体。'+(a.published===a.total?'全部观测已发表。':'部分或全部观测待发表。')+'发现权以 MPC 公告为准。':a.kind==='partial'?'只有部分测点已有归属，需检查各条短轨。':a.kind==='conflict'?'各测点或前后记录的归属不一致，请核对回执。':a.kind==='error'?'此次未能完成核对。':'有观测状态尚需人工核对。';
 const details=a?.by?.map(q=>`${esc(q.status)} ${esc(q.designation||'')} × ${q.count}`).join('　·　');
 const hist=mpcLive.events.filter(z=>String(z.number)===String(x.number));
 return `<div class="result liveResult"><h3>${esc(mpcNames[mpcKind(x)]||'最新状态')}${a?.permid?'　('+esc(a.permid)+')':''}${a?.designation?'　'+esc(a.designation):''}</h3>
 ${n?`<p>本地登记通知　<b>${esc(mpcNames[n.kind])}</b>　${esc(n.date)}　${esc(n.reason)}</p>`:''}
 ${n&&known?'<p class="gold">公开观测归属与提交处理分开记录，请同时核对通知日期。</p>':''}
 <p>${desc}</p>${a?`<p class="note">${localTime(a.checked)} 北京时间　·　取得 ${a.seen}/${a.total} 个观测 ID　·　${details}</p>`:''}
 ${a?.previous?`<p class="note">此前归属　${esc(mpcText(a.previous))}</p>`:''}
 ${a?.error?`<p class="gold">${localTime(a.attempt||a.checked)}　${esc(a.error)}${a.attempt?'，保留上次有效记录。':''}</p>`:''}
 ${a?.lookupWarning?`<p class="gold">${esc(a.lookupWarning)}</p>`:''}
 ${doc([[a?.evidence,'WAMO 原始回执'],['mpc-updates/latest.csv','最新状态 CSV',true],['mpc-updates/latest.json','状态记录 JSON'],['mpc/index.html#group-'+x.number,'查看提交明细']])}
 ${hist.length?fold('状态变更记录 · '+hist.length,hist.map(e=>`<p class="note">${localTime(e.time)}　${esc(mpcNames[e.kind])}　${esc(e.reason)}</p>`).join('')):''}
 </div>`
}


/* Offline heliocentric display. MU is identical to the archived orbit fitter, in au³/d². */
(function(){
'use strict';
const MU=.0002959122082855911,AU=149597870.7,DAY=86400000,tau=2*Math.PI,rad=Math.PI/180;
const {sin,cos,sqrt,atan2,hypot}=Math;
const mod=(x,p)=>((x%p)+p)%p,clamp=(x,lo,hi)=>Math.max(lo,Math.min(hi,x));
let live=null;
const fmt=(x,n)=>Number(x).toFixed(n);
function available(model){
 const o=model?.o;
 return !!o&&['a','e','Omega','omega','i','M0','epoch_jd_tdb'].every(k=>Number.isFinite(o[k]))&&o.a>0&&o.e>=0&&o.e<1
}
function solve(M,e){
 M=mod(M+Math.PI,tau)-Math.PI;
 let E=e<.8?M:Math.sign(M)*Math.PI;
 for(let j=0;j<20;j++){
  const d=(E-e*sin(E)-M)/(1-e*cos(E));E-=d;
  if(Math.abs(d)<1e-13)break
 }
 return E
}
function close(){if(live){live.release();live=null}}
function open(host,model,number,modeTitle){
 if(live?.host===host&&live.model===model&&live.number===number&&live.title===modeTitle){live.refresh();return true}
 close();
 if(!available(model)){
  host.innerHTML='<div class="ov-wrap ov-empty">当前档案没有完整的椭圆轨道根数。请选择其他拟合版本查看。</div>';
  return false
 }
 const o=model.o,{a,e}=o,n=sqrt(MU/a**3),P=tau/n,b=a*sqrt(1-e*e),q=a*(1-e),Q=a*(1+e);
 // The time of perihelion nearest (preceding) the osculating epoch. Approximate
 // TDB − UTC by 69.184s for the present visualization, ignoring subsecond terms.
 const tPeri=(o.epoch_jd_tdb-2440587.5-o.M0*rad/n)*DAY-69184;
 const position=E=>[a*(cos(E)-e),b*sin(E),0];
 const O=o.Omega*rad,w=o.omega*rad,i=o.i*rad;
 const U=[cos(O)*cos(w)-sin(O)*sin(w)*cos(i),sin(O)*cos(w)+cos(O)*sin(w)*cos(i),sin(w)*sin(i)];
 const V=[-cos(O)*sin(w)-sin(O)*cos(w)*cos(i),-sin(O)*sin(w)+cos(O)*cos(w)*cos(i),cos(w)*sin(i)];
 const ring=Array.from({length:361},(_,j)=>position(tau*j/360));
 const times=Array.from({length:24},(_,j)=>position(solve(tau*j/24,e)));
 host.innerHTML=`<div class="ov-wrap">
 <div class="ov-top"><div class="ov-mode"><span class="ov-live"></span><strong>日心轨道</strong><small data-v="version"></small></div>
 <div class="ov-nav" role="group" aria-label="轨道视角"><button data-cam="tilt">立体视角</button><button data-cam="top">黄道俯视</button><button data-cam="orbit">轨道平面</button></div></div>
 <div class="ov-stage">
 <canvas tabindex="0" role="img" aria-label="绕日轨道示意，拖动或按方向键旋转视角。太阳为焦点。"></canvas>
 <div class="ov-data">
 <div><span>公转周期</span><b>${fmt(P/365.25,3)} <i>年</i></b><small class="ov-tiny">${fmt(P,2)} 天</small></div>
 <div><span>瞬时轨道速度</span><b data-v="velocity"></b></div>
 <div><span>日心距离</span><b data-v="dist"></b><small data-v="km" class="ov-tiny"></small></div>
 <div class="ov-apsides"><span>近日点 <strong>${fmt(q,3)} au</strong></span><span>远日点 <strong>${fmt(Q,3)} au</strong></span></div>
 </div></div>
 <div class="ov-foot"><div class="ov-controls">
 <button data-v="play">Ⅱ　暂停</button>
 <select aria-label="公转演示速度" data-v="rate">
 <option value="1">实时 1×</option><option value="86400">1 天 / 秒</option><option value="2592000">30 天 / 秒</option><option value="loop">20 秒 / 圈</option></select>
 <button data-v="now">回到现在</button><time data-v="date"></time></div>
 <div class="ov-timeline"><span>近日点</span><input data-v="seek" type="range" min="0" max="100000" value="0" aria-label="本周期时间进度"><span>下一近日点</span><span data-v="phase"></span></div>
 <p class="ov-note" data-v="tip"></p><p class="ov-note">按所选轨道根数作日心二体演示，忽略行星摄动。圆点按相等时间间隔分布。天体大小已放大，位置仅供示意。</p>
 </div></div>`;
 const root=host.firstElementChild,el=k=>root.querySelector('[data-v="'+k+'"]');
 const can=root.querySelector('canvas'),ctx=can.getContext('2d'),layer=document.createElement('canvas'),bg=layer.getContext('2d');
 const seek=el('seek'),play=el('play'),dateEl=el('date'),rate=el('rate'),tip=el('tip'),sceneNumber=String(number);
 el('version').textContent='第 '+sceneNumber+' 组 · '+modeTitle;
 let W=0,H=0,dpr=0,mode='tilt',yaw=-25*rad,pitch=53*rad,scale=1,ox=0,oy=0;
 let playing=true,real=true,speed=1,stamp=Date.now(),anchor=stamp,clock=performance.now(),raf=0,cleaned=false;
 let last=-Infinity,drag=null,rangeStart=0,touchSeek=false,lastDay='',lastV='',lastR='',lastKm='',lastPhase='';
 const project=([x,y])=>{
  if(mode==='orbit')return [x,-y,0];
  const X=x*U[0]+y*V[0],Y=x*U[1]+y*V[1],Z=x*U[2]+y*V[2];
  return mode==='top'?[X,-Y,Z]:rotate(X,Y,Z)
 };
 function rotate(X,Y,Z){
  const u=X*cos(yaw)-Y*sin(yaw),v=X*sin(yaw)+Y*cos(yaw);
  return [u,-v*cos(pitch)-Z*sin(pitch),v*sin(pitch)-Z*cos(pitch)]
 }
 const canvasPoint=([x,y])=>[ox+x*scale,oy+y*scale],map=p=>canvasPoint(project(p));
 function path(c,arr,color,width,dash=[]){
  c.beginPath();c.setLineDash(dash);c.moveTo(...arr[0]);for(let j=1;j<arr.length;j++)c.lineTo(...arr[j]);
  c.strokeStyle=color;c.lineWidth=width;c.stroke();c.setLineDash([])
 }
 function dot(c,x,y,r,color,outline=0){
  c.beginPath();c.arc(x,y,r,0,tau);
  if(outline){c.strokeStyle=color;c.lineWidth=outline;c.stroke()}else{c.fillStyle=color;c.fill()}
 }
 function glow(c,x,y,r,c0,c1){
  const grad=c.createRadialGradient(x,y,0,x,y,r);grad.addColorStop(0,c0);grad.addColorStop(.28,c1);grad.addColorStop(1,'#00000000');
  dot(c,x,y,r,grad)
 }
 function label(c,text,x,y,col,align='center',size=12){
  c.font='500 '+size+'px "Segoe UI","Microsoft YaHei UI",sans-serif';c.textAlign=align;c.textBaseline='middle';
  c.lineWidth=3;c.strokeStyle='#06131fec';c.lineJoin='round';c.strokeText(text,x,y);
  c.fillStyle=col;c.fillText(text,x,y)
 }
 let pins=[];
 function backdrop(){
  if(!W||!H)return;
  bg.setTransform(dpr,0,0,dpr,0,0);
  const plane=ring.map(project),xs=plane.map(p=>p[0]),ys=plane.map(p=>p[1]),x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
  const pad=W<380?34:49;
  scale=Math.min((W-pad*2)/Math.max(x1-x0,.001),(H-85)/Math.max(y1-y0,.001),(W-18)/(a*1.35));
  scale=Math.max(.5,scale);
  ox=W/2-(x0+x1)*scale/2;oy=H/2-5-(y0+y1)*scale/2;
  const g=bg.createLinearGradient(0,0,W,H);g.addColorStop(0,'#081421');g.addColorStop(.56,'#091c27');g.addColorStop(1,'#081621');
  bg.fillStyle=g;bg.fillRect(0,0,W,H);
  let seed=8127;
  const rand=()=>((seed=seed*16807%2147483647)/2147483647);
  for(let j=0;j<W*H/1000;j++){
   const k=rand();dot(bg,rand()*W,rand()*H,.28+.56*k,'rgba(173,209,231,'+(.18+.43*k)+')')
  }
  const pitchScale=Math.max(.08,Math.abs(cos(pitch)));
  const unit=Math.max(1,Math.ceil(Q/6));
  function grid(x,y){return canvasPoint(mode==='tilt'?rotate(x,y,0):[x,-y])}
  for(let k=unit;k<=Q*1.7;k+=unit){
   const pts=Array.from({length:181},(_,j)=>grid(k*cos(tau*j/180),k*sin(tau*j/180)));
   path(bg,pts,'#2745588c',.85,[3,4])
  }
  for(let j=0;j<16;j++){
   const ang=j*tau/16;
   path(bg,[[ox,oy],grid(Q*1.6*cos(ang),Q*1.6*sin(ang))],'#294b5e5c',.8)
  }
  const orbit=plane.map(canvasPoint);
  path(bg,orbit,'#29616355',5);path(bg,orbit,'#5fbbba',1.45);
  times.forEach(t=>dot(bg,...map(t),1.85,'#86d8d1'));
  const peri=map([q,0]),apo=map([-Q,0]);
  path(bg,[peri,apo],'#7696a777',1,[4,5]);
  pins=[];
  for(const [text,pt,col]of [['近日点',peri,'#ffc980'],['远日点',apo,'#9cc7f5']]){
   const [x,y]=pt,theta=atan2(y-(peri[1]+apo[1])/2,x-(peri[0]+apo[0])/2);
   const ex=clamp(x+37*cos(theta),24,W-24),ey=clamp(y+23*sin(theta),24,H-25);
   path(bg,[[x,y],[x+(ex-x)*.43,y+(ey-y)*.57]],col,1);
   dot(bg,x,y,3.8,'#0a1c25');dot(bg,x,y,3.3,col,1.4);
   pins.push([ex,ey]);label(bg,text,ex,ey,col,'center',11)
  }
  const sunR=W<400?8:10;
  glow(bg,ox,oy,sunR*5,'#ffb73ef0','#f391225f');
  const sun=bg.createRadialGradient(ox-2,oy-2,0,ox,oy,sunR);
  sun.addColorStop(0,'#fffdd6');sun.addColorStop(.62,'#ffdc77');sun.addColorStop(1,'#ff9b24');
  dot(bg,ox,oy,sunR,sun);
  const sunTextY=oy+sunR+13;
  label(bg,'太阳',ox,sunTextY,'#ffdb95','center',11);pins.push([ox,sunTextY],[ox,oy]);
  const topLabel=mode==='tilt'?'拖动旋转':mode==='orbit'?'沿轨道法线俯视':'黄道北极视角';
  label(bg,topLabel,14,17,'#89a5b6','left',11);
  const scaleBar=[.1,.2,.5,1,2,5,10,20,50].filter(u=>u*scale<W*.22).pop()||.1;
  const end=14+scaleBar*scale;
  path(bg,[[14,H-20],[14,H-14],[end,H-14],[end,H-20]],'#8daaba',1);
  label(bg,scaleBar+' au',end+8,H-17,'#a6bdc9','left',11);
  label(bg,'倾角 '+fmt(o.i,2)+'°',W-14,H-17,'#9ebacc','right',11)
 }


 function draw(){
  if(!W||!H||cleaned)return;
  const phase=mod((stamp-tPeri)/(P*DAY),1),M=phase*tau,E=solve(M,e);
  const r=a*(1-e*cos(E)),v=sqrt(MU*(2/r-1/a))*AU/86400;
  ctx.setTransform(dpr,0,0,dpr,0,0);ctx.drawImage(layer,0,0,W,H);
  const [x,y]=map(position(E));
  path(ctx,[[ox,oy],[x,y]],'#dbe7db77',1,[3,5]);
  // Fixed look-back in orbital phase, independent of display frame rate.
  let prev;
  for(let j=42;j>=0;j--){
   const p=map(position(solve(M-j*tau/360,e)));
   if(prev)path(ctx,[prev,p],'rgba(107,255,224,'+(1-j/43)+')',3.3);
   prev=p
  }
  glow(ctx,x,y,21,'#84ffe4','#4be8cc88');
  dot(ctx,x,y,9.3,'#7df6e3',1.25);dot(ctx,x,y,4.2,'#d7fffa');
  const labelText='第 '+sceneNumber+' 组',half=28;
  let best=-Infinity,tx,ty;
  for(const [dx,dy] of [[43,-26],[-43,-26],[43,26],[-43,26],[0,-35],[0,35]]){
   const u=clamp(x+dx,half+7,W-half-7),v=clamp(y+dy,24,H-29);
   const score=Math.min(...pins.map(([px,py])=>hypot(u-px,(v-py)*1.6)),50)+Math.min(hypot(u-x,v-y),48)-Math.abs(u-x-dx)-Math.abs(v-y-dy);
   if(score>best){best=score;tx=u;ty=v}
  }
  path(ctx,[[x+(tx-x)*.24,y+(ty-y)*.24],[tx-(tx-x)*.31,ty-(ty-y)*.31]],'#79e4d8c2',1);
  label(ctx,labelText,tx,ty,'#8df9df');
  const iso=new Date(stamp).toISOString().slice(0,19).replace('T',' ');
  if(iso!==lastDay){dateEl.textContent=iso;lastDay=iso}
  const sp=fmt(v,3),dist=fmt(r,4),km=fmt(r*AU/1e8,3),time=fmt(phase*100,1)+'%';
  if(lastV!==sp){el('velocity').innerHTML=sp+' <i>km/s</i>';lastV=sp}
  if(lastR!==dist){el('dist').innerHTML=dist+' <i>au</i>';lastR=dist}
  if(lastKm!==km){el('km').textContent=km+' 亿千米';lastKm=km}
  if(!touchSeek){
   seek.value=Math.round(phase*100000);
   if(lastPhase!==time){el('phase').textContent=time;lastPhase=time;seek.setAttribute('aria-valuetext','本周期已过 '+time)}
  }
 }
 function advance(t){
  if(playing)stamp=real?Date.now():anchor+(t-clock)*speed
 }
 function run(t){
  if(cleaned||!playing)return;
  if(t-last>=(speed===1?150:15)){advance(t);draw();last=t}
  raf=requestAnimationFrame(run)
 }
 function update(){
  if(cleaned)return;
  cancelAnimationFrame(raf);raf=0;last=-Infinity;anchor=stamp;clock=performance.now();
  play.textContent=playing?'Ⅱ　暂停':'▶　播放';play.setAttribute('aria-label',playing?'暂停':'播放');
  tip.textContent=(!playing?'已暂停，拖动时间轴可定位。':real?'实时 1× 下位移很小。选择「20 秒 / 圈」可观察完整公转。':speed===1?'按 1× 速度继续演示。点击「回到现在」可同步当前时刻。':'时间已加速，速度读数仍为轨道上的实际瞬时速度。');
  draw();if(playing)raf=requestAnimationFrame(run)
 }
 function resize(){
  W=can.clientWidth;H=can.clientHeight;dpr=Math.max(1,Math.min(window.devicePixelRatio||1,3));
  if(!W||!H)return;
  can.width=layer.width=Math.round(W*dpr);can.height=layer.height=Math.round(H*dpr);
  backdrop();draw()
 }
 function camera(key,reset=false){
  mode=key;
  if(reset){yaw=-25*rad;pitch=53*rad}
  root.querySelectorAll('[data-cam]').forEach(btn=>btn.setAttribute('aria-pressed',String(btn.dataset.cam===key)));
  backdrop();draw()
 }
 root.querySelectorAll('[data-cam]').forEach(btn=>btn.onclick=()=>camera(btn.dataset.cam,true));
 play.onclick=()=>{advance(performance.now());playing=!playing;real=false;update()};
 rate.onchange=()=>{advance(performance.now());real=false;speed=rate.value==='loop'?P*86400/20:+rate.value;playing=true;update()};
 el('now').onclick=()=>{stamp=Date.now();speed=1;rate.value='1';real=true;playing=true;update()};
 function beginSeek(){
  if(touchSeek)return;
  advance(performance.now());touchSeek=true;playing=false;real=false;rangeStart=tPeri+Math.floor((stamp-tPeri)/(DAY*P))*DAY*P;update()
 }
 seek.onpointerdown=beginSeek;
 seek.oninput=()=>{
  beginSeek();const f=Number(seek.value)/100000;stamp=rangeStart+f*P*DAY;
  lastPhase=fmt(100*f,1)+'%';el('phase').textContent=lastPhase;seek.setAttribute('aria-valuetext','本周期已过 '+lastPhase);draw()
 };
 seek.onpointerup=seek.onpointercancel=seek.onchange=seek.onblur=()=>{touchSeek=false};
 can.onpointerdown=ev=>{
  if(ev.button!==0||drag)return;
  can.setPointerCapture(ev.pointerId);
  drag={id:ev.pointerId,x:ev.clientX,y:ev.clientY,yaw:mode==='tilt'?yaw:0,pitch:mode==='tilt'?pitch:0}
 };
 can.onpointermove=ev=>{
  if(!drag||drag.id!==ev.pointerId)return;
  yaw=drag.yaw+(ev.clientX-drag.x)*.009;pitch=clamp(drag.pitch+(ev.clientY-drag.y)*.009,-1.47,1.47);camera('tilt')
 };
 can.onlostpointercapture=can.onpointerup=can.onpointercancel=()=>{drag=null};
 can.onkeydown=ev=>{
  const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[ev.key];if(!delta)return;
  ev.preventDefault();if(mode!=='tilt'){pitch=0;yaw=0}yaw+=.08*delta[0];pitch=clamp(pitch+.08*delta[1],-1.47,1.47);camera('tilt')
 };
 const observer=new ResizeObserver(resize);observer.observe(can);window.addEventListener('resize',resize);
 live={host,model,number,title:modeTitle,refresh:resize,release(){cleaned=true;cancelAnimationFrame(raf);observer.disconnect();window.removeEventListener('resize',resize);root.remove()}};
 resize();camera('tilt');update();return true
}
window.OrbitView=Object.freeze({open,close,available});
})();


const $=id=>document.getElementById(id),{meta,items,states}=catalogData;
const fmt=(n,d=2)=>n==null?'—':Number(n).toFixed(d),num=n=>n.toLocaleString('en-US');
const esc=x=>String(x??'').replace(/[&<>'"]/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[ch]));
const date=x=>x.slice(0,10),clock=x=>x.slice(11,23),dir=()=>`links/${cur.id}/`;
const href=(u,t,dl=false)=>u?`<a href="${esc(Archive.link(u))}" ${dl&&Archive.has(u)?'download':'target="_blank" rel="noopener noreferrer"'}>${esc(t)}</a>`:'';
const doc=rows=>`<div class="doc">${rows.filter(q=>q&&q[0]).map(q=>href(...q)).join('')}</div>`;
const $table=(hd,rows,cl='')=>`<div class="scroll"><table class="${cl}"><thead><tr>${hd.map(v=>`<th>${esc(v)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
const tr=(a,props='')=>`<tr ${props}>${a.map(v=>`<td>${v??'—'}</td>`).join('')}</tr>`;
const fold=(title,body,open=false)=>`<details class="fold" ${open?'open':''}><summary>${esc(title)}</summary>${body}</details>`;
const isDup=x=>!!x.review.mpc?.duplicate,isRisk=x=>x.review.mpc?.auto_rejection_risk===true,theme=mpcTone,number=x=>x.number;
const byNum=new Map(items.map(x=>[x.number,x])),byID=new Map(items.map(x=>[x.id,x]));
const resolve=q=>byID.get(q)||byNum.get(+q)||byNum.get(meta.aliases[q]);
const currentHash=()=>decodeURIComponent(location.hash.slice(1)).split('/');
let [start,initialTab]=currentHash(),group='',cur=resolve(start)||byNum.get(498),index=0,mode='main',night='',tab=['obs','check','orbit','images','conclusion'].includes(initialTab)?initialTab:'obs',shown=[],filterImage='',showMarks=true,oldQuery='';
const model=()=>mode==='raw'?cur:cur[mode],review=()=>cur.review;
const rank=x=>x.review.mpc?.ranking.rank??(x.review.submission?.submitted?100+'ABCF'.indexOf(x.review.case):200+x.number);
const sorts={rank:(a,b)=>rank(a)-rank(b),number:(a,b)=>a.number-b.number,n:(a,b)=>b.main.n-a.main.n||(b.main.arc||0)-(a.main.arc||0),rms:(a,b)=>(a.main.rms??Infinity)-(b.main.rms??Infinity),arc:(a,b)=>(b.main.arc||0)-(a.main.arc||0),time:(a,b)=>a.main.pts[0].t.localeCompare(b.main.pts[0].t)};
const categories=[['','全部轨链',items.length],...Object.entries(meta.groups).map(([v,t])=>[v,t,meta.review.groups[v]])];
$('groups').innerHTML=categories.map(([v,t,n])=>`<button data-group="${v}" class="${v}"><i class="dot"></i>${t}${v==='submitted'?'<span class="red">重复 2</span>':''}<b>${n}</b></button>`).join('');
for(const x of items){
 x.search=[x.id,x.label,x.review.mpc?.gate,isRisk(x)&&'自动拒收风险',x.review.submission?.origin,x.review.submission&&'AI 深搜 已另行提交',x.review.status,x.review.known,x.review.mpc?.link,x.review.case&&x.review.case+'案',x.review.mpc?.designation?.replaceAll(' ',''),x.review.mpc?.designation,...(x.merged||[]).flatMap(m=>[m.id,...m.pts.flatMap(p=>[p.tr,p.key,date(p.t)])]),...[...x.pts,...x.main.pts,...(x.trial?.pts||[])].flatMap(p=>[p.tr,p.site,p.key,p.obsid,date(p.t)]),...(x.review.w84||[]).flatMap(w=>[w.local,w.exposure,date(w.utc)])].join(' ').toLowerCase();
}
function filterNames(){
 const a=items.filter(x=>!group||x.group===group);
 const pool=[...mpcFilterOptions(),['receipt','MPC 已收件',x=>x.review.mpc?.submitted],['risk','自动拒收风险',isRisk],['separate','深搜已提交',x=>x.review.submission?.submitted],['dup','重复 · 已有代号',isDup],['merged','已合并轨链',x=>x.merged],['plus','有新增测点',x=>x.review.added>0],['minus','有移除测点',x=>x.review.removed.length>0],['photo','有影像试算',x=>x.trial],...[...new Set(a.filter(x=>x.group!=='submitted').map(x=>x.review.status))].map(s=>[s,s,x=>x.review.status===s])];
 $('status').innerHTML='<option value="">全部判定</option>'+pool.map(([v,t,fn])=>{const n=a.filter(fn).length;return n?`<option value="${v}">${t} · ${n}</option>`:''}).join('');
 return Object.fromEntries(pool.map(([v,t,fn])=>[v,fn]));
}
let predicates=filterNames();
$('sentFilter').onclick=e=>{const b=e.target.closest('button');if(!b)return;$('query').value='';$('status').value=b.dataset.state;list(true)};
function groupBy(g,clear=true){
 group=g;if(clear){$('query').value='';$('sort').value='rank'}
 predicates=filterNames();list(true);
}
function list(first=false){
 const q=$('query').value.trim().toLowerCase(),s=$('status').value;
 const numberMatch=q.match(/^(?:第|#)?\s*(\d{1,3})\s*组?$/),target=numberMatch?resolve(String(+numberMatch[1])):null;
 shown=items.filter(x=>(!group||x.group===group)&&(!s||predicates[s](x))&&(!q||(numberMatch?target===x:x.search.includes(q)||mpcTerms(x).includes(q)))).sort(sorts[$('sort').value]);
 $('sentFilter').hidden=group!=='submitted';
 for(const b of $('sentFilter').children)b.setAttribute('aria-pressed',String(b.dataset.state===s));
 for(const b of $('groups').children)b.setAttribute('aria-pressed',String(b.dataset.group===group));
 $('count').textContent=`${shown.length} / ${group?meta.review.groups[group]:items.length} 条候选`;
 $('content').hidden=!shown.length;$('empty').hidden=!!shown.length;
 if(shown.length&&(first||!shown.includes(cur)))resetItem(shown[0]);
 $('list').innerHTML=shown.map((x,i)=>`<button class="item ${theme(x)}" data-j="${i}" aria-current="${x===cur}"><div class="between"><span class="grp"><i class="dot"></i>第 ${x.number} 组${x.merged?' · 已合并':''}</span><span class="status">${esc(mpcLabel(x))}</span></div><small><code class="id">${x.id}</code><span>${x.main.n} 夜</span></small></button>`).join('');
 if(!shown.length){updateOrbit();return}
 paint();
 const active=$('list').querySelector('[aria-current=true]');
 $('list').scrollTop=active.offsetTop-$('list').firstElementChild.offsetTop-65;
}
function resetItem(x){cur=x;index=0;night='';mode='main';filterImage='';$('detail').scrollTop=0}
function choose(j){
 $('list').querySelector('[aria-current=true]')?.setAttribute('aria-current','false');
 $('list').children[j].setAttribute('aria-current','true');
 resetItem(shown[j]);paint()
}
$('groups').onclick=e=>{const b=e.target.closest('button');if(b)groupBy(b.dataset.group)};
$('list').onclick=e=>{const a=e.target.closest('[data-j]');if(a)choose(+a.dataset.j)};
$('query').oninput=()=>list();$('sort').onchange=()=>list(true);$('status').onchange=()=>list(true);
$('reset').onclick=()=>groupBy('');$('showall').onclick=()=>groupBy('',false);
function marker(p){return p.kind==='移除'?'red':p.kind==='影像补测'?'blue':['同夜补回','新增短轨','原补点'].includes(p.kind)?'gold':'teal'}
function paint(){
 const r=review(),m=r.mpc,a=model(),t=theme(cur),caseID=r.case;
 $('title').textContent=cur.id;$('groupno').textContent='第 '+cur.number+' 组';$('content').className=t;
 $('badge').textContent=cur.group==='pending'?meta.groups.pending:mpcLabel(cur);$('badge').className='tag '+t;
 const lead=m?(m.duplicate?'重复 · 已有代号。12 月 13 日刚被 MPC 签收，和我们的发现几乎同时（据项目记录）。':`MPC 已收件　·　${m.link}　·　${m.trksubs.length} 条短轨，${m.obs} 个既有观测点　·　${m.grade} 档 / 第 ${m.rank} 名`):r.submission?.submitted?`已另行提交 MPC　·　AI 深搜　·　${caseID} 案　·　${r.w84.length} 个 W84 位置单列复核`:`核验原判　·　${r.status}${r.known&&r.status==='已知匹配'?'　·　'+r.known:''}`;
 $('intro').innerHTML=`<span><strong>${esc(lead)}</strong>${isRisk(cur)?`<span class="riskNote">存在自动拒收风险　·　${esc(m.gate)}</span>`:''}${cur.merged?`　含原第 ${cur.merged.map(z=>z.number).join('、')} 组`:''}</span><button data-tab="conclusion">查看结论与依据 →</button>`;
 $('liveBar').hidden=cur.group!=='submitted';$('liveBar').innerHTML=liveBrief(cur);updateOrbit();
 $('json').href=Archive.link(cur.reviewPath);$('json').download=cur.id+'-核验.json';
 $('mpc').href=Archive.link(cur.mpcFile||dir()+'original.mpc80');$('mpc').textContent=cur.mpcFile?'档案 MPC80 ↓':'原始 MPC80 ↓';$('mpc').download=cur.id+(cur.mpcFile?'-档案':'-原始')+'.mpc80';
 $('versions').innerHTML=`<div class="modes">${[['main',r.fit_label||'核验档案',cur.main],['trial','含影像试算',cur.trial],['raw','原始轨链',cur]].filter(z=>z[2]).map(([v,label,b])=>`<button data-mode="${v}" class="${v===mode?'active':''}">${esc(label)} · ${b.pts.length}</button>`).join('')}</div><div class="changes"><button data-diff class="gold">＋${r.added} 新增</button><button data-diff class="${r.removed.length?'red':'muted'}">−${r.removed.length} 移除</button>${r.photo?`<button data-mode="trial" class="blue">${r.photo} 影像补测</button>`:''}</div>`;
 const o=a.o;
 const cells=o.a==null?[['观测夜',a.n,0],['档案测点',a.pts.length,0],['原始测点',cur.pts.length,0],['新增',r.added,0],['拟合 RMS / ″',a.rms,3],['移除',r.removed.length,0]]:[['半长轴 a / au',o.a,4],['离心率 e',o.e,5],['倾角 i / °',o.i,3],['近日距 q / au',o.q,4],['拟合 RMS / ″',a.rms,3],['观测弧长 / d',a.arc,2]];
 $('metrics').innerHTML=cells.map(([k,v,d])=>`<div><small>${k}</small><span class="num">${fmt(v,d)}</span></div>`).join('');
 $('legend').innerHTML=`<span class="teal">● ${mode==='raw'?'原始':'保留'}</span><span class="gold">◆ ${mode==='raw'?'原补点':'新增'}</span>${mode==='trial'?'<span class="blue">■ 补测</span>':mode==='raw'&&r.removed.length?'<span class="red">× 移除</span>':''}<span class="hideSmall">北 ↑　东 →</span>`;
 render();
}
function switchMode(v,at){
 const last=model().pts[index];
 mode=v;const pts=model().pts;
 index=at??Math.max(0,pts.findIndex(p=>p.t===last.t&&p.site===last.site));night='';filterImage='';paint();
}
function selectPoint(i){
 index=i;const p=model().pts[index];if(night&&night!==date(p.t))night=date(p.t);render()
}
function render(){
 const a=model(),p=a.pts[index];
 $('focus').innerHTML=`<strong class="teal">${index+1} / ${a.pts.length}</strong><code>${date(p.t)}　${clock(p.t)} UTC</code><span>${esc(p.site)}　${esc(p.tr)}</span><span>RA <code>${fmt(p.ra,6)}°</code></span><span>Dec <code>${fmt(p.dec,6)}°</code></span><span>残差 <code>${fmt(p.res,3)}${p.res==null?'':'″'}</code></span><span class="${marker(p)}">${p.kind}</span>`;
 for(const b of $('nav').children){b.className=b.dataset.tab===tab?'active':'';b.setAttribute('aria-pressed',String(b.dataset.tab===tab))}
 $('tabbody').innerHTML=({obs,check,orbit,images,conclusion})[tab]();
 if(tab==='images')loadArchive();
 plots();
 try{history.replaceState(null,'','#'+cur.id+'/'+tab)}catch{}
}
function origin(){
 const p=model().pts[index],ids=[p.key,p.obsid&&'obsid '+p.obsid,p.mid&&'曝光中点 '+p.mid,p.cat].filter(Boolean).join('　·　');
 return `<div class="raw"><small>第 ${index+1} 点　·　${p.kind}　·　${p.site}　${p.jd?'JD '+p.jd+' UTC':''}</small>${p.raw?`<code>${esc(p.raw)}</code>`:'<p class="note">现有档案未附这一点的 MPC80 行。</p>'}<small>${esc(ids)}</small>${p.east!=null?`<p class="caption">归档残差分量　东 ${fmt(p.east,4)}″　北 ${fmt(p.north,4)}″</p>`:''}</div>`;
}
function differences(){
 const r=review(),rows=[];
 for(const [v,pts]of [['main',cur.main.pts],['raw',cur.pts]])pts.forEach((p,i)=>{
 if(v==='main'?p.kind==='保留':p.kind!=='移除')return;
 rows.push(tr([`<span class="${marker(p)}">${p.kind}</span>`,esc(p.t.replace('T',' ')),p.site,p.tr,fmt(p.ra,6),fmt(p.dec,6),`<button data-mode="${v}" data-point="${i}">定位 #${i+1}</button>`]))});
 return `<div id="diff">${fold(`测点变更　新增 ${r.added} 点，移除 ${r.removed.length} 点`,rows.length?$table(['变化','观测 UTC','台站','短轨','赤经 °','赤纬 °','对应视图'],rows):'<p class="note">档案与原链测点一致。</p>',r.removed.length>0)}</div>`
}
function obs(){
 const a=model(),days={};for(const p of a.pts)days[date(p.t)]=(days[date(p.t)]||0)+1;
 const note=mode==='trial'?'影像补测仅用于本地试算。蓝色方块标出这些位置。':mode==='raw'?'原始导出快照。红色叉号表示后续核验中移除的测点。':!a.o.a?'档案保留观测位置，未附逐点残差的字段显示为「—」。':review().photo?'当前显示档案测点。选择「含影像试算」可查看已有独立补测。':'';
 return differences()+(note?`<p class="note">${note}</p>`:'')+`<div id="nightbar">${[['',a.pts.length],...Object.entries(days)].map(([day,n])=>`<button data-day="${day}" class="${night===day?'active':''}">${day||'全部观测'}　${n}</button>`).join('')}</div>`+
 $table(['序号','观测 UTC','台站','短轨','波段','星等','赤经 °','赤纬 °','残差 ″','测点'],a.pts.map((p,i)=>night&&night!==date(p.t)?'':tr([i+1,date(p.t)+'　'+clock(p.t),p.site,esc(p.tr),esc(p.band||'—'),fmt(p.mag,2),fmt(p.ra,6),fmt(p.dec,6),fmt(p.res,3),`<span class="${marker(p)}">${p.kind}</span>`],`tabindex="0" data-i="${i}" class="${i===index?'selected':''}"`)))+origin()+w84()
}
function w84(){
 const r=review();if(!r.w84.length)return '';
 return fold(`W84 独立测量 · ${r.w84.length} 帧，未计入 ITF 拟合`,$table(['曝光','UTC','本地标签','波段','S/N','赤经 °','赤纬 °','预报偏差 ″','样本'],r.w84.map(w=>tr([w.exposure,w.utc,w.local,w.filter,w.SNR,w.ra_deg,w.dec_deg,w.prediction_offset_as,w.xml==='multiplets'?'同夜多帧':'单帧'])))+doc([['W84/Archival-review.pdf#page=3','影像证据 PDF'],['W84/W84-review.csv','W84 CSV'],['W84/W84-multiplets-review.xml','同夜多帧 XML'],['W84/W84-singletons-review.xml','单帧 XML']]),true)
}


function sources(){
 const r=review(),m=r.mpc;
 const links=[[cur.reviewPath,'完整核验 JSON'],[dir()+'original.mpc80','原始 MPC80',true],[dir()+'record.json','原始记录 JSON']];
 if(m)links.unshift([r.review+'index.html','排序与试算报告'],[r.dossier,'独立档案'],[r.detail,'逐点核验'],[r.image,'巡天图集'],[r.review+'identity.json','逐点归属'],[r.review+'evaluation.json','试算数据'],[r.review+'analysis.mpc80','试算 MPC80',true],[r.catalog+'summary.json','逐夜回执'],r.extras&&[r.catalog+'extra.json','扩展短轨回执'],r.supplement&&[r.catalog+'续查/index.html','续查证据'],['mpc/index.html#group-'+cur.number,'提交明细'],['F51-66/index.html','66 组排名']);
 if(r.submission?.submitted)links.unshift(['mpc/index.html#group-'+cur.number,'提交记录'],[r.detail,'完整历史档案'],['W84/Archival-review.pdf#page=5','四案轨道报告'],['W84/ITF-links.json','四案短轨组合'],...r.evidence);
 return doc(links);
}
function check(){
 const r=review(),m=r.mpc,ok=v=>v==null?'—':v?'<span class="teal">已查</span>':'<span class="red">未完成</span>',near=v=>v?esc(v[0])+'　'+fmt(v[1],2)+'″':'—';
 return `<div class="chapter"><h3>档案测点 · 逐夜与逐短轨记录</h3><p class="note">${esc(r.cat||r.reason)}　${m?esc(m.obs)+' 个档案点已核对观测 ID。':''}近邻只列归档距离。「—」表示这里没有对应字段。</p>`+
 $table(['观测夜','台站','短轨','点数','SkyBoT','MPChecker','SkyBoT 近邻','MPChecker 近邻','Horizons 对象数'],r.nchecks.map(a=>tr([a.day,a.site,a.tr,a.n,ok(a.sky),ok(a.mp),near(a.skyn),near(a.mpn),a.h??'—'],`data-goto="${a.day}" data-tr="${esc(a.tr)}"`)))+`</div>${m?fold('逐点归属 · '+m.obs+' 条', $table(['短轨','观测时间','台站','观测 ID','归属'],cur.main.pts.map(p=>tr([p.tr,p.t,p.site,p.obsid,m.designation||'ITF'])))):''}`+
 fold('原始导出的核查记录 · 2026-12-12',$table(['观测夜','台站','点数','SkyBoT','MPChecker','SB-Ident','Horizons','当时状态'],cur.nights.map(a=>tr([a.day,a.site,a.n,...a.checks.map(([s,d])=>`<span title="${esc(d)}">${esc(states[s]||s)}</span>`),a.status==='pending'?'待核查':esc(states[a.status]||a.status)]))))+sources()
}
function orbit(){
 const o=model().o,r=review(),m=r.mpc;
 return (o.a!=null?`<div class="detailgrid">${[['升交点黄经 Ω',fmt(o.Omega,8)+'°'],['近日点幅角 ω',fmt(o.omega,8)+'°'],['平近点角 M₀',o.M0==null?'—':fmt(o.M0,8)+'°'],['轨道历元 JD TDB',o.epoch_jd_tdb??'—']].map(([k,v])=>`<div class="card"><small>${k}</small><div class="data mono">${v}</div></div>`).join('')}</div>`:'<p class="note">这份档案没有保存完整轨道根数。切换至「原始轨链」可查看初轨。</p>')+
 `<p class="note">${mode==='raw'?'原始导出的日心二体初轨，J2000 平黄道。':'数值取自所选版本的归档结果。未重新定轨。'}　最大残差 ${model().max==null?'—':fmt(model().max,3)+'″'}</p><div class="result"><h3>轨道关联与署名</h3><p>${m?.submitted?'MPC 已签收这批既有 ITF 短轨关联。独立影像测量未随本批报送。':m?.duplicate?'已有代号 '+esc(m.designation)+'，本批未重复提交。':r.submission?.submitted?'此组已另行提交 MPC（本人确认）。档案保留深度搜索的 ITF 关联方案及独立影像复核。':'保留原始观测的台站与短轨归属。'} 正式关联及发现权以 MPC 认定为准。</p></div>`+
 fold('原始导出时的署名记录',Object.entries({...cur.credit.roles,submitter:cur.credit.submitter}).map(([k,v])=>`<p class="note">${({linkage:'轨道链接',measurement:'独立测量',discovery:'发现署名',submitter:'提交者'})[k]||esc(k)}　${esc(v.name)} ${esc(v.reason)}</p>`).join(''))+sources()+origin()
}
function merged(){
 return (cur.merged||[]).map(z=>`<div class="result"><h3>合并记录 · 原第 ${z.number} 组</h3><p>${esc(z.explanation)}</p><p class="note">${esc(z.id)}　${esc(z.note)}</p>${doc([['links/'+z.id+'/record.json','原组 JSON'],['links/'+z.id+'/original.mpc80','原组 MPC80',true],['合并对照.csv','全部合并关系']])}</div>`+fold('查看原第 '+z.number+' 组的 '+z.pts.length+' 个测点',$table(['短轨','观测时间','台站','赤经 °','赤纬 °','原残差 ″'],z.pts.map(p=>tr([p.tr,p.t,'F51',fmt(p.ra,6),fmt(p.dec,6),fmt(p.res,3)]))))).join('')
}
function conclusion(){
 const r=review(),m=r.mpc,b=m?.ranking,a=cur.main,t=cur.trial;
 const heading=m?.duplicate?'重复 · '+m.designation:isRisk(cur)?'已提交 · 存在自动拒收风险':m?'MPC 已收件 · 等待逐组审定':r.submission?.submitted?'已提交 MPC · AI 深搜 '+r.case+' 案':'数据仍待补全 · '+r.status;
 const cols=[['原始轨链',cur],['核验档案',a],['含影像试算',t]].filter(q=>q[1]);
 const info=m?.duplicate?`<p class="red">${esc(r.timing)}</p><p class="note">12 月 13 日清晨记录仍为 ITF。北京时间 19:18:44 首次查到代号，19:19 全组 ${m.obs} 点已归入该代号。归属记录没有给出准确签收时刻。</p>${doc([[r.catalog+'WAMO.json','清晨回执'],[r.catalog+'扩搜/WAMO.json','扩搜回执'],[r.review+'identity.json','代号与归属'],['mpc/index.html#group-'+cur.number,'批次对照']])}`:
 m?`<p class="note">北京时间 ${m.received}　·　整批 64 组　·　${m.link}　·　${m.trksubs.length} 条短轨 / ${m.obs} 个既有观测点</p><p class="note">${isRisk(cur)?'风险原因':'提交前记录'}　${esc(m.gate)}。${isRisk(cur)?'这是提交前的预筛提示。最新状态见上方记录。':''}${r.photo?'另有 '+r.photo+' 个独立影像补测点，仅用于本地试算。':''}</p>${doc([['mpc/index.html#group-'+cur.number,'该组提交明细'],['mpc/receipt.json','整批收件回执'],['mpc/wamo-status.json','提交后归属记录'],['mpc/links.json','短轨清单']])}`:
 r.submission?.submitted?'<p class="note">已由本人确认另行提交。现有 64 组的整批回执未涵盖这四案。四案共 27 条 ITF 短轨、93 个既有位置，W84 测量另列复核。</p>':'';
 let para=[r.reason,r.history_note,r.supp_title,r.identity_summary].filter((v,i,arr)=>v&&v!==r.decision&&arr.indexOf(v)===i);
 if(m?.duplicate)para=para.filter(v=>!v.includes('未见代号'));
 return liveResult(cur)+`<div class="result"><h3>${cur.group==='submitted'?'原始提交记录 · ':''}${esc(heading)}</h3><p>${esc(r.decision)}</p>${info}</div>`+merged()+
 (para.length?`<div class="chapter"><h3>${m?'提交前的核验记录':'补充依据'}</h3>${para.map(v=>`<p class="note">${esc(v)}</p>`).join('')}</div>`:'')+
 `<div class="chapter"><h3>测点与拟合版本</h3><p class="note">与原轨链相比，核验档案新增 ${r.added} 点，移除 ${r.removed.length} 点。${r.photo?'另有 '+r.photo+' 个影像测点，仅计入对照试算。':''}</p>`+
 $table(['记录','观测夜','测点','弧长 d','RMS ″','最大残差 ″'],cols.map(([name,j])=>tr([name,j.n,j.pts.length,fmt(j.arc,2),fmt(j.rms,3),fmt(j.max,3)])),'left')+'</div>'+
 (b?`<div class="chapter"><h3>${m.duplicate?'原有试算记录':b.grade+' 档 · 复核排序第 '+b.rank+' 名'}</h3><p class="note">${b.seasons} 个观测季　·　${b.sites.join(' / ')}　·　待查历史代号 ${b.pending} 个</p>${$table(['留出检验','收敛 / 总数','最大回推偏差 ″'],[tr(['整夜',b.nightOK+' / '+b.nightN,fmt(b.nn,3)]),tr(['整季',b.seasonOK+' / '+b.seasonN,fmt(b.sn,3)])],'left')}</div>`:'')+
 w84()+`<div class="chapter"><h3>依据与原始记录</h3>${!m&&r.cat?'<p class="note">查重记录　'+esc(r.cat)+(r.known?'　·　'+(r.status==='已知匹配'?'候选关联':'近邻或对照')+'　'+esc(r.known):'')+'</p>':''}${sources()}</div>`+`<p class="footnote">${cur.group==='pending'?'影像栏仅列已保存的下载地址。':''}本页汇总已有核验，目录未匹配或批次签收均不能确认发现权。</p>`
}
let pixels=null;
const layerCatalog={"history-evidence/previews/W84-510261.png":[260,260,null,null,3],"history-evidence/previews/W84-510262.png":[260,260,null,null,3],"history-evidence/previews/W84-1222127.png":[260,260,null,null,3],"history-evidence/previews/01-DhU75d.png":[448,448,null,null,null],"history-evidence/previews/01-P10IB5K.png":[448,448,null,null,null],"history-evidence/previews/01-P10IEdd.png":[448,448,null,null,null],"history-evidence/previews/01-P10IJx6.png":[448,448,null,null,null],"history-evidence/previews/01-P10J3Dh.png":[448,448,null,null,null],"history-evidence/previews/01-P11cIxd.png":[448,448,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-2207fa8a6f082580a0105ec7/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-57ca95d0dc9a81afb991ad34/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-2273655ede490563d8a1a10f/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-d5c87dcc74ac5b28c0cb8150/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-bb5f886b7f3da2b48925d739/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-bd2912f601a5df31e37f6686/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-d2c086ac13f14c5755918774/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-13a7ceaed07af28952880956/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-66dc44db27df904ce8c86131/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-d796b5288515672dd70cbd93/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-59fdc29b801de85079bf0f8a/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-0cb824829fa971c74a73b2d2/stack.png":[256,256,null,null,null],"links/lnk-f8a951ac0a1c6cd12977/e-02ca2ed3af5977bfdc1cc578/stack.png":[256,256,null,null,null],"history-evidence/previews/W84-392838.png":[260,260,null,null,3],"history-evidence/previews/W84-392843.png":[260,260,null,null,3],"history-evidence/previews/W84-695018.png":[260,260,null,null,3],"history-evidence/03-Checks/F-19/review-ps2010-11.png":[336,112,"左为单次曝光，中为同帧点源滤波，右为静态参考。",null,null],"history-evidence/03-Checks/F-19/review-ps2010-12.png":[336,112,"左为单次曝光，中为同帧点源滤波，右为静态参考。",null,null],"history-evidence/03-Checks/F-19/review-ps2010-13.png":[336,112,"左为单次曝光，中为同帧点源滤波，右为静态参考。",null,null],"history-evidence/03-Checks/F-19/review-ps2010-14.png":[336,112,"左为单次曝光，中为同帧点源滤波，右为静态参考。",null,null],"history-evidence/previews/19-P10Egcj.png":[256,256,null,null,null],"history-evidence/previews/19-P10EszY.png":[256,256,null,null,null],"history-evidence/previews/19-P10Exzz.png":[256,256,null,null,null],"history-evidence/previews/19-P10ETHF.png":[256,256,null,null,null],"history-evidence/previews/19-P2227yV.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-e30df23d41b6211cc7ac9716/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-3c55a9f358144b5e60bca5e8/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-0125edf09ed762b9b612e344/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-d77c372e7417c78f407e7506/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-f5b5321c8695203bced2eae9/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-22daf8665cabbe70513b1d57/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-3c650e430d09ff816cc64225/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-27b9e84a871dd79b718a9631/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-6e34de17c5ffb5d29a4134e2/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-8e7b554ffe0c09d308189417/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-62a93847743aef6cbe108fea/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-453a612ad03fdbacbcbda90f/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-887fc88f3524ecbfc5133726/stack.png":[256,256,null,null,null],"links/lnk-831148d43e115aa757a0/e-78f9500dd2df94ea0dc9d74a/stack.png":[256,256,null,null,null],"history-evidence/previews/W84-232397.png":[260,260,null,null,3],"history-evidence/previews/W84-232398.png":[260,260,null,null,3],"history-evidence/previews/W84-649504.png":[260,260,null,null,3],"history-evidence/previews/W84-649828.png":[260,260,null,null,3],"history-evidence/previews/08-P10sEiH.png":[448,448,null,null,null],"history-evidence/previews/08-P10AX4A.png":[448,448,null,null,null],"history-evidence/previews/08-P10Bdxb.png":[448,448,null,null,null],"history-evidence/previews/08-P10I2os.png":[448,448,null,null,null],"history-evidence/previews/08-P10IAki.png":[448,448,null,null,null],"history-evidence/previews/08-P10IIDS.png":[448,448,null,null,null],"history-evidence/previews/08-IUa2508.png":[448,448,null,null,null],"history-evidence/previews/08-P11Fcyi.png":[448,448,null,null,null],"history-evidence/previews/08-P11Fsy4.png":[448,448,null,null,null],"history-evidence/previews/W84-802267.png":[260,260,null,null,3],"history-evidence/previews/W84-802268.png":[260,260,null,null,3],"history-evidence/previews/10-TDAE419.png":[448,448,null,null,null],"history-evidence/previews/10-P10EPhr.png":[448,448,null,null,null],"history-evidence/previews/10-P10EOzs.png":[448,448,null,null,null],"history-evidence/previews/10-P10EVBc.png":[448,448,null,null,null],"history-evidence/previews/10-P10KQ2T.png":[448,448,null,null,null],"history-evidence/previews/10-P10LkZu.png":[448,448,null,null,null],"history-evidence/previews/10-C29VZA2.png":[448,448,null,null,null],"history-evidence/previews/10-P11gRkd.png":[448,448,null,null,null],"history-evidence/previews/10-P22gvY1.png":[448,448,null,null,null],"history-evidence/previews/10-P22i1PH.png":[448,448,null,null,null],"F51-66/cases/023/补图/862280.png":[480,240,null,"F51-66/cases/023/补图/862280_ref.fits.gz",null],"F51-66/cases/023/补图/885340.png":[480,240,null,"F51-66/cases/023/补图/885340_ref.fits.gz",null],"F51-66/cases/028/补图/974363.png":[480,240,null,"F51-66/cases/028/补图/974363_ref.fits.gz",null],"F51-66/cases/028/补图/977790.png":[480,240,null,"F51-66/cases/028/补图/977790_ref.fits.gz",null],"F51-66/cases/028/补图/20210318/977802.png":[480,240,null,"F51-66/cases/028/补图/20210318/977802_ref.fits.gz",null],"F51-66/cases/028/补图/20210318/977805.png":[480,240,null,"F51-66/cases/028/补图/20210318/977805_ref.fits.gz",null],"F51-66/cases/028/补图/980869.png":[480,240,null,"F51-66/cases/028/补图/980869_ref.fits.gz",null],"F51-66/cases/028/补图/20210318/982346.png":[480,240,null,"F51-66/cases/028/补图/20210318/982346_ref.fits.gz",null],"F51-66/cases/028/补图/987841.png":[480,240,null,"F51-66/cases/028/补图/987841_ref.fits.gz",null],"F51-66/cases/028/补图/987848.png":[480,240,null,"F51-66/cases/028/补图/987848_ref.fits.gz",null],"F51-66/cases/028/补图/991421.png":[480,240,null,"F51-66/cases/028/补图/991421_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1377762.png":[480,240,null,"F51-66/cases/028/补图/20250301/1377762_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1377770.png":[480,240,null,"F51-66/cases/028/补图/20250301/1377770_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1377778.png":[480,240,null,"F51-66/cases/028/补图/20250301/1377778_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1381400.png":[480,240,null,"F51-66/cases/028/补图/20250301/1381400_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1381408.png":[480,240,null,"F51-66/cases/028/补图/20250301/1381408_ref.fits.gz",null],"F51-66/cases/028/补图/20250301/1381416.png":[480,240,null,"F51-66/cases/028/补图/20250301/1381416_ref.fits.gz",null],"F51-66/cases/031/补图/670274.png":[480,240,null,"F51-66/cases/031/补图/670274_ref.fits.gz",null],"F51-66/cases/031/补图/670275.png":[480,240,null,"F51-66/cases/031/补图/670275_ref.fits.gz",null],"F51-66/cases/034/补图/682023.png":[480,240,null,"F51-66/cases/034/补图/682023_ref.fits.gz",null],"F51-66/cases/034/补图/682038.png":[480,240,null,"F51-66/cases/034/补图/682038_ref.fits.gz",null],"F51-66/cases/034/补图/682039.png":[480,240,null,"F51-66/cases/034/补图/682039_ref.fits.gz",null],"F51-66/cases/034/补图/682040.png":[480,240,null,"F51-66/cases/034/补图/682040_ref.fits.gz",null],"F51-66/cases/034/补图/686050.png":[480,240,null,"F51-66/cases/034/补图/686050_ref.fits.gz",null],"F51-66/cases/034/补图/690815.png":[480,240,null,"F51-66/cases/034/补图/690815_ref.fits.gz",null],"F51-66/cases/037/补图/1188915.png":[480,240,null,"F51-66/cases/037/补图/1188915_ref.fits.gz",null],"F51-66/cases/037/补图/1196656.png":[480,240,null,"F51-66/cases/037/补图/1196656_ref.fits.gz",null],"F51-66/cases/037/补图/1202405.png":[480,240,null,"F51-66/cases/037/补图/1202405_ref.fits.gz",null],"F51-66/cases/037/补图/1208258.png":[480,240,null,"F51-66/cases/037/补图/1208258_ref.fits.gz",null],"F51-66/cases/037/补图/1226892.png":[480,240,null,"F51-66/cases/037/补图/1226892_ref.fits.gz",null],"F51-66/cases/040/补图/564011.png":[480,240,null,"F51-66/cases/040/补图/564011_ref.fits.gz",null],"F51-66/cases/040/补图/564012.png":[480,240,null,"F51-66/cases/040/补图/564012_ref.fits.gz",null],"F51-66/cases/040/补图/589302.png":[480,240,null,"F51-66/cases/040/补图/589302_ref.fits.gz",null],"F51-66/cases/040/补图/589303.png":[480,240,null,"F51-66/cases/040/补图/589303_ref.fits.gz",null],"F51-66/cases/040/查重/独立核验/599763.png":[480,240,null,"F51-66/cases/040/查重/独立核验/599763_ref.fits.gz",null],"F51-66/cases/040/查重/独立核验/599764.png":[480,240,null,"F51-66/cases/040/查重/独立核验/599764_ref.fits.gz",null],"F51-66/cases/042/补图/ZTF/20180806338241.png":[480,240,null,null,null],"F51-66/cases/042/补图/ZTF/20220902326748.png":[480,240,null,null,null],"F51-66/cases/042/补图/ZTF/20220902338785.png":[480,240,null,null,null],"F51-66/cases/056/补图/1026180.png":[480,240,null,"F51-66/cases/056/补图/1026180_ref.fits.gz",null],"F51-66/cases/056/补图/1027050.png":[480,240,null,"F51-66/cases/056/补图/1027050_ref.fits.gz",null],"F51-66/cases/060/补图/1017181.png":[480,240,null,"F51-66/cases/060/补图/1017181_ref.fits.gz",null],"F51-66/cases/060/补图/1018956.png":[480,240,null,"F51-66/cases/060/补图/1018956_ref.fits.gz",null],"F51-66/cases/060/补图/1019011.png":[480,240,null,"F51-66/cases/060/补图/1019011_ref.fits.gz",null],"F51-66/cases/063/查重/补充验证/增加曝光/563511.png":[480,240,null,"F51-66/cases/063/查重/补充验证/增加曝光/563511_ref.fits.gz",null],"F51-66/cases/063/补图/857738.png":[480,240,null,"F51-66/cases/063/补图/857738_ref.fits.gz",null],"F51-66/cases/069/补图/695071.png":[480,240,null,"F51-66/cases/069/补图/695071_ref.fits.gz",null],"F51-66/cases/072/补图/952457.png":[480,240,null,"F51-66/cases/072/补图/952457_ref.fits.gz",null],"F51-66/cases/074/补图/977063.png":[480,240,null,"F51-66/cases/074/补图/977063_ref.fits.gz",null],"F51-66/cases/074/补图/977064.png":[480,240,null,"F51-66/cases/074/补图/977064_ref.fits.gz",null],"F51-66/cases/076/补图/1027040.png":[480,240,null,"F51-66/cases/076/补图/1027040_ref.fits.gz",null],"F51-66/cases/079/补图/曝光补查/215812.png":[480,240,null,"F51-66/cases/079/补图/曝光补查/215812_ref.fits.gz",null],"F51-66/cases/079/补图/215813.png":[480,240,null,"F51-66/cases/079/补图/215813_ref.fits.gz",null],"F51-66/cases/079/补图/215814.png":[480,240,null,"F51-66/cases/079/补图/215814_ref.fits.gz",null],"F51-66/cases/079/补图/215815.png":[480,240,null,"F51-66/cases/079/补图/215815_ref.fits.gz",null],"F51-66/cases/079/补图/1017171.png":[480,240,null,"F51-66/cases/079/补图/1017171_ref.fits.gz",null],"F51-66/cases/082/补图/ZTF/20210716397477.png":[480,240,null,null,null],"F51-66/cases/082/补图/ZTF/20210716439676.png":[480,240,null,null,null],"F51-66/cases/082/补图/ZTF/20210731352546.png":[480,240,null,null,null],"F51-66/cases/082/补图/ZTF/20210731355475.png":[480,240,null,null,null],"F51-66/cases/082/补图/1026985.png":[480,240,null,"F51-66/cases/082/补图/1026985_ref.fits.gz",null],"F51-66/cases/092/补图/996446.png":[480,240,null,"F51-66/cases/092/补图/996446_ref.fits.gz",null],"F51-66/cases/092/补图/996447.png":[480,240,null,"F51-66/cases/092/补图/996447_ref.fits.gz",null],"F51-66/cases/092/补图/996448.png":[480,240,null,"F51-66/cases/092/补图/996448_ref.fits.gz",null],"F51-66/cases/100/补图/901393.png":[480,240,null,"F51-66/cases/100/补图/901393_ref.fits.gz",null],"F51-66/cases/104/补图/996359.png":[480,240,null,"F51-66/cases/104/补图/996359_ref.fits.gz",null],"F51-66/cases/104/补图/996360.png":[480,240,null,"F51-66/cases/104/补图/996360_ref.fits.gz",null],"F51-66/cases/104/补图/997452.png":[480,240,null,"F51-66/cases/104/补图/997452_ref.fits.gz",null],"F51-66/cases/104/补图/ZTF/20210531357176.png":[480,240,null,null,null],"F51-66/cases/105/补图/1025787.png":[480,240,null,"F51-66/cases/105/补图/1025787_ref.fits.gz",null],"F51-66/cases/108/补图/1025785.png":[480,240,null,"F51-66/cases/108/补图/1025785_ref.fits.gz",null],"F51-66/cases/114/补图/604782.png":[480,240,null,"F51-66/cases/114/补图/604782_ref.fits.gz",null],"F51-66/cases/114/补图/630908.png":[480,240,null,"F51-66/cases/114/补图/630908_ref.fits.gz",null],"F51-66/cases/129/查重/补充验证/1335886.png":[480,240,null,"F51-66/cases/129/查重/补充验证/1335886_ref.fits.gz",null],"F51-66/cases/136/补图/857347.png":[480,240,null,"F51-66/cases/136/补图/857347_ref.fits.gz",null],"F51-66/cases/136/补图/873524.png":[480,240,null,"F51-66/cases/136/补图/873524_ref.fits.gz",null],"F51-66/cases/162/补图/1020354.png":[480,240,null,"F51-66/cases/162/补图/1020354_ref.fits.gz",null],"F51-66/cases/194/影像/对照/2010_1.png":[504,336,"标记为 36 点轨道预报位置。",null,null],"F51-66/cases/194/影像/对照/2010_2.png":[504,336,"标记为 36 点轨道预报位置。",null,null],"F51-66/cases/194/影像/对照/2014_1.png":[504,336,"标记为 36 点轨道预报位置。",null,null],"F51-66/cases/194/影像/原夜/preview/271139850300004645_warp_field.png":[536,536,null,null,null],"F51-66/cases/194/影像/对照/2014_2.png":[504,336,"标记为 36 点轨道预报位置。",null,null],"F51-66/cases/194/影像/原夜/preview/271141101300003917_warp_field.png":[536,536,null,null,null],"F51-66/cases/194/影像/原夜/preview/271543440420002491_warp_field.png":[536,536,null,null,null],"F51-66/cases/194/影像/追踪/PS1/126543296100002135.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/126543296100002135_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/126544484100002076.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/126544484100002076_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/126638849020005853.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/126638849020005853_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/126640952100003711.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/126640952100003711_ref.fits",null],"F51-66/cases/194/影像/追踪/DECam/185173.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/185173_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/DECam/185174.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/185174_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/PS1/271037728100001470.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/271037728100001470_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/271038999100003029.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/271038999100003029_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/271142355300005906.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/271142355300005906_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/271544723430002806.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/271544723430002806_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/271545980430003870.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/271545980430003870_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/272539954720005886.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/272539954720005886_ref.fits",null],"F51-66/cases/194/影像/追踪/PS1/272542471720007359.png":[606,300,null,"F51-66/cases/194/影像/追踪/PS1/272542471720007359_ref.fits",null],"F51-66/cases/194/影像/追踪/DECam/622672.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/622672_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/DECam/622673.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/622673_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/DECam/965718.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/965718_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/DECam/971338.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/971338_ref.fits.gz",null],"F51-66/cases/194/影像/追踪/DECam/1251763.png":[606,300,null,"F51-66/cases/194/影像/追踪/DECam/1251763_ref.fits",null],"F51-66/cases/194/补图/ZTF/20260619209201.png":[480,240,null,null,null],"F51-66/cases/194/补图/ZTF/20260619272361.png":[480,240,null,null,null],"F51-66/cases/194/补图/ZTF/20260619294931.png":[480,240,null,null,null],"F51-66/cases/194/补图/ZTF/20260620271586.png":[480,240,null,null,null],"F51-66/cases/194/补图/ZTF/20260620334641.png":[480,240,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2010-06-16.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/271139850300004645_stack_field.png":[536,536,null,null,null],"F51-66/cases/194/影像/原夜/preview/271543440420002491_stack_field.png":[536,536,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-06-24.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2014-07-02.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-06-05.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2018-07-04.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-20.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2022-06-28.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-19.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-06-20.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06-g.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06-i.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06-r.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06-y.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06-z.png":[720,720,null,null,null],"F51-66/cases/194/影像/原夜/preview/2026-07-06.png":[720,720,"r 波段静态底图。原版标注与数据表见原图。",null,null],"F51-66/cases/210/补图/899346.png":[480,240,null,"F51-66/cases/210/补图/899346_ref.fits.gz",null],"F51-66/cases/210/查重/补充验证/增加曝光/1297902.png":[480,240,null,"F51-66/cases/210/查重/补充验证/增加曝光/1297902_ref.fits.gz",null],"F51-66/cases/210/查重/补充验证/增加曝光/1298255.png":[480,240,null,"F51-66/cases/210/查重/补充验证/增加曝光/1298255_ref.fits.gz",null],"F51-66/cases/210/查重/补充验证/增加曝光/1298256.png":[480,240,null,"F51-66/cases/210/查重/补充验证/增加曝光/1298256_ref.fits.gz",null],"F51-66/cases/213/补图/899354.png":[480,240,null,"F51-66/cases/213/补图/899354_ref.fits.gz",null],"F51-66/cases/231/查重/补充验证/692821.png":[480,240,null,"F51-66/cases/231/查重/补充验证/692821_ref.fits.gz",null],"F51-66/cases/231/查重/补充验证/692822.png":[480,240,null,"F51-66/cases/231/查重/补充验证/692822_ref.fits.gz",null],"F51-66/cases/231/查重/补充验证/692823.png":[480,240,null,"F51-66/cases/231/查重/补充验证/692823_ref.fits.gz",null],"F51-66/cases/231/补图/695362.png":[480,240,null,"F51-66/cases/231/补图/695362_ref.fits.gz",null],"F51-66/cases/231/查重/补充验证/preferred/supp/1026171.png":[480,240,null,"F51-66/cases/231/查重/补充验证/preferred/supp/1026171_ref.fits.gz",null],"F51-66/cases/231/查重/补充验证/preferred/supp/1026596.png":[480,240,null,"F51-66/cases/231/查重/补充验证/preferred/supp/1026596_ref.fits.gz",null],"F51-66/cases/235/补图/700986.png":[480,240,null,"F51-66/cases/235/补图/700986_ref.fits.gz",null],"F51-66/cases/235/补图/709496.png":[480,240,null,"F51-66/cases/235/补图/709496_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/857445.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/857445_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/predict13/857445.png":[480,240,null,"F51-66/cases/256/查重/复测补图/predict13/857445_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858189.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858189_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858190.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858190_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858194.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858194_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858315.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858315_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/predict13/858315.png":[480,240,null,"F51-66/cases/256/查重/复测补图/predict13/858315_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858319.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858319_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/predict13/858319.png":[480,240,null,"F51-66/cases/256/查重/复测补图/predict13/858319_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858320.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858320_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/predict13/858320.png":[480,240,null,"F51-66/cases/256/查重/复测补图/predict13/858320_ref.fits.gz",null],"F51-66/cases/256/查重/复测补图/corrected/858621.png":[480,240,null,"F51-66/cases/256/查重/复测补图/corrected/858621_ref.fits.gz",null],"F51-66/cases/269/补图/860438.png":[480,240,null,"F51-66/cases/269/补图/860438_ref.fits.gz",null],"F51-66/cases/269/补图/860442.png":[480,240,null,"F51-66/cases/269/补图/860442_ref.fits.gz",null],"F51-66/cases/269/补图/860946.png":[480,240,null,"F51-66/cases/269/补图/860946_ref.fits.gz",null],"F51-66/cases/269/补图/ZTF/20190603270544.png":[480,240,null,null,null],"F51-66/cases/269/补图/ZTF/20190603270995.png":[480,240,null,null,null],"F51-66/cases/269/补图/ZTF/20190603293183.png":[480,240,null,null,null],"F51-66/cases/269/补图/ZTF/20190603293819.png":[480,240,null,null,null],"F51-66/cases/269/补图/863493.png":[480,240,null,"F51-66/cases/269/补图/863493_ref.fits.gz",null],"F51-66/cases/296/补图/682109.png":[480,240,null,"F51-66/cases/296/补图/682109_ref.fits.gz",null],"F51-66/cases/296/补图/682111.png":[480,240,null,"F51-66/cases/296/补图/682111_ref.fits.gz",null],"F51-66/cases/365/补图/802312.png":[480,240,null,"F51-66/cases/365/补图/802312_ref.fits.gz",null],"F51-66/cases/365/补图/802313.png":[480,240,null,"F51-66/cases/365/补图/802313_ref.fits.gz",null],"F51-66/cases/365/补图/807069.png":[480,240,null,"F51-66/cases/365/补图/807069_ref.fits.gz",null],"F51-66/cases/365/补图/ZTF/20190103423646.png":[480,240,null,null,null],"F51-66/cases/365/补图/ZTF/20190103452546.png":[480,240,null,null,null],"F51-66/cases/377/补图/763250.png":[480,240,null,"F51-66/cases/377/补图/763250_ref.fits.gz",null],"F51-66/cases/377/补图/763251.png":[480,240,null,"F51-66/cases/377/补图/763251_ref.fits.gz",null],"F51-66/cases/377/补图/764560.png":[480,240,null,"F51-66/cases/377/补图/764560_ref.fits.gz",null],"F51-66/cases/387/补图/974398.png":[480,240,null,"F51-66/cases/387/补图/974398_ref.fits.gz",null],"F51-66/cases/387/补图/976173.png":[480,240,null,"F51-66/cases/387/补图/976173_ref.fits.gz",null],"F51-66/cases/387/补图/980879.png":[480,240,null,"F51-66/cases/387/补图/980879_ref.fits.gz",null],"F51-66/cases/387/补图/ZTF/20210410377859.png":[480,240,null,null,null],"F51-66/cases/387/补图/ZTF/20210418272002.png":[480,240,null,null,null],"F51-66/cases/387/补图/ZTF/20210418333495.png":[480,240,null,null,null],"F51-66/cases/418/补图/860447.png":[480,240,null,"F51-66/cases/418/补图/860447_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/512271.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/512271_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2016/512272.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2016/512272_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2016/522048.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2016/522048_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651908.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651908_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651909.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651909_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651910.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651910_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651911.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2017/651911_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2018/781359.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2018/781359_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2018/781360.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2018/781360_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/782818.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/782818_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/784296.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/784296_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2018/789681.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2018/789681_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/797522.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/797522_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/797523.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/797523_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2020/925226.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2020/925226_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/926804.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/926804_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/929811.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/929811_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1119973.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1119973_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1119979.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1119979_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131334.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131334_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131335.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131335_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131336.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131336_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131337.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2022/1131337_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/1371961.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/1371961_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/1371973.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/1371973_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/evidence/1373054.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/evidence/1373054_ref.fits.gz",null],"F51-66/cases/454/查重/续查/补测/454/photometry/2025/1373066.png":[480,240,null,"F51-66/cases/454/查重/续查/补测/454/photometry/2025/1373066_ref.fits.gz",null],"F51-66/cases/454/补图/ZTF/20260808351678.png":[480,240,null,null,null],"F51-66/cases/454/补图/ZTF/20260808399468.png":[480,240,null,null,null],"F51-66/cases/454/补图/ZTF/20260812317685.png":[480,240,null,null,null],"F51-66/cases/454/补图/ZTF/20260812348854.png":[480,240,null,null,null],"F51-66/cases/454/补图/ZTF/20260812377812.png":[480,240,null,null,null],"F51-66/cases/457/查重/续查/补测/457/deep_frames/808333.png":[480,240,null,"F51-66/cases/457/查重/续查/补测/457/deep_frames/808333_ref.fits.gz",null],"F51-66/cases/457/查重/续查/补测/457/deep_frames/828792.png":[480,240,null,"F51-66/cases/457/查重/续查/补测/457/deep_frames/828792_ref.fits.gz",null],"F51-66/cases/457/查重/续查/补测/457/deep_frames/828793.png":[480,240,null,"F51-66/cases/457/查重/续查/补测/457/deep_frames/828793_ref.fits.gz",null],"F51-66/cases/457/查重/续查/补测/457/deep_frames/829436.png":[480,240,null,"F51-66/cases/457/查重/续查/补测/457/deep_frames/829436_ref.fits.gz",null],"F51-66/cases/459/补图/807068.png":[480,240,null,"F51-66/cases/459/补图/807068_ref.fits.gz",null],"F51-66/cases/459/补图/829674.png":[480,240,null,"F51-66/cases/459/补图/829674_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/move-573929-573930.png":[912,343,null,"F51-66/cases/481/查重/续查/测光/DECam/573929_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/move-574294-574336.png":[912,343,null,"F51-66/cases/481/查重/续查/测光/DECam/574294_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/move-586292-586293.png":[912,343,null,"F51-66/cases/481/查重/续查/测光/DECam/586292_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/573929.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/573929_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/573930.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/573930_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/574294.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/574294_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/574336.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/574336_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/576591.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/576591_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/583817.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/583817_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/583818.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/583818_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/583819.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/583819_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/586292.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/586292_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/586293.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/586293_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/591863.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/591863_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/820234.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/820234_ref.fits.gz",null],"F51-66/cases/481/补图/ZTF/20200617272512.png":[480,240,null,null,null],"F51-66/cases/481/补图/ZTF/20200617295498.png":[480,240,null,null,null],"F51-66/cases/481/查重/续查/测光/DECam/1139949.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/1139949_ref.fits",null],"F51-66/cases/481/查重/续查/测光/DECam/1285423.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/1285423_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/1368350.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/1368350_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/1368356.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/1368356_ref.fits.gz",null],"F51-66/cases/481/查重/续查/测光/DECam/1378164.png":[606,300,null,"F51-66/cases/481/查重/续查/测光/DECam/1378164_ref.fits.gz",null],"F51-66/cases/483/补图/ZTF/20200617272512.png":[480,240,null,null,null],"F51-66/cases/483/补图/ZTF/20200617295498.png":[480,240,null,null,null],"F51-66/cases/493/查重/续查/额外影像/move-360860-360867.png":[912,343,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/move-361059-361061.png":[912,343,null,"F51-66/cases/493/查重/续查/额外影像/DECam/361059_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/night_pair.png":[1218,478,null,null,null],"F51-66/cases/493/查重/续查/额外影像/DECam/360860.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360861.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360862.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360864.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360865.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360866.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/360867.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/360860_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/361059.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/361059_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/361060.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/361059_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/361061.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/361059_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/DECam/955242.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/DECam/955242_ref.fits.gz",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1083370_0p2632.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2022-02-24_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1083371_0p2632.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2022-02-24_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1083372_0p2632.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2022-02-24_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1286314_0p2632.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-03_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1286314_1p6088.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-03_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1287120_1p6088.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-06_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1287120_m0p94.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-06_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1287121_1p6088.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-06_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/1287121_m0p94.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2024-04-06_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/863597_m0p94.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2019-06-08_ref.fits",null],"F51-66/cases/493/查重/续查/额外影像/crossprofiles/863610_m0p94.png":[606,300,null,"F51-66/cases/493/查重/续查/额外影像/crossprofiles/2019-06-08_ref.fits",null],"F51-66/cases/498/查重/续查/测光/2012-02-16_187258456400000983_187258521270000913.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/PS1/187258456400000983_ref.fits",null],"F51-66/cases/498/查重/续查/测光/2013-07-01_237345876240012366_237346927240011154.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/PS1/237345876240012366_ref.fits",null],"F51-66/cases/498/查重/续查/测光/2016-01-11_510177_510178.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/DECam/510177_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/2018-09-05_769057_769060.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/DECam/769057_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/2026-02-19_1457898_1457899.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/DECam/1457898_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/2026-02-22_1458664_1458666.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/DECam/1458664_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/2026-03-15_1463212_1463213.png":[912,343,null,"F51-66/cases/498/查重/续查/测光/DECam/1463212_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/PS1/187258456400000983.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/187258456400000983_ref.fits",null],"F51-66/cases/498/查重/续查/测光/PS1/187258521270000913.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/187258521270000913_ref.fits",null],"F51-66/cases/498/查重/续查/测光/PS1/237345876240012366.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/237345876240012366_ref.fits",null],"F51-66/cases/498/查重/续查/测光/PS1/237346927240011154.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/237346927240011154_ref.fits",null],"F51-66/cases/498/查重/续查/测光/PS1/238440912110008769.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/238440912110008769_ref.fits",null],"F51-66/cases/498/查重/续查/测光/PS1/239040248530022930.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/PS1/239040248530022930_ref.fits",null],"F51-66/cases/498/查重/续查/测光/DECam/510177.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/510177_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/510178.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/510178_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/523397.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/523397_ref.fits",null],"F51-66/cases/498/查重/续查/测光/DECam/649451.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/649451_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/line24/649451.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/line24/649451_ref.fits.gz",null],"F51-66/cases/498/查重/续查/补测/498/supp/649451.png":[480,240,null,"F51-66/cases/498/查重/续查/补测/498/supp/649451_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/769057.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/769057_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/line24/769057.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/line24/769057_ref.fits.gz",null],"F51-66/cases/498/查重/续查/补测/498/supp/769057.png":[480,240,null,"F51-66/cases/498/查重/续查/补测/498/supp/769057_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/769060.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/769060_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/line24/970394.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/line24/970394_ref.fits.gz",null],"F51-66/cases/498/查重/续查/补测/498/supp/970394.png":[480,240,null,"F51-66/cases/498/查重/续查/补测/498/supp/970394_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1457147.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1457147_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1457898.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1457898_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1457899.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1457899_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1458227.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1458227_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1458664.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1458664_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1458666.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1458666_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1459016.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1459016_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1463212.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1463212_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1463213.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1463213_ref.fits.gz",null],"F51-66/cases/498/查重/续查/测光/DECam/1464750.png":[606,300,null,"F51-66/cases/498/查重/续查/测光/DECam/1464750_ref.fits.gz",null],"F51-66/cases/510/查重/续查/补测/510/P10hYaM/supp/421483.png":[480,240,null,"F51-66/cases/510/查重/续查/补测/510/P10hYaM/supp/421483_ref.fits.gz",null],"F51-66/cases/511/补图/857398.png":[480,240,null,"F51-66/cases/511/补图/857398_ref.fits.gz",null],"F51-66/cases/511/补图/860444.png":[480,240,null,"F51-66/cases/511/补图/860444_ref.fits.gz",null],"F51-66/cases/512/补图/860443.png":[480,240,null,"F51-66/cases/512/补图/860443_ref.fits.gz",null],"F51-66/cases/512/补图/860444.png":[480,240,null,"F51-66/cases/512/补图/860444_ref.fits.gz",null],"F51-66/cases/512/补图/860945.png":[480,240,null,"F51-66/cases/512/补图/860945_ref.fits.gz",null],"F51-66/cases/512/补图/863494.png":[480,240,null,"F51-66/cases/512/补图/863494_ref.fits.gz",null],"F51-66/cases/522/查重/续查/补测/522/supp/1500806.png":[480,240,null,"F51-66/cases/522/查重/续查/补测/522/supp/1500806_ref.fits.gz",null],"F51-66/cases/522/查重/续查/补测/522/supp/1500807.png":[480,240,null,"F51-66/cases/522/查重/续查/补测/522/supp/1500807_ref.fits.gz",null],"F51-66/cases/522/查重/续查/补测/522/supp/1500808.png":[480,240,null,"F51-66/cases/522/查重/续查/补测/522/supp/1500808_ref.fits.gz",null],"F51-66/cases/532/查重/续查/补测/532/evidence/746624.png":[480,240,null,"F51-66/cases/532/查重/续查/补测/532/evidence/746624_ref.fits.gz",null],"F51-66/cases/532/查重/续查/补测/532/evidence/861916.png":[480,240,null,"F51-66/cases/532/查重/续查/补测/532/evidence/861916_ref.fits.gz",null],"F51-66/cases/532/查重/续查/补测/532/evidence/862317.png":[480,240,null,"F51-66/cases/532/查重/续查/补测/532/evidence/862317_ref.fits.gz",null],"F51-66/cases/532/查重/续查/补测/532/evidence/884038.png":[480,240,null,"F51-66/cases/532/查重/续查/补测/532/evidence/884038_ref.fits.gz",null],"F51-66/cases/534/查重/续查/星场/303524.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/303528.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/303532.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/303536.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/303540.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/304861.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/304865.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/304869.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/304873.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/534/查重/续查/星场/304877.png":[300,180,"标记为 25 点轨道预报位置。",null,null],"F51-66/cases/548/补图/857370.png":[480,240,null,"F51-66/cases/548/补图/857370_ref.fits.gz",null],"F51-66/cases/561/补图/857862.png":[480,240,null,"F51-66/cases/561/补图/857862_ref.fits.gz",null],"F51-66/cases/561/补图/860438.png":[480,240,null,"F51-66/cases/561/补图/860438_ref.fits.gz",null],"F51-66/cases/561/补图/863485.png":[480,240,null,"F51-66/cases/561/补图/863485_ref.fits.gz",null],"F51-66/cases/561/补图/863493.png":[480,240,null,"F51-66/cases/561/补图/863493_ref.fits.gz",null]}, layerFiles=new Map(), markState=new Map(), pendingSheets=new Set();
function markKey(v){return v.frame!=null?cur.number+'.f.'+v.frame:v.src}
function isShown(key){return markState.get(key)??true}
function markSwitch(key,title) {
 return `<label class="markSwitch" title="显示或隐藏此图的归档标记"><input type="checkbox" role="switch" aria-label="显示标记 · ${esc(title)}" data-mark="${esc(key)}" ${isShown(key)?'checked':''}><span></span>显示标记</label>`
}
const layerFor=key=>layerFiles.get(cur.number)?.[key];
function markToolbar(){
 const global=$('overlay');if(!global)return;
 const keys=[...$('tabbody').querySelectorAll('input[data-mark]')].map(e=>e.dataset.mark);
 const count=keys.filter(isShown).length;
 global.checked=!!count&&count===keys.length;
 global.indeterminate=count>0&&count<keys.length;
 global.disabled=!keys.length;
 $('markcount').textContent=keys.length?'已显示 '+count+' / '+keys.length+' 张':'本筛选没有独立标记层'
}
function plotSvg(z){
 if(z.svg)return z.svg;
 let pts=z.points||[],s='';
 if(z.connect&&pts.length>1)s=`<polyline points="${pts.map(q=>q.join(',')).join(' ')}" fill="none" stroke="${z.color}" stroke-width="${z.stroke*.6}" stroke-dasharray="5 4"/>`;
 pts.forEach(([x,y],i)=>{
  s+=`<circle cx="${x}" cy="${y}" r="${z.r}" stroke="${z.color}" stroke-width="${z.stroke}" fill="none"/>`;
  if(z.labels?.[i])s+=`<text x="${x+z.r+3}" y="${y-z.r}" font-size="16" stroke="#051320" stroke-width="3" paint-order="stroke" fill="${z.color}">${esc(z.labels[i])}</text>`
 });return s
}
function drawSurface(host){
 const key=host.dataset.layer,frame=host.dataset.frameId,on=isShown(key),title=host.dataset.zoom;
 if(frame!=null){
    if(pixels?.n!==cur.number)return;
    const c=host.querySelector('canvas');
    draw(c,pixels.rows[+frame],on);
    host.dataset.ready='true';return;
 }
 const z=layerFor(key);if(!z)return;
 if(!host.dataset.ready){
    const base=z.data?`<canvas width="${z.w}" height="${z.h}" aria-label="${esc(title)}"></canvas>`:`<img loading="lazy" data-asset="${esc(z.src)}" alt="${esc(title)}">`;
    host.innerHTML=base+`<svg viewBox="0 0 ${z.w} ${z.h}" aria-hidden="true">${z.svgBase||''}<g class="marks">${plotSvg(z)}</g></svg>`;
    if(z.data){
       const c=host.querySelector('canvas'),ctx=c.getContext('2d'),im=ctx.createImageData(z.w,z.h);
       const raw=atob(z.data);
       for(let i=0,j=0;i<raw.length;i++,j+=4){im.data[j]=im.data[j+1]=im.data[j+2]=raw.charCodeAt(i);im.data[j+3]=255}
       for(const [a,b]of z.invalid||[])for(let i=a;i<b;i++)im.data.set([83,99,121,255],i*4);
       ctx.putImageData(im,0,0);
    }
    host.dataset.ready='true';
 }
 host.querySelector('.marks').style.display=on?'':'none'
}
function updateMarks(key,on){
 markState.set(key,on);
 for(const box of document.querySelectorAll('input[data-mark]'))if(box.dataset.mark===key)box.checked=on;
 for(const el of document.querySelectorAll('[data-layer]'))if(el.dataset.layer===key)drawSurface(el)
}
function showArchive(n,rows){if(n!==cur.number||tab!=='images')return;pixels={n,rows};paintFrames()}
function setMapSheet(n,rows){
 if(n!==cur.number||tab!=='images')return;
 layerFiles.clear();layerFiles.set(n,rows);paintFrames()
}
function paintFrames(){
 for(const el of document.querySelectorAll('[data-layer]'))drawSurface(el);
 markToolbar();
}
function loadArchive(){
 const n=cur.number;
 async function inject(file){
  if(pendingSheets.has(file))return;
  pendingSheets.add(file);
  try{
   const body=(await Archive.text(file)).trim(),func=file.startsWith('gallery/')?showArchive:setMapSheet;
   const content=JSON.parse(body.slice(body.indexOf(',')+1,body.lastIndexOf(')')));
   func(n,content)
  }catch(e){if(cur.number===n&&$('gallerymsg'))$('gallerymsg').textContent='部分影像暂未载入，核验档案和其他资料仍然可以打开。'+e.message}
  finally{pendingSheets.delete(file)}
 }
 if(document.querySelector('[data-frame-id]')&&pixels?.n!==n)inject('gallery/'+n+'.js');
 if(document.querySelector('[data-layer]:not([data-frame-id])')&&!layerFiles.has(n))inject('layers/'+n+'.js');
 paintFrames()
}
function preview(v){
 const frame=v.frame!=null,key=markKey(v),meta=frame?[640,640]:layerCatalog[key],title=esc(v.title);
 if(!meta)return `<img loading="lazy" data-asset="${esc(v.src)}" alt="${title}" tabindex="0" data-zoom="${title}">`;
 return `<div class="surface" style="--ratio:${meta[0]/meta[1]}" data-layer="${esc(key)}" ${frame?`data-frame-id="${v.frame}"`:''} data-zoom="${title}" tabindex="0" role="button" aria-label="放大 · ${title}">${frame?`<canvas width="640" height="640" data-frame="${v.frame}" aria-label="${title}"></canvas>`:'<small>载入本地底图…</small>'}</div>`
}
function card(v){
 const key=markKey(v),meta=layerCatalog[key],live=!!meta||v.frame!=null;
 return `<figure><div class="imageHead"><span class="kind">${esc(v.kind)}</span>${live?markSwitch(key,v.title):v.kind==='静态参考'?'<span class="caption">原始参照 · 无标注</span>':'<span class="caption">归档合成图 · 固定标注</span>'}</div>
 <div class="imageArea">${preview(v)}</div><figcaption>${esc(v.title)}${v.snr?'　S/N '+esc(v.snr):''}
 ${meta?.[2]?`<p class="caption">${esc(meta[2])}</p>`:''}
 <div class="doc">${href(v.href,'证据页')}${href(v.src,live?'归档 PNG':'查看原图')}${href(v.fits,'FITS · 包内',true)}${href(meta?.[3],'参照 FITS · 包内',true)}${meta?.[4]?href('W84/Archival-review.pdf#page=3','PDF 标记 ↗'):''}</div></figcaption></figure>`
}
function epochCard(media,ori){
 const file=media?.images?.stack;
 if(!file)return figures(media);
 return `<div class="gallery epoch">${card({src:dir()+file,kind:'原链历元',title:date(ori.t)+' · '+ori.tr+' · 静态叠图',fits:media.fits?.stack&&dir()+media.fits.stack})}</div>`
}
function openZoom(el){
 const area=$('zoommedia');area.replaceChildren();$('zoomlabel').textContent=el.dataset.zoom;
 if(el.dataset.layer){
  const key=el.dataset.layer;
  const copy=el.cloneNode(false);copy.removeAttribute('tabindex');copy.removeAttribute('role');delete copy.dataset.ready;
  if(el.dataset.frameId!=null)copy.innerHTML=`<canvas width="640" height="640" data-frame="${el.dataset.frameId}"></canvas>`;
  area.innerHTML=`<div class="zoomSwitch">${markSwitch(key,el.dataset.zoom)}<small>与缩略图同步</small></div>`;
  area.append(copy);drawSurface(copy);
 }else{
  const img=new Image();if(el.getAttribute("src"))img.src=el.src;else img.dataset.asset=el.dataset.asset;img.alt=el.alt;area.append(img)
 }
 $('zoom').showModal()
}
$('zoom').addEventListener('close',()=>$('zoommedia').replaceChildren());
document.addEventListener('change',e=>{
 const v=e.target;
 if(v.dataset.mark){updateMarks(v.dataset.mark,v.checked);markToolbar()}
 if(v.id==='overlay'){
  const on=v.checked;
  for(const input of $('tabbody').querySelectorAll('input[data-mark]'))updateMarks(input.dataset.mark,on);
  markToolbar()
 }
});

function images(){
 const r=review(),m=r.mpc;
 if(cur.group==='pending'){
 const list=r.downloads;
 return `<div class="chapter"><h3>影像下载地址 · ${list.length}</h3><p class="note">本组未打包星图或影像。点击后将访问巡天档案，链接沿用核验时记录，未联网测试。</p>${$table(['类型','影像','档案来源','下载地址'],list.map(v=>tr([esc(v.kind),esc(v.title),esc(new URL(v.url).hostname),href(v.url,'打开原图地址 ↗')])),'left')}${doc([['影像下载地址.csv','全部归档地址 CSV',true]])}</div>`
 }
 const a=model(),p=a.pts[index],ori=mode==='raw'?p:cur.pts[p.origin],media=ori?.media;
 const gallery=[...r.images,...r.frames.map((p,i)=>({...p,frame:i}))];
 const kinds=[...new Set(gallery.map(v=>v.kind))],day=date(p.t);
 const same=v=>v.utc?.startsWith(day)||v.night===day;
 const visible=gallery.filter(v=>filterImage==='day'?same(v):!filterImage||v.kind===filterImage);
 return `<div class="chapter"><div class="head"><h3>影像证据</h3>${href(r.dossier||r.detail,'核验档案 ↗')}　${href(r.image,'完整图集 ↗')}${r.supplement?'　'+href(r.catalog+'续查/index.html','补充影像与留出检验 ↗'):''}</div><p class="note">${r.submission?'浅绿圆圈沿用 PDF 第 3 页的 W84 测量位置。静态参考图上的圆圈表示观测坐标。静态图只供定位。':'静态叠图只供定位。检索区域和标记均按已有档案显示，不代表检出。'}</p>
 <div class="flex"><label for="frame">历元</label><select id="frame">${a.pts.map((v,i)=>`<option value="${i}" ${i===index?'selected':''}>${i+1}　${date(v.t)}　${clock(v.t)}　${v.site}　${esc(v.tr)}</option>`).join('')}</select></div>
 <div class="filters">${[['','全部',gallery.length],['day','所选日期',gallery.filter(same).length],...kinds.map(k=>[k,k,gallery.filter(v=>v.kind===k).length])].map(([k,t,n])=>`<button data-image="${esc(k)}" class="${filterImage===k?'active':''}">${t} ${n}</button>`).join('')}</div>
 <div class="masterMarks"><label><input type="checkbox" id="overlay" checked> 全部显示标记</label><span id="markcount" class="caption"></span><span class="caption">可在图片右上角单独开关。点击图像可放大，归档合成图保留原样。</span></div>
 <p class="caption" id="gallerymsg">${visible.length?'同日图像可能来自其他台站或不同曝光。图上编号沿用原证据页。':'该日期没有对应的图集条目，可查看全部影像。'}</p>
 ${media?.images&&(!filterImage||filterImage==='day')?`<div class="raw">${esc(ori.why||'原链历元影像')}　${media.px?'图上坐标 ('+media.px.join(', ')+') px':''}${epochCard(media,ori)}</div>`:''}
 <div class="gallery">${visible.map(card).join('')}</div></div>`+w84()
}
$('close').onclick=()=>$('zoom').close();
$('zoom').onclick=e=>{if(e.target===$('zoom'))$('zoom').close()};
$('content').onclick=e=>{
 const b=e.target.closest('button,[data-i],[data-zoom],[data-goto]');if(!b)return;
 const d=b.dataset;
 if(d.tab){tab=d.tab;render();if(b.closest('#intro'))$('nav').scrollIntoView({block:'start'});return}
 if(d.mode){if(d.point!=null)tab='obs';switchMode(d.mode,d.point==null?null:+d.point);if(d.point!=null)$('focus').scrollIntoView({block:'nearest'});return}
 if(d.diff!=null){tab='obs';render();$('diff').firstElementChild.open=true;$('diff').scrollIntoView({block:'nearest'});return}
 if(d.image!=null){filterImage=d.image;render();return}
 if(d.zoom){openZoom(b);return}
 if(d.i!=null){selectPoint(+d.i);return}
 if(d.goto){mode='main';night=d.goto;index=Math.max(0,model().pts.findIndex(p=>date(p.t)===night&&p.tr===d.tr));tab='obs';paint();return}
 if(d.day!=null){night=d.day;if(night)index=model().pts.findIndex(p=>date(p.t)===night);render()}
};
$('tabbody').onkeydown=e=>{if((e.target.dataset.i!=null||e.target.dataset.zoom)&&(e.key==='Enter'||e.key===' ')){e.preventDefault();e.target.click();if(e.target.dataset.i!=null)$('tabbody').querySelector('tr.selected')?.focus()}};
$('tabbody').onchange=e=>{if(e.target.id==='frame'){filterImage='day';selectPoint(+e.target.value)}};
window.onhashchange=()=>{const [key,newTab]=currentHash();const x=resolve(key);if(!x)return;if(['obs','check','orbit','images','conclusion'].includes(newTab))tab=newTab;resetItem(x);group='';$('query').value='';predicates=filterNames();list()};


function figures(media){
 return `<div class="imggrid">${Object.entries(media.images||{}).map(([k,file])=>`<figure><a href="${Archive.link(dir()+file)}" target="_blank" rel="noopener"><img loading="lazy" alt="${k}" data-asset="${dir()+file}"></a><figcaption><span>${{stack:'静态叠加',warp:'单次曝光',diff:'近似差分',mask:'掩膜'}[k]}</span>${media.fits[k]?`<a href="${Archive.link(dir()+media.fits[k])}" target="_blank">FITS · 包内</a>`:''}</figcaption></figure>`).join('')}</div>`;
}
function plots(){
 if(!cur||!shown.length||trajectory)return;
 const pts=model().pts;
 for(const name of ['sky','res']){
 const can=$(name),w=can.clientWidth,h=can.clientHeight;if(!w||!h)continue;
 const ratio=window.devicePixelRatio||1,sky=name==='sky',c=can.getContext('2d');
 can.width=w*ratio;can.height=h*ratio;c.scale(ratio,ratio);c.font='11px Consolas, monospace';
 const line=(a,b,color,dash=[])=>{c.beginPath();c.setLineDash(dash);c.strokeStyle=color;c.moveTo(...a);c.lineTo(...b);c.stroke();c.setLineDash([])};
 let coords=[];
 if(sky){
    let ra=pts[0].ra;
    const cos=Math.cos(pts.reduce((s,p)=>s+p.dec,0)/pts.length*Math.PI/180);
    const xs=pts.map(p=>{ra+=((p.ra-ra+540)%360)-180;return ra*cos}),ys=pts.map(p=>p.dec);
    const xmin=Math.min(...xs),xmax=Math.max(...xs),ymin=Math.min(...ys),ymax=Math.max(...ys);
    const scale=Math.min((w-42)/Math.max(.000001,xmax-xmin),(h-40)/Math.max(.000001,ymax-ymin));
    for(let x=8;x<w;x+=23)line([x,6],[x,h-8],'#203945');
    for(let y=8;y<h;y+=23)line([6,y],[w-6,y],'#203945');
    coords=pts.map((p,i)=>[w/2+(xs[i]-(xmax+xmin)/2)*scale,h/2-(ys[i]-(ymax+ymin)/2)*scale]);
    for(let i=1;i<coords.length;i++)line(coords[i-1],coords[i],'#719aa8',[4,4]);
 }else{
    if(pts.every(p=>p.res==null)){c.textAlign='center';c.fillStyle='#9cb5c2';c.font='13px Segoe UI';c.fillText('档案未附逐点残差',w/2,h/2);can.onclick=null;can.onmousemove=null;can.removeAttribute('title');continue}
    const top=Math.max(0.2,Math.ceil(model().max*5)/5),x0=36,x1=w-14,base=h-23;
    for(let j=0;j<=4;j++){
      const y=base-(base-12)*j/4;line([x0,y],[x1,y],'#2c424e');c.fillStyle='#94acb8';c.textAlign='right';c.fillText(fmt(top*j/4),x0-6,y+4)
    }
    coords=pts.map((p,i)=>[x0+5+(x1-x0-10)*i/(pts.length-1),base-(base-12)*p.res/top]);
    coords.forEach(([x,y],i)=>{
      line([x,y],[x,base],({red:'#ae5364',blue:'#627dab',gold:'#896743',teal:'#467e82'})[marker(pts[i])]);
      if(i%Math.max(1,Math.ceil(pts.length/12))===0){c.textAlign='center';c.fillStyle='#9fb4be';c.fillText(i+1,x,h-5)}
    });
 }
 coords.forEach(([x,y],i)=>{
    const tone=marker(pts[i]);
    c.fillStyle=({red:'#ff7782',blue:'#8ebeff',gold:'#ffc578',teal:'#63dcce'})[tone];c.beginPath();
    if(tone==='red'){line([x-4,y-4],[x+4,y+4],'#ff7782');line([x+4,y-4],[x-4,y+4],'#ff7782');return}
    if(tone==='blue')c.rect(x-3.5,y-3.5,7,7);
    else if(tone==='gold'){c.moveTo(x,y-4.5);c.lineTo(x+4.5,y);c.lineTo(x,y+4.5);c.lineTo(x-4.5,y);c.closePath()}
    else c.arc(x,y,3.3,0,Math.PI*2);
    c.fill();
 });
 c.beginPath();c.strokeStyle='#fff';c.lineWidth=1.5;c.arc(...coords[index],7,0,Math.PI*2);c.stroke();
 const nearest=e=>{const r=can.getBoundingClientRect();let best=Infinity,at=0;coords.forEach(([x,y],i)=>{let d=(x-e.clientX+r.left)**2+(y-e.clientY+r.top)**2;if(d<best){best=d;at=i}});return at};
 can.onclick=e=>selectPoint(nearest(e));
 can.onmousemove=e=>{const i=nearest(e),p=pts[i];can.title=`第 ${i+1} 点 · ${p.t} · ${p.tr} · ${fmt(p.res,3)}″`};
 }
}
let trajectory=false,orbitSource=null;
function updateOrbit(){
 const btn=$('orbitToggle'),panel=$('orbitPanel');
 btn.setAttribute('aria-pressed',String(trajectory));
 btn.querySelector('span').textContent=trajectory?'观测图表':'轨道显示';
 $('plotPair').hidden=trajectory;panel.hidden=!trajectory;
 if(!trajectory||!shown.length){if(orbitSource)OrbitView.close();orbitSource=null;return}
 const a=model();
 if(orbitSource===a)return;
 OrbitView.close();orbitSource=a;panel.replaceChildren();
 if(!OrbitView.available(a)){
    panel.innerHTML='<div class="result"><h3>当前档案没有完整轨道根数</h3><p class="note">可使用此组的原始轨链查看初轨。切换后，页面中的测点和参数会一并切换。</p><button data-mode="raw">切换到原始轨链</button></div>';
    return
 }
 OrbitView.open(panel,a,cur.number,mode==='raw'?'原始轨链':mode==='trial'?'含影像试算':'核验档案')
}
$('orbitToggle').onclick=()=>{trajectory=!trajectory;updateOrbit();if(!trajectory)plots()};


const allMpc=items.filter(x=>x.group==='submitted'),syncBox=$('syncBox');
const batch=mpcLive.batch;
$('lastSync').textContent=batch?'快照 '+localTime(batch.checked).slice(0,16):'历史记录';
$('lastSync').title='查看快照和提交明细';
const bins=[['liveID','新增确认关联'],['liveNo','永久编号'],['liveWait','仍在 ITF'],['livePart','需核对'],['liveProblem','退回 / 拒收 / 自动失败'],['liveErr','未查完']];
const pool=Object.fromEntries(mpcFilterOptions().map(([k,t,f])=>[k,f]));
const stats=bins.map(([k,t])=>[k,t,allMpc.filter(pool[k]).length]);
$('syncSummary').innerHTML=`<div class="syncTiles">${stats.map(([k,t,n])=>`<button data-bucket="${k}" ${n?'':'disabled'}><b>${n}</b><span>${t}</span></button>`).join('')}</div>
<p class="note">全表核对　${batch?localTime(batch.checked)+' 北京时间　·　'+batch.seen+' / '+batch.total+' 个测点':'尚未执行'}<br>原有代号的 2 组仍保留重复标记。确认归属不等于认定发现权。</p>
<div class="doc">${href('mpc/index.html','逐组提交记录')}${href('mpc-updates/latest.csv','状态 CSV ↓',true)}${href('mpc-updates/latest.json','状态 JSON')}</div>`;
function showSync(){if(!syncBox.open)syncBox.showModal()}
$('syncBtn').onclick=$('lastSync').onclick=showSync;
$('liveBar').onclick=e=>{if(e.target.dataset.sync)showSync()};
$('syncClose').onclick=()=>syncBox.close();
$('syncSummary').onclick=e=>{const b=e.target.closest('button[data-bucket]');if(!b)return;syncBox.close();groupBy('submitted');$('status').value=b.dataset.bucket;list(true)};
function hydrate(root){
 if(root.nodeType!==1)return;
 const pictures=root.matches('img[data-asset]')?[root]:[...root.querySelectorAll('img[data-asset]')];
 for(const img of pictures){
  const key=img.dataset.asset;
  if(img.dataset.loaded===key)continue;
  img.dataset.loaded=key;
  Archive.url(key).then(url=>{if(img.isConnected&&img.dataset.asset===key)img.src=url}).catch(err=>{img.alt='图片未载入 · '+err.message});
 }
}
new MutationObserver(events=>{for(const ev of events)ev.addedNodes.forEach(hydrate)}).observe(document.body,{subtree:true,childList:true});
document.addEventListener('click',async e=>{
 const a=e.target.closest('a[download]');
 if(!a||!a.href||a.href.startsWith('blob:'))return;
 const u=new URL(a.href),v=u.searchParams.get('p');
 if(!v||!Archive.has(v))return;
 e.preventDefault();
 try{
  const tmp=document.createElement('a');tmp.download=a.download||v.split('/').pop();tmp.href=await Archive.url(v);
  document.body.append(tmp);tmp.click();tmp.remove()
 }catch(err){alert(err.message)}
});


document.body.classList.remove('waiting');$('boot').remove();window.addEventListener('resize',plots);
list();


function draw(c,p,marks=true){
const a=c.getContext('2d'),n=p.n,h=p.h,W=640,k=W/n,x=v=>(v+.5)*k,y=v=>(h-v-.5)*k,raw=atob(p.data);
const off=document.createElement('canvas');off.width=n;off.height=h;const ctx=off.getContext('2d'),pix=ctx.createImageData(n,h);
for(let i=0;i<n*h;i++){let b=raw.charCodeAt(i),j=((h-1-Math.floor(i/n))*n+i%n)*4;pix.data[j]=b;pix.data[j+1]=b;pix.data[j+2]=b;pix.data[j+3]=255}
ctx.putImageData(pix,0,0);a.imageSmoothingEnabled=true;a.drawImage(off,0,0,W,W);
a.save();a.font='bold 22px Segoe UI';a.textAlign='center';a.textBaseline='middle';a.shadowBlur=3;a.shadowColor='#000';a.lineWidth=2.8;
a.fillStyle=a.strokeStyle='#fff';function line(x1,y1,x2,y2){a.beginPath();a.moveTo(x1,y1);a.lineTo(x2,y2);a.stroke()}
function pole(v,l){let r=Math.hypot(...v),u=v[0]/r,d=-v[1]/r;line(79,78,79+39*u,78+39*d);a.fillText(l,79+55*u,78+55*d)}
pole(p.north,'N');pole(p.east,'E');let len=p.scale>.7?20:10,x1=24,x2=x1+len*k/p.scale;line(x1,612,x2,612);a.fillText(len+'″',(x1+x2)/2,590);
if(marks){
if(p.trials){let v=p.trials,r=3*k/p.scale;a.lineCap='round';a.lineJoin='round';a.strokeStyle='rgba(255,191,82,.70)';a.lineWidth=2*r+4;a.beginPath();v.forEach(z=>a.lineTo(x(z.x),y(z.y)));a.stroke();a.restore();a.save();a.globalCompositeOperation='source-over';a.beginPath();v.forEach(z=>a.lineTo(x(z.x),y(z.y)));a.lineWidth=2*r-1;a.lineCap='round';a.lineJoin='round';a.strokeStyle=ctx.createPattern(off,'no-repeat');a.clip;let temp=document.createElement('canvas');temp.width=W;temp.height=W;let b=temp.getContext('2d');b.beginPath();v.forEach(z=>b.lineTo(x(z.x),y(z.y)));b.lineWidth=2*r-1;b.strokeStyle='#fff';b.lineCap='round';b.lineJoin='round';b.stroke();b.globalCompositeOperation='source-in';b.drawImage(off,0,0,W,W);a.drawImage(temp,0,0)}
else for(const v of p.pins||[p]){if(v.inside===false)continue;let X=x(v.x),Y=y(v.y);a.strokeStyle=a.fillStyle=v.added?'#ffbf57':'#61dbff';a.beginPath();a.arc(X,Y,11,0,Math.PI*2);a.stroke();if(v.seq){let dx=p.pins.length>1&&Math.abs(p.pins.at(-1).x-p.pins[0].x)<Math.abs(p.pins.at(-1).y-p.pins[0].y)?30:0;a.fillText(v.seq,X+dx,Y+(dx?0:-26))}}
}a.restore()}


}catch(err){
 const b=document.getElementById('boot')||document.body.appendChild(document.createElement('div'));
 b.textContent='网页加载失败。'+err.message;
 console.error(err);
}
})();
