/* Per-file gzip, loaded from same-directory classic scripts. Works on HTTPS and file://. */
(()=>{
'use strict';
let table=null, catalog=null;
const packs=new Map(),fetches=new Map(),byUrl=new Map(),decode=new TextDecoder('utf-8');
const has=p=>!!table&&Object.hasOwn(table,p);
function add(k,m){if(!/^part-\d+$/.test(k))throw Error('数据分册编号无效');packs.set(k,m)}
function load(k){
 if(packs.has(k))return Promise.resolve(packs.get(k));
 if(!/^part-\d+$/.test(k))throw Error('索引损坏');
 if(!fetches.has(k))fetches.set(k,new Promise((done,fail)=>{
   const s=document.createElement('script');s.src=k+'.js';s.async=true;
   s.onload=()=>{s.remove();fetches.delete(k);const part=packs.get(k);if(!part){fail(Error(k+' 不是可用数据分册'));return}
     while(packs.size>6)packs.delete(packs.keys().next().value);done(part)};
   s.onerror=()=>{s.remove();fetches.delete(k);fail(Error('未能加载 '+k+'.js，请检查同目录的分册是否完整。'))};
   document.head.append(s)
 }));
 return fetches.get(k)
}
async function expand(b64){
 if(!('DecompressionStream'in window))throw Error('请使用当前版本的 Chrome、Edge、Firefox 或 Safari。');
 const b=atob(b64),a=new Uint8Array(b.length);for(let i=0;i<b.length;i++)a[i]=b.charCodeAt(i);
 const r=new Response(new Blob([a]).stream().pipeThrough(new DecompressionStream('gzip')));
 return new Uint8Array(await r.arrayBuffer())
}
async function bytes(p){
 if(!has(p))throw Error('未找到归档文件 '+p);
 const [k,i]=table[p],data=await load(k);
 if(!Object.hasOwn(data,i))throw Error('分册内缺少记录 '+p);
 return expand(data[i])
}
async function url(p){
 if(/^(blob:|data:image\/)/i.test(p))return p;
 if(!byUrl.has(p)){
 const type=({png:'image/png',jpg:'image/jpeg',jpeg:'image/jpeg',js:'text/javascript',css:'text/css',json:'application/json',pdf:'application/pdf',csv:'text/csv;charset=utf-8',txt:'text/plain;charset=utf-8'})[p.split('.').pop()]||'application/octet-stream';
 byUrl.set(p,bytes(p).then(a=>URL.createObjectURL(new Blob([a],{type}))).catch(e=>{byUrl.delete(p);throw e}))
 }
 return byUrl.get(p)
}
function link(p){
 if(!p||/^(https?:|blob:|data:image\/|#)/i.test(p))return p;
 if(['index.html','archive.html','GUIDE.md'].includes(p))return p;
 const i=p.indexOf('#'),file=i<0?p:p.slice(0,i),hash=i<0?'':p.slice(i);
 return has(file)?'reader.html?p='+encodeURIComponent(file)+hash:'archive.html#'+encodeURIComponent(file)
}
window.Archive=Object.freeze({
 add,has,link,url,bytes,
 text:async p=>decode.decode(await bytes(p)),
 inventory:tab=>{table=tab},catalog:data=>{catalog=data},
 async start(){
  if(!table||!catalog||!window.MPC_LIVE)throw Error('索引或数据文件不完整。请把网页和同目录的文件一起保留。');
  const obj=JSON.parse(decode.decode(await expand(catalog)));catalog=null;
  if(obj.items.length!==obj.meta.review.records||new Set(obj.items.map(x=>x.id)).size!==obj.items.length)throw Error('候选索引数量不一致。');
  return obj
 }
});
})();
