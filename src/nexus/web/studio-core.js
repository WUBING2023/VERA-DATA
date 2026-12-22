// Shared primitives. All data (including table/column names) stays text.
export const $ = id => document.getElementById(id);
const icons={
 panel:'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M9 4v16',
 inspect:'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M15 4v16',
 stack:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
 map:'M3 9h6v6H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3V6h3m-3 6v6h3',
 list:'M3 4h18v16H3zM3 9h18M3 14h18M9 9v11',
 history:'M3 11a9 9 0 1 1 2.4 7M3 5v6h6M12 7v5l3 2',
 sun:'M12 7a5 5 0 1 1 0 10 5 5 0 1 1 0-10M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19m0-14-1.5 1.5m-11 11L5 19',
 moon:'M21 14A9 9 0 1 1 10 3a9 9 0 0 0 11 11Z',
 help:'M12 2a10 10 0 1 1 0 20 10 10 0 1 1 0-20M9 9a3 3 0 1 1 5 2l-2 1.8v1M12 17h.01',
 lock:'M6 10h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2M8 10V7a4 4 0 0 1 8 0v3M12 14v3',
 search:'M10 3a7 7 0 1 1 0 14 7 7 0 1 1 0-14m5 12 6 6',
 plus:'M12 5v14M5 12h14', minus:'M5 12h14',close:'M6 6l12 12M18 6 6 18',
 trash:'M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6m4-6v6',
 download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
 return:'M9 5 3 11l6 6M3 11h12a6 6 0 0 1 6 6v2',
 plug:'m8 12 4 4-3 3a3 3 0 0 1-4-4Zm2 2 4-4m-2-2 4 4 3-3a3 3 0 0 0-4-4zM5 19l-3 3M19 5l3-3',
 refresh:'M4 10a8 8 0 0 1 14-3l2 3M20 4v6h-6M20 14a8 8 0 0 1-14 3l-2-3m0 6v-6h6',
 fit:'M3 9V4h6m6 0h6v5m0 6v5h-6m-6 0H3v-5M9 9h6v6H9z',
 sparkle:'M10 3c1.3 6.5 2 7.3 8 9-6 1.5-6.7 2.5-8 9-1.4-6.5-2.3-7.4-8-9 5.7-1.6 6.6-2.5 8-9ZM19 2v6m-3-3h6',
 arrowUp:'M12 20V4m-7 7 7-7 7 7',arrow:'M4 12h16m-7-7 7 7-7 7',
 chevron:'m9 6 6 6-6 6',down:'m6 9 6 6 6-6',
 sliders:'M3 7h3m4 0h11M3 17h11m4 0h3M6 4h4v6H6zM14 14h4v6h-4z',
 bulb:'M9 17a6 6 0 0 0-1.6-3 6.5 6.5 0 1 1 9.2 0 6 6 0 0 0-1.6 3zM10 21h4',
 shield:'M12 2 4 5v6c0 5 3 8 8 11 5-3 8-6 8-11V5zM8.5 11.7l2.3 2.3 5-5',
 db:'M4 6a8 3 0 1 0 16 0A8 3 0 1 0 4 6M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
 file:'M6 2h8l5 5v15H5V2h1m8 0v6h5m-10 4h6m-6 4h6',
 key:'M16 3a5 5 0 1 1-2.1 9.5L11 15v3H8v3H3v-5l8.5-6A5 5 0 0 1 16 3Zm1 4h.01',
 link:'M9 15l6-6m-5 0 4-4a4 4 0 0 1 6 6l-4 4m-2 0-4 4a4 4 0 0 1-6-6l4-4',
 check:'m4 12 5 5L20 6',
 alert:'M12 3 1.5 21h21ZM12 9v5m0 3h.01',
 bars:'M4 4v16h17M8 15v-5m5 5V5m5 10v-3',
 copy:'M9 8h11v13H9zM5 16H4V3h11v1',
 code:'m7 7-5 5 5 5m10-10 5 5-5 5M14 3l-4 18',
 clock:'M12 3a9 9 0 1 1 0 18 9 9 0 1 1 0-18m0 4v5l3 2',
 folder:'M3 5h7l2 3h9v12H3z',
};
export function el(tag,cls,...parts){
  const n=document.createElement(tag);
  if(cls)n.className=cls;
  for(const p of parts) if(p!==null&&p!==undefined&&p!==false)n.append(p);
  return n;
}
export const span=(s,cls='')=>el('span',cls,s);
export function svg(tag,attrs){
  const n=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
  return n;
}
export function icon(name,size=17){
  const n=svg('svg',{width:size,height:size,viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',
    'stroke-width':'1.7','stroke-linejoin':'round','stroke-linecap':'round','aria-hidden':'true',class:'glyph'});
  n.append(svg('path',{d:icons[name]})); return n;
}
export function btn(label,action,cls='',glyph=''){
  const b=el('button',cls,glyph?icon(glyph):null,label);
  b.type='button';b.onclick=action;
  return b;
}
export function ib(label,action,glyph){
  const b=btn('',action,'icon',glyph); b.setAttribute('aria-label',label);b.title=label;return b;
}
export const mobile=()=>window.matchMedia('(max-width:680px)').matches;
export const num=x=>typeof x==='number'?x.toLocaleString('zh-CN'):'—';
export const fieldKind=(f)=>f.composite?'联合编号的一部分':f.primary?'唯一编号':f.scope?'编号字段':({number:'数值',integer:'整数',text:'文本',boolean:'布尔值'}[f.kind]||f.kind);
export const kind=(t)=>['SQLite','PostgreSQL'].includes(t.kind)?'db':t.kind==='CSV'||t.kind==='TSV'?'list':'file';
export const tone=t=>'tone-'+kind(t);
export const mark=(t,cls='')=>el('span','mark '+tone(t)+' '+cls,icon(kind(t),18));
export function stateLabel(r){
  return {verified:'已核对',declared:'已声明',incomplete:'待核对',type_conflict:'类型不一致'}[r.state]||'未核对';
}
export function notify(text){
  const n=$('toast'); n.hidden=false;n.textContent=text;
  clearTimeout(notify.timer);notify.timer=setTimeout(()=>n.hidden=true,4000);
}
export function modal(title,cls=''){
  const d=$('dialog');
  d.className=cls;
  const h=el('h2','',title);h.id='dialog-title';
  const body=el('div','inside');
  d.replaceChildren(el('div','bar',h,ib('关闭',()=>d.close(),'close')),body);
  d.onclose=null;
  if(!d.open)d.showModal();
  return body;
}
export function tableOf(headers,rows,cls=''){
  const t=el('table',cls);
  t.append(el('thead','',el('tr','',...headers.map(h=>el('th','',h)))));
  const b=el('tbody');
  for(const row of rows)b.append(el('tr','',...row.map(v=>el('td','',v))));
  t.append(b);
  const sc=el('div','scroll',t); sc.tabIndex=0;return sc;
}
export function save(name,text,type='application/json'){
  const url=URL.createObjectURL(new Blob([text],{type}));
  const link=el('a');link.href=url;link.download=name;
  document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function buttonText(button,txt,name){
  button.replaceChildren(icon(name),txt);
}
