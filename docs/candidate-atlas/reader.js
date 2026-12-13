/* Pan-STARRS static evidence viewer. Every byte comes from the same package as the index. */
(()=>{
'use strict';
const byId=id=>document.getElementById(id);
const api=window.Archive, host='https://archive.invalid/', current=new URL(location.href);
const key=current.searchParams.get('p')||'';
const weakHash=current.hash;
const output=byId('view'),status=byId('state');
const text=(tag,value,parent)=>{
 const node=document.createElement(tag);node.textContent=value;
 if(parent)parent.append(node);
 return node;
};
const fail=e=>{
 status.dataset.error='1';
 status.textContent='无法打开资料。'+String(e.message||e);
 const again=text('button','重新加载',status);again.onclick=()=>location.reload();
 const a=text('a','完整离线包',status);a.href='archive.html';a.style.marginLeft='15px';
};
const dir=key.split('/'),filename=dir.at(-1),kind=(filename.split('.').pop()||'').toLowerCase();
const memo=new Map(),direct={"F51-66/cases/194/影像/对照/2010_1.png":"194-2010-1.png","F51-66/cases/194/影像/对照/2010_2.png":"194-2010-2.png","F51-66/cases/194/影像/对照/2014_1.png":"194-2014-1.png","F51-66/cases/194/影像/对照/2014_2.png":"194-2014-2.png"};
function assetUrl(path){
 if(direct[path])return Promise.resolve(new URL(direct[path],current.href).href);
 if(!memo.has(path))memo.set(path,api.url(path).catch(err=>{memo.delete(path);throw err}));
 return memo.get(path);
}
function resolve(ref,base){
 const item=new URL(ref,base);
 if(item.origin!==new URL(host).origin)return null;
 return {path:decodeURIComponent(item.pathname.slice(1)),hash:item.hash};
}
function route(ref,base) {
 if(!ref||ref.startsWith('#'))return ref||'#';
 const item=resolve(ref,base);
 if(!item)return /^(https?:|mailto:)/i.test(ref)?ref:'#';
 const {path,hash}=item;
 if(path==='index.html'||path==='archive.html'||!path)return (path||'index.html')+hash;
 if(path===key&&hash)return hash;
 return api.link(path)+(api.has(path)?hash:'');
}
function source(ref,base){
 const dest=resolve(ref,base);
 if(!dest||!api.has(dest.path))throw Error('本地资源不存在 '+ref);
 return dest.path;
}
function scrubBOM(s){return s.replace(/^\uFEFF/,'')}
function sizeText(n){return n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KiB':(n/1048576).toFixed(2)+' MiB'}
// Existing multi-frame atlas pages assign image src and link href in JS.
// Resolve the small lookup tables before those original scripts execute.
async function preparePairs(code,base){
 const prefix='const psPairs=',suffix=';document.querySelectorAll(';
 const begin=code.indexOf(prefix)+prefix.length,end=code.indexOf(suffix,begin);
 if(end<0)throw Error('双帧表格式无法识别。');
 const pairs=JSON.parse(code.slice(begin,end));
 await Promise.all(pairs.flatMap(pair=>pair.frames.map(async f=>{
  f.display=await assetUrl(source(f.display,base));f.file=route(f.file,base);
 })));
 return code.slice(0,begin)+JSON.stringify(pairs)+code.slice(end);
}
async function prepareAtlas(doc,code,base){
  const node=doc.getElementById('nightData');
  if(!node || !code.includes('preview/'))return code;
  const nights=JSON.parse(node.textContent);
  // Resolve only the strings here. Look up image bytes when the chosen night is displayed.
  for(const z of nights){
    z.preview=route(z.preview,base);
    z.readerAudit=route('audit/CATCH_'+z.date+'.json',base);
    z.readerImage={};
    for(const [b,v] of Object.entries(z.refs)){
      v[0]=route(v[0],base);
      z.readerImage[b]=resolve('preview/'+z.date+'-'+b+'.png',base)?.path||'';
    }
  }
  node.textContent=JSON.stringify(nights);
  const oldImage="$('#image').src='preview/'+z.date+'-'+band+'.png';";
  const oldAudit="audit/CATCH_'+z.date+'.json";
  if(!code.includes(oldImage)||!code.includes(oldAudit))throw Error('逐夜图集的显示格式与当前阅读器不兼容。');
  // Runs with the original atlas JS after document.replaceChild; no closure dependencies.
  function readerLoadNight(path){
    const pic=document.getElementById('image'),map=document.getElementById('map');
    const serial=String((Number(pic.dataset.serial)||0)+1);
    pic.dataset.serial=serial;
    const current=()=>pic.dataset.serial===serial&&pic.isConnected;
    const viewer=pic.parentElement;
    let hint=viewer.querySelector('[data-reader-note]');
    if(!hint){
      hint=document.createElement('div');
      hint.dataset.readerNote='1';
      hint.setAttribute('role','status');
      hint.setAttribute('aria-live','polite');
      hint.style.cssText='position:absolute;inset:30% 6%;z-index:4;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:8px;color:#dcf4ef;text-align:center;font-size:14px;line-height:1.55;overflow:auto';
      viewer.append(hint);
    }
    viewer.setAttribute('aria-busy','true');
    viewer.style.aspectRatio='1 / 1';
    // Never draw the next night's measurement positions on a previous night's image.
    pic.style.visibility=map.style.visibility='hidden';
    pic.removeAttribute('src');
    hint.style.display='flex';
    hint.textContent='正在载入所选日期与波段的底图…';
    function failed(){
      if(!current())return;
      viewer.setAttribute('aria-busy','false');
      hint.textContent='此张底图暂时无法载入，仍可查看右侧观测或切换波段。';
      const button=document.createElement('button');
      button.type='button';
      button.textContent='重试此图';
      button.onclick=()=>readerLoadNight(path);
      hint.append(button);
    }
    Promise.resolve().then(()=>window.Archive.url(path)).then(async url=>{
      if(!current())return;
      const preload=new Image();
      preload.src=url;
      await preload.decode();
      if(!current())return;
      pic.src=url;
      await pic.decode();
      if(!current())return;
      hint.style.display='none';
      pic.style.visibility=map.style.visibility='visible';
      viewer.setAttribute('aria-busy','false');
    }).catch(failed);
  }
  return code.replace(oldImage,'readerLoadNight(z.readerImage[band]);')
             .replace(oldAudit,"'+z.readerAudit+'")
             +'\n'+readerLoadNight.toString()+'\n';
}

async function page(){
 const src=scrubBOM(await api.text(key));
 const alias=src.match(/<base\s+href=["']([^"']+)["'][^>]*>/i);
 const doc=new DOMParser().parseFromString(src.replace(/<base\s[^>]*>/gi,''),'text/html');
 let base=new URL(key,host).href;
 
 if(alias)base=new URL(alias[1],base).href;
 if(new URL(base).origin!==new URL(host).origin)throw Error('无效的档案根路径。');
 doc.querySelectorAll('base,meta[http-equiv],iframe,embed,object').forEach(e=>e.remove());
 doc.querySelectorAll('a[href],area[href]').forEach(a=>{
  const u=a.getAttribute('href');
  a.setAttribute('href',route(u,base));a.removeAttribute('download');
  if(/^https?:/i.test(u)||a.target==='_blank')a.setAttribute('rel','noopener noreferrer');
 });
 const nodes=[...doc.querySelectorAll('img[src],source[src]')];
 const pictures=[];
 for(const n of nodes){
  const u=n.getAttribute('src');n.removeAttribute('srcset');
  if(u.startsWith('data:image/'))continue;
  const path=resolve(u,base)?.path||'';
  if(direct[path]){n.src=direct[path];continue}
  n.removeAttribute('src');pictures.push([n,path]);
 }
 await Promise.all([...doc.querySelectorAll('link[href]')].map(async el=>{
  if(el.rel!=='stylesheet'){el.remove();return}
  const style=doc.createElement('style');style.textContent=await api.text(source(el.getAttribute('href'),base));el.replaceWith(style)
 }));
 const scripts=[];
 for(const node of [...doc.querySelectorAll('script')]){
  if(node.type&&node.type!=='text/javascript'&&node.type!=='application/javascript')continue;
  const file=node.getAttribute('src');
  let code=file?await api.text(source(file,base)):node.textContent;
  if(code.includes('const psPairs='))code=await preparePairs(code,base);
  if(file?.endsWith('atlas.js'))code=await prepareAtlas(doc,code,base);
  node.removeAttribute('src');node.type='application/x-reader-inert';node.textContent='';
  scripts.push({node,code});
 }
 const bar=doc.createElement('div');bar.setAttribute('style','display:flex;align-items:center;gap:14px;min-height:38px;flex-wrap:wrap;font:13px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;background:#102732;color:#b9d1da;padding:9px 16px;margin:0 0 12px;border-radius:4px;box-sizing:border-box');
 const home=text('a','← 候选轨链',bar);home.href='index.html';home.style.cssText='color:#84f3de;font-weight:600;text-decoration:none';
 const back=text('span',filename,bar);back.style.overflowWrap='anywhere';
 const folder=text('span',dir.slice(0,-1).join(' / '),bar);folder.style.cssText='font-size:11px;overflow-wrap:anywhere;opacity:.85';
 const id=key.match(/^F51-66\/cases\/(\d{3})\//);
 if(id){
  const groupRoot='F51-66/cases/'+id[1]+'/';
  home.href='index.html#'+Number(id[1])+'/images';home.textContent='← 第 '+Number(id[1])+' 组';
  for(const [suffix,caption]of [['index.html','核验档案'],['影像/index.html','完整图集'],['逐点报告.html','逐点报告']]){
   const target=groupRoot+suffix;
   if(!api.has(target))continue;
   const node=text(target===key?'strong':'a',caption,bar);node.style.color=target===key?'white':'#84f3de';
   if(target!==key)node.href=api.link(target)
  }
  back.remove();folder.remove()
 }
 const progress=text('span','',bar);progress.setAttribute('role','status');progress.style.color='#adc6d0';
 doc.body.prepend(bar);
 const icon=doc.createElement('link');icon.rel='icon';icon.href='data:,';doc.head.append(icon);
 if(!doc.title)doc.title=filename;
 document.replaceChild(document.adoptNode(doc.documentElement),document.documentElement);
 for(const {node,code}of scripts){
   const active=document.createElement('script');active.textContent=code;node.replaceWith(active)
 }
 // Render the report first. One unavailable exposure must not take down the page.
 const retryPic=(el,fn)=>{
    let b=text('button','重试影像');b.type='button';b.style.cssText='padding:7px 10px;margin:6px;border:1px solid #6b9aa8;background:#16323d;color:white;border-radius:4px;cursor:pointer;line-height:1.6;position:relative;z-index:4';
    el.insertAdjacentElement('afterend',b);b.onclick=()=>{b.remove();fn()}
 };
 for(const el of docImages()){
  if(!el.closest('[data-pair]'))continue;
  el.onerror=()=>{const src=el.src;if(!el.parentElement.querySelector('button'))retryPic(el,()=>{el.src=src.split('?')[0]+'?retry='+Date.now()})};
 }
 function docImages(){return document.querySelectorAll('img')}
 if(pictures.length){
  let loaded=0;const failed=new Set();
  function note(){progress.textContent=loaded===pictures.length?'':'影像 '+loaded+'/'+pictures.length+(failed.size?' · '+failed.size+' 张待重试':'')}
  async function loadPicture(el,path){
   failed.delete(el);note();
   try{
    el.src=await assetUrl(path);
    await el.decode();loaded++;
   }catch(e){failed.add(el);retryPic(el,()=>loadPicture(el,path))}
   note()
  }
  for(const [el,path]of pictures)loadPicture(el,path)
 }
 if(weakHash){
  let id;try{id=decodeURIComponent(weakHash.slice(1))}catch{return}
  const element=document.getElementById(id)||document.getElementsByName(id)[0];
  if(element)requestAnimationFrame(()=>element.scrollIntoView({block:element.tagName==='TR'?'center':'start'}))
 }
}
function parseCSV(input){
 const rows=[];let row=[],value='',q=false;
 function col(){row.push(value);value=''}
 function end(){col();if(row.some(v=>v.length))rows.push(row);row=[]}
 for(let i=0;i<input.length;i++){
  const ch=input[i];
  if(ch==='"'&&(q||!value)){
   if(q&&input[i+1]==='"'){value+='"';i++}else q=!q;
  }else if(!q&&ch===',')col();
  else if(!q&&(ch==='\r'||ch==='\n')){if(ch==='\r'&&input[i+1]==='\n')i++;end()}
  else value+=ch;
 }
 if(row.length||value)end();return rows;
}
function tabulate(input){
 const all=parseCSV(input);
 if(!all.length){text('p','此表没有可展示的记录。',output);return}
 const head=all.shift(),limit=150;
 const controls=document.createElement('div');controls.className='row';output.append(controls);
 const search=document.createElement('input');search.type='search';search.placeholder='在此表中查找';search.setAttribute('aria-label',search.placeholder);controls.append(search);
 const pager=document.createElement('div');pager.className='pager';controls.append(pager);
 const previous=text('button','上一页',pager),count=text('span','',pager),next=text('button','下一页',pager);
 const outer=document.createElement('div');outer.className='scroll';output.append(outer);
 const table=document.createElement('table'),line=table.createTHead().insertRow();
 for(const h of head)text('th',h,line);
 const body=table.createTBody();outer.append(table);
 let rows=all,at=0;
 function render(){
  const fragment=document.createDocumentFragment(),n=rows.length;
  for(const record of rows.slice(at,at+limit)){
   const r=document.createElement('tr');for(const v of record)text('td',v,r);fragment.append(r)
  }
  body.replaceChildren(fragment);outer.scrollTop=0;
  count.textContent=n?(at+1)+'–'+Math.min(n,at+limit)+' / '+n+' 条':'未找到符合条件的记录';
  previous.disabled=at===0;next.disabled=at+limit>=n;
 }
 search.oninput=()=>{const q=search.value.trim().toLowerCase();rows=q?all.filter(row=>row.some(v=>v.toLowerCase().includes(q))):all;at=0;render()};
 previous.onclick=()=>{at=Math.max(0,at-limit);render()};next.onclick=()=>{at+=limit;render()};render()
}
async function file(){
 const bytes=await api.bytes(key),types={png:'image/png',jpg:'image/jpeg',jpeg:'image/jpeg',pdf:'application/pdf'};
 const u=URL.createObjectURL(new Blob([bytes],{type:types[kind]||'application/octet-stream'}));
 const download=byId('download');download.href=u;download.download=filename;download.hidden=false;
 status.textContent=kind.toUpperCase()+'　·　'+sizeText(bytes.byteLength);
 if(kind==='pdf'){
  const f=document.createElement('iframe');f.title=filename;f.src=u+(/^#page=\d+$/.test(weakHash)?weakHash:'');output.append(f);
  const a=text('a','在新标签页中打开 PDF',output);a.href=f.src;a.target='_blank';a.rel='noopener';return
 }
 if(types[kind]){
  const img=new Image();img.src=u;img.alt=filename;img.title='点击切换适应窗口与原始尺寸';img.onclick=()=>img.classList.toggle('enlarged');output.append(img);return
 }
 if(['txt','json','csv','mpc80','js','css','md','xml'].includes(kind)){
  let raw=scrubBOM(new TextDecoder('utf-8').decode(bytes));
  if(kind==='csv'){tabulate(raw);return}
  if(kind==='json')try{raw=JSON.stringify(JSON.parse(raw),null,2)}catch{}
  if(raw.length>1500000){
   const more=text('button','显示全部文本',output),pre=text('pre',raw.slice(0,1500000),output);
   more.onclick=()=>{pre.textContent=raw;more.remove()};return
  }
  text('pre',raw,output);return
 }
 text('p','请下载原文件，使用对应应用打开。',output)
}
async function open(){
 if(!api)throw Error('索引未载入，请保留与首页同级的数据包。');
 if(!key||key.startsWith('/')||key.includes('\\')||dir.some(x=>x==='.'||x==='..'||!x)||/[\u0000-\u001f]/.test(key))throw Error('请选择有效的档案路径。');
 if(key==='index.html'||key==='archive.html'){location.replace(key+weakHash);return}
 byId('fileName').textContent=key.endsWith('/影像/index.html')?'正在打开完整图集':filename==='index.html'?'正在打开核验档案':filename;byId('trail').textContent=key;document.title=filename+' · Pan-STARRS';
 if(!api.has(key)){location.replace('archive.html#'+encodeURIComponent(key));return}
 if(kind==='html')await page();else await file()
}
open().catch(fail)
})();

