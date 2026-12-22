import {$,el,span,icon,btn,ib,mobile,num,mark,fieldKind,kind,tone,stateLabel,notify,modal,tableOf,save,buttonText} from './studio-core.js';
import {Graph} from './studio-graph.js';
import {askExamples,help,buildMeasure,importFiles,chooseDatabase,reopen} from './studio-actions.js';

const state={actor:null,info:null,history:[],sel:{},view:'map',busy:false,config:null,current:null,serial:0};
let bearer='',local=false;
const change=(id,fn)=>$(id).addEventListener('click',fn);
const titleOf=id=>state.info.tables.find(t=>t.name===id)?.title||id;
const tableOfId=id=>state.info.tables.find(t=>t.name===id);
const relation=(r,t)=>r.parent===t||r.child===t;
const qualified=id=>'/v1/local-workspaces/'+encodeURIComponent(id);
const cut=(text,len=12)=>text?.slice(0,len)||'—';
const setBusy=b=>{
  state.busy=b;$('main').setAttribute('aria-busy',String(b));
  for(const id of ['submit-request','measure','workspace-select','import','to-demo','refresh','open-auth','examples'])
    $(id).disabled=b;
};
for(const n of document.querySelectorAll('[data-icon]'))n.prepend(icon(n.dataset.icon));
const graph=new Graph(selectNode);
async function api(path,body,token=bearer){
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),path==='/v1/database/inspect'?600000:body?.requirement?360000:30000);
  try{
    const cfg={headers:{Authorization:'Bearer '+token},signal:controller.signal,
               cache:'no-store',credentials:'omit',redirect:'error'};
    if(body!==undefined){
      cfg.method='POST';cfg.body=JSON.stringify(body);cfg.headers['Content-Type']='application/json';
    }
    const r=await fetch(path,cfg);
    let result;
    try{result=await r.json();}catch{throw Error('未收到有效回复，请确认本机服务仍在运行。');}
    if(!r.ok)throw Error(r.status===401?'连接凭据无效或已失效。':
        typeof result.detail==='string'?result.detail:'数据版本或请求条件有变化，请检查后重试。');
    return result;
  }catch(e){
    if(e.name==='AbortError')throw Error('等待时间过长。请先检查本机服务状态，避免重复提交。');
    if(e instanceof TypeError)throw Error('连接中断，请检查本机服务是否还在运行。');
    throw e;
  }finally{clearTimeout(timer);}
}
function welcome(title,description,action,label){
  const box=$('initial');
  for(const id of ['stage','inspector','sidebar','views'])$(id).hidden=true;
  box.hidden=false;$('main').className='waiting';
  const logo=el('img');logo.src='/workspace/assets/nexus.svg';logo.alt='';logo.width=52;logo.height=52;
  box.replaceChildren(logo,el('h1','',title),el('p','',description));
  if(action)box.append(btn(label,action,'primary','arrow'));
  if(!local){
    const link=el('a','text-link','治理与审批');link.href='/workspace?advanced=1';box.append(link);
  }
  setBusy(false);
}
function connect(){if(!$('identity-dialog').open)$('identity-dialog').showModal();}
async function enter(token){
  const actor=await api('/v1/session',undefined,token);
  bearer=token;state.actor=actor;local=!!actor.standalone;
  state.config=local?actor.registration||null:null;
  $('identity-dialog').close();$('token').value='';
  const spaces=actor.local_workspaces||[];
  $('govern').hidden=local;$('agent').hidden=!local;
  $('import').hidden=!actor.can_import;
  $('to-demo').hidden=!actor.separate;
  $('save-config').hidden=!state.config||!actor.imported;
  $('measure').hidden=!local;
  buttonText($('open-auth'),local?'本机工作区':actor.name,'lock');
  if(!spaces.length){
    welcome('当前身份没有可查询的工作区','请确认账号、用途和允许使用的工作区。审核人员可直接进入治理与审批。',connect,'切换身份');
    return;
  }
  const picker=$('workspace-select');
  picker.replaceChildren(...spaces.map(s=>new Option(s.title,s.id)));
  picker.hidden=spaces.length<2;
  $('space-title').hidden=!picker.hidden;
  await load(picker.value,true);
  if(local&&actor.database)await chooseDatabase(api,applyFiles);
  if(local&&actor.reopen)await reopen(api,applyFiles,'desktop');
}
async function load(id,reset=false,prepared){
  const serial=++state.serial;
  setBusy(true);
  try{
    const info=prepared||await api(qualified(id)+'/map');
    if(serial!==state.serial)return;
    const changed=state.info&&state.info.snapshot!==info.snapshot;
    if(reset||changed){
      state.history=[];state.current=null;state.sel={};graph.sel=null;$('search').value='';
      $('workspace-response').replaceChildren();
      if(reset)$('requirement').value='';
    }
    state.info=info;
    if(!info.tables?.length){
      welcome('还没有可用的数据表','重新核对当前配置的授权范围，或切换身份。',()=>load(id,true),'重新读取');return;
    }
    $('initial').hidden=true;$('stage').hidden=false;$('sidebar').hidden=false;$('views').hidden=false;
    $('demo-tag').hidden=!info.example;$('space-title').textContent=info.title;
    document.title=info.title+' · VERA-DATA';
    $('main').className='';
    $('engine').replaceChildren(el('span','dot'),info.engine==='model'?'模型接口':'本地计算');
    $('engine').title=info.engine==='model'?'连接本机接口，服务可能向外转发请求。':'本地执行，不调用模型。';
    const count=info.tables.reduce((n,t)=>n+t.fields.length,0);
    $('map-summary').replaceChildren(span(info.tables.length+' 张表'),span(count+' 个字段'),
      btn(info.relations.length+' 条关联',allLinks,'summary-link'));
    const key=$('map-key');key.replaceChildren();
    if(info.relations.length){
      for(const status of new Set(info.relations.map(r=>r.state)))
        key.append(el('span','legend '+status,el('i'),stateLabel({state:status})));
    }else key.append(span('没有已声明的跨表关系'));
    const area=$('suggestions');area.replaceChildren();
    for(const q of info.questions.slice(0,2)){
      const b=btn('',()=>{put(q);execute(q);},'suggest','arrow');
      b.append(span(q));b.title=q;area.append(b);
    }
    $('examples').hidden=!info.questions.length;
    $('measure').hidden=!local||!info.max_rows;
    $('composer').hidden=local&&!info.max_rows;
    $('requirement').placeholder=info.engine==='model'?'描述需要的数据和统计口径…':
      '向这 '+info.tables.length+' 张表提问，或选择统计指标…';
    show('map');graph.load(info);
    if(!state.sel.table&&state.sel.edge==null)state.sel={table:graph.layout.root};
    selectNode(state.sel,false);setInspector(window.innerWidth>=1200);
    paintTree();history();listPage();
    if(!reset)notify(changed?'数据或规则已变化，已清除旧预览。请重新核对。':'已刷新，数据版本未变。');
  }catch(e){
    state.info=null;
    welcome('没有读到当前工作区',e.message,()=>load(id,true),'重新读取');
  }finally{if(serial===state.serial)setBusy(false);}
}
function show(view){
  if(!state.info)return;
  closePanels();
  state.view=view;
  for(const b of document.querySelectorAll('[data-view]'))b.setAttribute('aria-pressed',String(b.dataset.view===view));
  for(const k of ['map','list','results'])$(k).hidden=k!==view;
  if(view==='results'&&!state.current&&!state.busy)emptyResults();
  if(view==='map')requestAnimationFrame(()=>graph.fit());
  $('suggestions').hidden=view!=='map';
  $('stage').dataset.view=view;
}
function overlay(){return innerWidth<1200;}
function tight(){return innerWidth<970;}
function setInspector(visible){
  $('inspector').hidden=!visible;
  $('main').classList.toggle('inspecting',visible);
  $('inspect-toggle').setAttribute('aria-pressed',String(visible));
  $('scrim').hidden=!(visible&&overlay());
}
function closePanels(){
  $('main').classList.remove('browsing');$('scrim').hidden=true;
  if(overlay())setInspector(false);
}
function selectNode(selection,reveal=true){
  state.sel=selection;
  graph.focus(selection);
  closePanels();paintInspector();
  for(const b of $('tree').querySelectorAll('[data-table]'))b.classList.toggle('active',b.dataset.table===selection.table);
  if(reveal)setInspector(true);
}
function paintTree(){
  const tree=$('tree');tree.replaceChildren();
  const needle=$('search').value.trim().toLowerCase();
  const groups=new Map();
  for(const t of state.info.tables){
    const fields=t.fields.filter(f=>(f.title+' '+f.name).toLowerCase().includes(needle));
    if(!fields.length&&!(t.title+' '+t.name).toLowerCase().includes(needle))continue;
    if(!groups.has(t.kind))groups.set(t.kind,[]);
    groups.get(t.kind).push([t,fields]);
  }
  for(const [key,items] of groups){
    const group=el('details','tree-group');group.open=true;
    group.append(el('summary','',icon('chevron',13),mark(items[0][0],'mini'),span(key),el('small','',items.length)));
    const children=el('div','children');
    for(const [t,matched] of items){
      const b=btn('',()=>{show('map');selectNode({table:t.name});},'tree-item','list');
      b.dataset.table=t.name;b.append(span(t.title));b.title=t.name;
      b.classList.toggle('active',state.sel.table===t.name);children.append(b);
      if(needle)for(const f of matched)children.append(btn(f.title,()=>{show('map');selectNode({table:t.name,field:f.name});},'tree-field'));
    }
    group.append(children);tree.append(group);
  }
  if(!groups.size)tree.append(el('p','muted','没有找到这个表或字段。'));
}
function groupLabel(result){
  const g=result.grouping;
  if(!g?.role||g.verified?.length!==1)return '';
  const suffix={code:'编码',display:'名称'}[g.verified[0]];
  return suffix?'按'+(g.scoped?'各自范围内的':'')+g.role+suffix+'分组':'';
}
function restoreRequest(item){
  // Never clobber a later draft. A resolved local query clears the composer,
  // so returning to an earlier clarification must also restore its question.
  const input=$('requirement');
  if(!input.value.trim()&&item.result.clarification){
    input.value=item.question;input.dispatchEvent(new Event('input'));
  }
}
function history(){
  $('clear').hidden=!state.history.length;
  const container=$('history-items');container.replaceChildren();
  for(const item of state.history){
    const b=btn('',()=>{if(state.busy)return;state.current=item;show('results');restoreRequest(item);paintResult(item);},
      'history-item',item.result.status==='candidate'?'history':'alert');
    const description=groupLabel(item.result)||(item.result.clarification?'待确认 · '+(item.result.clarification.role||item.question):'');
    b.append(span(description||item.question));b.title=description?description+'\n'+item.question:item.question;
    container.append(b);
  }
  if(!state.history.length)container.append(el('p','muted','查询后可在这里回看。'));
}
function pairs(rows){
  const box=el('dl','pairs-list');
  for(const [k,v] of rows)if(v!=null)box.append(el('dt','',k),el('dd','',v));
  return box;
}
function linkName(r){
  return titleOf(r.parent)+' → '+titleOf(r.child);
}
function linkButton(r,ref){
  const i=state.info.relations.indexOf(r);
  const label=ref?titleOf(r.parent===ref?r.child:r.parent):linkName(r);
  const b=btn('',()=>{$('dialog').close();selectNode({edge:i});},'link-line');
  b.classList.add(r.state);
  b.append(el('i'),span(label,'lv'),el('small','',r.cardinality||stateLabel(r)),icon('chevron',14));
  return b;
}
function allLinks(){
  const body=modal('数据关联');
  body.append(el('p','','只检查当前工作区声明过的编号。核对通过说明记录在本次数据里能找到唯一归属。'));
  if(!state.info.relations.length)body.append(el('p','note','没有可核对的编号关系。打开文件时可为有关联的编号指定相同含义。'));
  for(const r of state.info.relations)body.append(linkButton(r));
}
function paintInspector(){
  const p=$('inspector'),sel=state.sel,info=state.info;
  const edge=info.relations[sel.edge];
  const close=ib('关闭详情',()=>setInspector(false),'close');
  p.replaceChildren(el('div','bar',el('h2','',edge?'关联依据':sel.field?'字段详情':'表详情'),close));
  const body=el('div','ins-content');p.append(body);
  function sourceLink(id){
    return btn(titleOf(id),()=>selectNode({table:id}),'text-link','list');
  }
  function section(title,number=null){
    body.append(el('h3','rule-title',title,number!=null?el('small','',String(number)):null));
  }
  if(edge){
    const r=edge,ok=r.state==='verified';
    body.append(el('div','stamp '+r.state,icon(ok?'check':r.state==='declared'?'link':'alert',15),stateLabel(r)),
      el('h3','focus-title',linkName(r)));
    for(const [id,fields] of [[r.parent,r.right],[r.child,r.left]]){
      const t=tableOfId(id);
      body.append(sourceLink(id));
      for(const f of fields){
        const col=t.fields.find(c=>c.name===f);
        body.append(btn(col.title+' · '+col.name,()=>selectNode({table:id,field:f}),'path'));
      }
    }
    section('本次检查');
    body.append(pairs([['编号对应',r.cardinality],['父表编号唯一',r.unique==null?null:r.unique?'是':'否'],
      ['找到归属',r.total!=null?num(r.matched)+' / '+num(r.total)+' 条':null],
      ['未匹配',r.total!=null&&r.state!=='type_conflict'?num(r.total-r.matched)+' 条':null]]));
    const explanation={
      verified:'每条“'+titleOf(r.child)+'”记录都在“'+titleOf(r.parent)+'”中找到了唯一归属。编号含义由登记人提供。',
      declared:'已登记同一编号含义，当前权限不显示匹配统计。',
      incomplete:'有记录无法确认归属。当前不使用这条路径做跨表汇总，请核对缺失、重复或编号范围。',
      type_conflict:'两边的字段类型不一致，未把文本编号强行转为数字。请保留前导零并核对编码规则。'};
    body.append(el('p','note',explanation[r.state]));
  }else{
    const t=tableOfId(sel.table);if(!t)return;
    const fields=t.fields,r=info.relations.filter(r=>relation(r,t.name));
    const field=fields.find(f=>f.name===sel.field);
    if(field)body.append(sourceLink(t.name));
    body.append(el('div','focus',mark(t,'big'),el('div','',el('h3','focus-title',field?.title||t.title),
      el('code','',field?.name||t.name))));
    if(field){
      body.append(pairs([['原始类型',field.kind],['用途',fieldKind(field)],['编号范围',field.scope],['来源',t.kind]]));
      const involving=r.filter(item=>(item.parent===t.name?item.right:item.left).includes(field.name));
      section('使用此字段的关联',involving.length);
      for(const item of involving)body.append(linkButton(item,t.name));
      if(!involving.length)body.append(el('p','muted','此字段未参与已登记的跨表关联。'));
      if(local&&info.max_rows)body.append(btn('用这个字段分组',()=>buildMeasure(info,sel,execute),'secondary full','sliders'));
    }else{
      body.append(pairs([['来自',t.kind],['记录',t.rows==null?'未开放行数':num(t.rows)+' 行'],['数据版本',t.version?el('code','',t.version):null]]));
      if(info.sample_rows)body.append(btn('查看来源记录',()=>sample(t),'secondary full','list'));
      section('字段',fields.length);
      const fieldsEl=el('div','icolumns');
      for(const f of fields){
        const b=btn('',()=>selectNode({table:t.name,field:f.name}),'field-line');
        b.append(f.primary?icon('key',15):f.scope?icon('link',15):span({number:'#',integer:'#',boolean:'T/F',text:'Aa'}[f.kind],'t-symbol'),
          span(f.title,'lv'),el('small','',fieldKind(f)));
        b.title=f.name;fieldsEl.append(b);
      }
      body.append(fieldsEl);
      section('直接关联',r.length);
      for(const item of r)body.append(linkButton(item,t.name));
      if(!r.length)body.append(el('p','muted','暂时没有已声明的关系。'));
    }
    if(field&&info.sample_rows)body.append(btn('查看这列的上下文',()=>sample(t,field),'secondary full','list'));
  }
  p.append(el('footer','',icon('lock',14),info.example?'合成示例 · 原始表只读':'原始表只读 · '+info.purpose));
}
async function sample(t,field){
  const area=modal(t.title+' · 来源记录','wide');
  area.append(el('p','','正在核对版本…'));
  try{
    const r=await api(qualified(state.info.id)+'/sample',{table:t.name,snapshot:state.info.snapshot});
    const table=tableOf(r.columns.map(c=>t.fields.find(f=>f.name===c).title),r.rows);
    if(field){
      const k=r.columns.indexOf(field.name);
      for(const row of table.querySelectorAll('tr'))row.cells[k]?.classList.add('chosen');
      requestAnimationFrame(()=>table.querySelectorAll('th')[k]?.scrollIntoView({block:'nearest',inline:'center'}));
    }
    const stage=t.projection?'按登记编号预汇总后':'本次读取';
    area.replaceChildren(el('p','',t.kind+' · '+stage+'的前 '+r.rows.length+' 行 · 只含获准查看的列'),table,
      el('p','muted','来源版本 '+t.version+'。这里展示导入后的列，查看本身不会确认任何业务定义。'));
  }catch(e){area.replaceChildren(el('p','error',e.message));}
}
function listPage(){
  const data=state.info;
  const list=$('list');list.replaceChildren(el('h1','','数据表'),
    el('p','muted','选择表名查看字段、来源和参与的关联。'));
  const rows=data.tables.map(t=>{
    const b=btn('',()=>selectNode({table:t.name}),'table-name');
    b.append(mark(t),el('span','',el('b','',t.title),el('code','',t.name)));
    return [b,t.kind,num(t.rows),t.fields.length,data.relations.filter(r=>relation(r,t.name)).length,
            btn('定位',()=>{show('map');selectNode({table:t.name},!overlay());},'text-link','map')];
  });
  list.append(tableOf(['表','类型','行数','字段','关联','关系图'],rows,'table-list'));
}
function emptyResults(){
  const b=btn('回到关系图',()=>show('map'),'secondary','map');
  $('workspace-response').replaceChildren(el('div','empty',icon('bars',32),el('h2','','还没有查询记录'),
                          el('p','muted','在下方输入问题，结果将在这里展示。'),b));
}
function clarify(item,box){
  const r=item.result,q=r.clarification,category=r.reason==='category_definition_needed';
  box.append(el('strong','clarify',q.question),el('p','',q.context),el('p','',q.impact));
  if(q.examples?.kind==='authorized_snapshot'){
    const x=q.examples;
    const details=el('details','sample workspace-evidence',el('summary','','查看来源记录 · '+x.rows.length+' 条'),
      el('p','muted',x.source+' · 本次导入快照 '+cut(x.snapshot,10)+' · 仅显示获准的列'),
      tableOf(x.columns,x.rows),el('small','','此处仅供辨认。查看不会确认口径。'));
    box.append(details);
  }
  const actions=el('div','answers');
  for(const f of q.options){
    const label=category?(f==='code'?'按登记编码分组':'按显示名称分组'):'用 '+f+' 计算';
    const answer=category?{grouping:{representation:f,revision:q.revision}}:{calendar:{field:f,revision:q.revision}};
    actions.append(btn(label,()=>{
      if($('requirement').value.trim()!==item.question){
        const alert=$('alert');
        alert.hidden=false;alert.textContent='输入内容有变化，请重新提交问题，或恢复原问题再选择。';
        return;
      }
      $('alert').hidden=true;
      execute(item.question,null,{...item.answers,...answer});
    },'primary'));
  }
  actions.append(btn('暂时不确定',()=>{
    actions.replaceChildren(el('p','muted','已保留这条问题，核实后可从最近查询重新打开。'));
  },'secondary'));
  const alert=el('p','caution');alert.id='alert';alert.hidden=true;alert.setAttribute('role','alert');
  box.append(actions,alert,el('small','muted',q.guidance));
}
function formatMetric(str){
  if(typeof str!=='string'||! /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/.test(str))return str;
  const [whole,part]=str.split('.');
  const grouped=whole.replace(/\B(?=(\d{3})+(?!\d))/g,',');
  return part?grouped+'.'+part:grouped;
}
function averageCell(value){
  // Fixed-point display only. The stored answer, copyable original and JSON
  // export all keep the incoming decimal. Never pass identifiers through Number.
  const match=/^(-?)(0|[1-9]\d{0,30})\.(\d{5,})$/.exec(value);
  if(!match)return value;
  const [,sign,whole,part]=match;
  const milli=BigInt(whole+part.slice(0,3))+(part[3]>='5'?1n:0n);
  if(!milli||!/[1-9]/.test(part.slice(3)))return value;
  const digits=String(milli).padStart(4,'0');
  return sign+digits.slice(0,-3)+'.'+digits.slice(-3);
}
function answerSummary(box,r){
  const v=r.verification;
  if(v?.method!=='population_index'||r.truncated||r.rows.length!==1)return;
  const values=Object.fromEntries(r.columns.map((name,i)=>[name,Number(r.rows[0][i])]));
  const total=values.parents,missing=values.parents_without_events;
  if(!(total>0&&Number.isSafeInteger(total)&&Number.isSafeInteger(missing)&&missing>=0&&missing<=total))return;
  const share=missing/total*100,bar=el('i');
  bar.style.width=share+'%';
  const ratio=share!==0&&share<.05?'<0.1%':share<100&&share>=99.95?'>99.9%':share.toFixed(1)+'%';
  box.append(el('div','cohort-line',el('strong','',num(missing)),span('条'+titleOf(v.base)+'没有'+titleOf(v.detail)),
             span('占 '+ratio,'fraction')),el('div','cohort-strip',bar));
}
function ledgerHeader(box,r,headers){
  // Sum the verified, fixed-scale strings without a binary floating-point round trip.
  // Never turn the first N visible groups into a total.
  const v=r.verification;
  if(r.truncated||r.rows.length!==v.groups||!r.rows.length)return;
  function total(k){
    const cents=r.rows.reduce((value,row)=>value+BigInt(row[k].replace('.','')),0n);
    const digits=(cents<0n?-cents:cents).toString().padStart(3,'0');
    return formatMetric((cents<0n?'-':'')+digits.slice(0,-2)+'.'+digits.slice(-2));
  }
  const unit=v.unit==='hundredths'?'元':'主单单位';
  const formula=el('span','balance-math',span(headers[2]+' '+total(2)),span(v.operation==='subtract'?'−':'+'),
                   span(headers[3]+' '+total(3)));
  box.append(el('div','balance-sum',el('div','',span('全部'+headers[0]+' · '+headers[4]+'（'+unit+'）'),
             el('strong','',total(4))),formula));
}
function ledgerList(headers,rows){
  const stack=el('div','balance-lines');
  stack.append(el('div','balance-caption',span(headers[0]+' · 单数'),span(headers[4])));
  for(const row of rows){
    const head=el('summary','',el('span','',span(row[0]),span(formatMetric(row[1])+' 单','muted')),
                  el('strong','',formatMetric(row[4])));
    stack.append(el('details','',head,pairs([[headers[2],formatMetric(row[2])],[headers[3],formatMetric(row[3])]])));
  }
  return stack;
}
function coverageSummary(r){
  const v=r.verification;
  if(r.truncated||!r.rows.length||r.rows.length!==v.groups)return null;
  const [first,second]=v.details.map(titleOf);
  const sums=Array(7).fill(0);
  for(const row of r.rows)row.slice(-7).forEach((t,i)=>sums[i]+=Number(t));
  const [n,a,b,both,neither]=sums;
  if(!n||sums.some(x=>!Number.isSafeInteger(x))||n!==a+b-both+neither)return null;
  const strip=el('div','coverage-strip');
  strip.setAttribute('aria-hidden','true');
  const legend=el('div','coverage-values');
  for(const [caption,count] of [['两者都有',both],['仅有'+first,a-both],['仅有'+second,b-both],['两者都没有',neither]]){
    const segment=el('i');
    segment.style.flex=String(count)+' 1 0';
    strip.append(segment);
    const pct=(100*count/n).toFixed(1)+'%';
    legend.append(el('div','',el('span','',el('i'),caption),el('strong','',num(count)),el('small','',pct)));
  }
  return el('section','coverage-summary',strip,legend);
}
function coverageList(headers,rows){
  const grouped=headers.length===8,stack=el('div','balance-lines coverage-lines');
  if(grouped)stack.append(el('div','balance-caption',span(headers[0]),span('两者都有 / 总计')));
  for(const row of rows){
    const cells=row.slice(-7),names=headers.slice(-7);
    const values=pairs(cells.map((val,i)=>[names[i],formatMetric(val)]));
    if(!grouped){stack.append(values);continue;}
    const title=el('summary','',span(row[0]),el('strong','',formatMetric(cells[3])+' / '+formatMetric(cells[0])));
    stack.append(el('details','',title,values));
  }
  return stack;
}
function paintResult(item){
  const box=$('workspace-response'),r=item.result;
  $('results').scrollTop=0;
  const again=btn('调整',()=>{if(item.plan)buildMeasure(state.info,state.sel,execute,item.plan);else put(item.question);},'secondary','sliders');
  if(r.clarification){
    const name=r.reason==='category_definition_needed'?'确认分组方式':'确认统计日期';
    const head=el('div','result-head',el('h1','',name),again);
    box.replaceChildren(head,el('details','original',el('summary','','查看原问题'),el('p','',item.question)));
    clarify(item,box);return;
  }
  const ledger=r.verification?.method==='ledger_index';
  const paired=r.verification?.method==='paired_population_index';
  const grouping=groupLabel(r);
  const title=ledger?'按'+r.display_columns[0]+'核对'+titleOf(r.verification.base):
      paired?r.verification.details.map(titleOf).join('与')+'的覆盖情况':item.question;
  box.replaceChildren(el('div','result-head',el('h1','',title),again));
  const scope=r.verification?.population_filter;
  if(scope)box.append(el('p','population-bound','仅统计「'+titleOf(scope.source)+'」中'+scope.label+'为「'+scope.value+'」的记录。'));
  if(ledger||paired){
    const basis=el('details','original',el('summary','','查看计算条件'),el('p','',item.question));
    box.append(basis);
    if(ledger)ledgerHeader(box,r,r.display_columns);
    else {
      const overview=coverageSummary(r);
      if(overview)box.append(overview);
    }
  }
  if(r.status!=='candidate'){
    const retry=()=>{put(item.question);if(r.reason==='snapshot_changed')load(state.info.id);};
    box.append(el('strong','status caution',icon('alert'),r.status==='review'?'还需要确认':'计算已暂停'),
      el('p','',r.message||'本次没有足够证据，请核对条件。'),
      btn(r.reason==='snapshot_changed'?'刷新后再核对':'修改问题',retry,'secondary','return'));
    if(local&&state.info.max_rows)
      box.append(btn('改用指标选择',()=>buildMeasure(state.info,state.sel,execute),'text-link','sliders'));
    return;
  }
  const label={query:'单表查询',investigate:'跨库核对',build:'数据集检查',seek:'关联发现',fuse:'实体融合',
               clean:'清理建议',link:'实体匹配',curate:'样本质量'}[r.operation]||'完成计算';
  const v=r.verification,n=r.total_rows??r.counts?.rows??r.rows.length;
  const summary=(r.checklist?'配套核对':ledger?'主单与明细':label)+' · '+num(n)+' 行 · '+(r.columns.length||r.counts?.columns||0)+' 列 · '+r.inputs.length+' 个来源';
  box.append(el('strong','status',icon('check',17),summary));
  if(r.checklist){
    const c=r.checklist;
    box.append(el('p','proven','共 '+num(c.documents)+' 张单据，'+num(c.checked_sets)+' 张匹配到明确要求。其中 '+num(c.missing)+' 项未列出。'),
      el('p','note','仅核对同单清单。未匹配到的条款、例外、退货或数量没有结论，不能据此审批。'));
  }
  if(v)box.append(el('p','proven',icon('shield',16),
    (v.input_rows===v.accepted?'共统计 '+num(v.input_rows)+' 条记录。':
      '从 '+num(v.input_rows)+' 条记录中筛出 '+num(v.accepted)+' 条。')+
      '已独立复算 '+num(v.cells)+' 个单元格，结果一致。'));
  if(r.event_window)box.append(el('p','proven','从 '+r.event_window.anchor+' 起算 '+num(r.event_window.stop_minute)+' 分钟，含起点，不含终点。'));
  if(ledger){
    const conditions=[item.plan?.parent_filter,item.plan?.detail_filter].flatMap((f,i)=>{
      if(!f)return [];
      const table=tableOfId(i?v.detail:v.base);
      const name=table.fields.find(k=>k.name===f.field)?.title||f.field;
      return [name+'为「'+f.value+'」'];
    });
    if(conditions.length)box.append(el('p','proven',conditions.join('，')+'。'));
    box.append(el('p','muted','计入 '+num(v.entries)+' 条明细。保留了 '+num(v.zero_detail)+' 张没有符合条件明细的主单。'));
  }
  if(grouping){
    const g=r.grouping,byCode=g.verified[0]==='code';
    const basis={answer:'采用你本次确认的口径',request:'根据原问题',measured:'已核对本次记录的编码和名称'}[g.basis];
    const change=g.relation==='code_refines_display'?(byCode?'同名的不同编码分别统计。':'不同编码按相同名称合并统计。'):
      g.relation==='display_refines_code'?(byCode?'同一编码的多个名称合并统计。':'同一编码的不同名称分别统计。'):'';
    box.append(el('p','proven',el('strong','',grouping),'。'+(basis?basis+'。':'')+change));
  }
  if(r.population_filter?.phrase)box.append(el('p','proven','已核对筛选范围，仅计入'+r.population_filter.phrase+'。'));
  if(r.repairs?.includes('explicit_review_replacement'))box.append(el('p','proven','模型复核后撤回初稿，已重新检查并执行修订后的查询。'));
  if(r.inspection?.notice)box.append(el('p',r.inspection.symmetric_prior?'proven caution':'proven',r.inspection.notice));
  const headers=r.display_columns||r.columns;
  answerSummary(box,r);
  const canPlot=!r.truncated&&n===r.rows.length&&n>1&&headers.length===2&&
    ['count','distinct'].includes(v?.function)&&r.rows.every(row=>/^\d+$/.test(row[1])&&Number.isSafeInteger(Number(row[1])));
  const largest=canPlot?Math.max(...r.rows.map(row=>Number(row[1]))):0;
  let compact=false;
  const exact=/保留.{0,5}位|精确|原值|不舍入|decimal places|precision/i.test(item.question);
  const values=r.rows.map(row=>row.map((val,j)=>{
    if(grouping&&!exact&&/^(?:平均|均值|(?:mean|avg)(?:\b|_))/i.test(headers[j])&&typeof val==='string'){
      const short=averageCell(val);
      if(short!==val){
        compact=true;
        const cell=btn(short,()=>{
          const full=cell.getAttribute('aria-pressed')!=='true';
          cell.textContent=full?val:short;cell.setAttribute('aria-pressed',String(full));
        },'metric exact-average');
        cell.title=val;cell.setAttribute('aria-pressed','false');
        return cell;
      }
    }
    if(paired)return j>=row.length-7?formatMetric(val):val;
    if(ledger&&j>0&&j<row.length-1)return formatMetric(val);
    if(!v||j!==row.length-1)return val;
    const cell=btn(formatMetric(val),()=>notify(val),'metric');cell.title=val;
    if(!largest)return cell;
    const bar=el('i');bar.style.width=(Number(val)/largest*100)+'%';
    const track=el('span','track',bar);track.setAttribute('aria-hidden','true');
    return el('span','compared',track,cell);
  }));
  if(headers.length){
    const result=tableOf(headers,values,'data-grid'+(largest?' with-bars':n===1?' big':''));
    if(paired)box.append(el('div','balance-rows coverage-rows',result,coverageList(headers,r.rows)));
    else if(ledger)box.append(el('div','balance-rows',result,ledgerList(headers,r.rows)));
    else box.append(result);
    const refined=!!v&&r.rows.some(row=>formatMetric(row.at(-1))!==row.at(-1));
    if(compact)box.append(el('small','hint','较长的均值显示至小数点后三位。点击数值可查看原值，保存预览时保留完整精度。'));
    if(refined&&!ledger&&!paired)box.append(el('small','hint','数值已加千位分隔符。点击数值可查看未分隔的结果。'));
    if(r.truncated)box.append(el('p','note','当前仅预览前 '+r.rows.length+' 行，结果不完整。'));
    if(local&&r.rows.length){
      const actions=el('div','result-actions',btn('保存候选预览',()=>{
        save('nexus-preview-'+cut(r.message_id,8)+'.json',
             JSON.stringify({question:item.question,plan:item.plan||undefined,...r},null,2));
      },'secondary','download'),span('本地 JSON · 未发布','muted'));
      box.append(actions);
    }
  }else box.append(el('p','muted','当前权限没有开放行预览。'));
  const details=el('details','trace',el('summary','','计算依据与数据版本'));
  details.open=true;
  const items=el('div','origin');
  for(const s of r.inputs){
    if(!tableOfId(s))continue;
    const b=btn('',()=>{show('map');selectNode({table:s});},'source-pill');
    b.append(mark(tableOfId(s),'mini'),span(titleOf(s)),el('code','',r.versions?.[s]||''));items.append(b);
  }
  details.append(items);
  if(r.checklist){
    details.append(el('p','muted','使用 '+r.checklist.articles+' 篇原文，提取 '+r.checklist.requirements+' 条明确要求。按完整单据编号复核 '+num(r.checklist.matched_lines)+' 条明细。'));
  }else if(ledger){
    details.append(el('p','muted','按 '+v.keys+' 个编号字段汇总「'+titleOf(v.detail)+'」，再与「'+titleOf(v.base)+'」逐单核对。'+
      (v.unit==='hundredths'?'明细由分换算为元。':'明细与主单使用相同单位。')+'每张主单只计一次。'));
  }else if(paired){
    details.append(el('p','muted','以「'+titleOf(v.base)+'」为准，将'+v.details.map((id,i)=>
       '「'+titleOf(id)+'」的 '+num(v.detail_rows[i])+' 条明细').join('和')+
       '分别按完整编号汇总，再逐条核对。没有明细的记录也保留。'));
  }else if(item.plan?.filters){
    details.append(el('p','muted','统计起点 · '+titleOf(item.plan.base)+'。限定条件 '+item.plan.filters.length+' 项。'));
  }else if(v?.base){
    const labels=(v.filter_fields||[]).map(c=>{
      const [t,key]=c.split('.');
      return tableOfId(t)?.fields.find(f=>f.name===key)?.title||c;
    });
    details.append(el('p','muted','统计对象 · '+titleOf(v.base)+(labels.length?'，筛选字段 · '+labels.join('、'):'')+'。'));
  }
  if(r.rules?.length)details.append(el('p','','使用了 '+r.rules.length+' 项已确认的字段规则。'));
  for(const path of v?.paths||[])details.append(el('p','muted','核对了 '+path.alternatives+' 条路径，完整编号来源一致。使用 '+path.path.map(titleOf).join(' → ')+'。'));
  details.append(pairs([['计算方式',r.engine==='model'?(r.model||'模型接口')+' · '+r.model_calls+' 次模型请求':'本地执行 · 未调用模型'],
    ['记录号',el('code','',cut(r.message_id,16))],['用途',state.info.purpose],['数据状态','未写入原表 · 未发布']]));
  box.append(details);
}
function put(text){
  const input=$('requirement');input.value=text;input.dispatchEvent(new Event('input'));
  input.focus();input.setSelectionRange(text.length,text.length);
}
async function execute(question,measurement=null,answers={}){
  if(state.busy||!state.info)return;
  if(!question||question.trim().length<3){notify('请补充统计对象和条件。');$('requirement').focus();return;}
  const info=state.info;
  const req={requirement:question,revision:info.revision,snapshot:info.snapshot,...answers};
  if(measurement)req.measurement=measurement;
  setBusy(true);show('results');
  const box=$('workspace-response');
  box.replaceChildren(el('h1','',question),el('p','muted','正在读取本次授权版本，核对字段和关联…'),el('div','progress'));
  let result;
  try{
    result=await api(qualified(info.id)+'/question',req);
  }catch(e){
    result={status:'blocked',message:e.message,reason:e.message.includes('刷新')?'snapshot_changed':'transport'};
  }finally{setBusy(false);}
  if(info!==state.info)return;
  const item=state.current={question,plan:measurement,answers,result};
  state.history.unshift(item);state.history.length=Math.min(16,state.history.length);
  if(result.clarification){
    const input=$('requirement');
    input.value=question;input.dispatchEvent(new Event('input'));input.blur();
  }else if(result.status==='candidate'&&local){
    $('requirement').value='';$('requirement').dispatchEvent(new Event('input'));
  }
  paintResult(item);history();
}
function settings(){
  const body=modal('当前连接');
  const s=state.info;if(!s)return;
  body.append(pairs([['工作区',s.title],['使用范围',s.example?'合成示例':s.purpose],
    ['执行方式',s.engine==='model'?'本机接口，可转发到外部服务':'离线计算'],['结果预览',s.max_rows+' 行'],
    ['来源记录',s.sample_rows?s.sample_rows+' 行':'未开放'],['数据版本',el('code','',cut(s.snapshot,16))]]));
  body.append(el('p','muted','计算记录只保留在当前页面。结束本机进程后，启动链接失效。'));
  if(state.actor.can_import)
    body.append(btn('打开 CSV 或 TSV',files,'primary','plus'));
  body.append(btn('连接 Agent',()=>help(state,true,api),'secondary','plug'));
  body.append(btn('结束本机服务',()=>{
    const area=modal('结束本机服务？');
    area.append(el('p','','本机窗口会断开连接。临时文件和当前页面的查询记录会被清除。原文件和已保存的配置不受影响。'));
    if(state.config)area.append(btn('先保存连接配置',()=>save('workspace.json',JSON.stringify(state.config,null,2)),'secondary','download'));
    area.append(el('div','actions',btn('取消',()=>$('dialog').close(),'secondary'),btn('确认结束',async()=>{
      try{
        await api('/v1/end',{confirm:'end_local_session'});
        bearer='';try{sessionStorage.removeItem('nx-local');}catch{}
        $('dialog').close();document.body.replaceChildren(el('section','ended',
          el('h1','','本机服务已结束'),el('p','muted','现在可以关闭这个标签页。再次使用时，请重新打开 Nexus。')));
      }catch(e){area.append(el('p','error',e.message));}
    },'primary')));
  },'text-link'));
}
async function applyFiles(data){
  state.actor=await api('/v1/session');
  state.config=state.actor.registration||null;
  $('to-demo').hidden=!state.actor.separate;$('save-config').hidden=!state.config;
  await load('local',true,data?.info);
}
function files(){
  if(state.busy)return;
  closePanels();importFiles(api,applyFiles,state.actor.picker);
}
function applyTheme(mode){
  document.documentElement.dataset.theme=mode;
  $('light').replaceChildren(icon(mode==='light'?'moon':'sun'));
  $('light').title=mode==='light'?'切换深色':'切换浅色';
}
function bootstrap(){
  let mode='dark';
  try{mode=localStorage.getItem('nexus-display')==='light'?'light':'dark';}catch{}
  applyTheme(mode);
  change('light',()=>{
    const next=document.documentElement.dataset.theme==='light'?'dark':'light';
    applyTheme(next);try{localStorage.setItem('nexus-display',next);}catch{}
  });
  change('sidebar-toggle',()=>{
    if(!state.info)return;
    if(tight()){
      const desired=!$('main').classList.contains('browsing');closePanels();
      $('main').classList.toggle('browsing',desired);$('scrim').hidden=!desired;
    }else $('main').classList.toggle('collapsed');
  });
  change('scrim',closePanels);$('sidebar').querySelector('.mobile-close').onclick=closePanels;
  change('help',()=>help(state,false,api));
  change('agent',()=>{closePanels();help(state,true,api);});
  change('open-auth',()=>local?settings():connect());
  change('refresh',()=>load(state.info.id));
  change('inspect-toggle',()=>setInspector($('inspector').hidden));
  change('import',files);
  change('save-config',()=>{
    if(state.config)save('workspace.json',JSON.stringify(state.config,null,2));
    notify('把配置放到原文件同一目录。配置包含列名，不含数据行。');
  });
  change('to-demo',async()=>{
    if(state.busy)return;
    try{await api('/v1/files/close',{});await applyFiles(null);}catch(e){notify(e.message);}
  });
  change('examples',()=>askExamples(state.info,put));
  change('measure',()=>buildMeasure(state.info,state.sel,execute));
  change('clear',()=>{
    if(state.busy)return;
    state.history=[];state.current=null;history();emptyResults();
  });
  for(const b of document.querySelectorAll('[data-view]'))b.onclick=()=>show(b.dataset.view);
  $('identity-dialog').querySelector('.close').onclick=()=>$('identity-dialog').close();
  $('identity-form').onsubmit=async e=>{
    e.preventDefault();
    const error=$('auth-error');error.textContent='';
    try{await enter($('token').value.trim());}catch(e){error.textContent=e.message;}
  };
  $('search').oninput=paintTree;
  $('workspace-select').onchange=e=>load(e.target.value,true);
  $('compose').onsubmit=e=>{e.preventDefault();execute($('requirement').value.trim());};
  $('requirement').oninput=e=>{
    const t=e.target;t.style.height='auto';t.style.height=Math.min(105,t.scrollHeight)+'px';
    if($('alert'))$('alert').hidden=true;
  };
  $('requirement').onkeydown=e=>{
    if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();$('compose').requestSubmit();}
  };
  document.addEventListener('keydown',e=>{
    if(document.querySelector('dialog[open]')||!state.info)return;
    if(e.key==='Escape')closePanels();
    if(e.target.closest('input,textarea,select'))return;
    if(e.key==='/'&&!e.ctrlKey&&!e.metaKey){
      e.preventDefault();if(tight()&&!$('main').classList.contains('browsing'))$('sidebar-toggle').click();
      $('main').classList.remove('collapsed');$('search').focus();
    }
  });
  for(const width of [969,1199]){
    matchMedia('(max-width:'+width+'px)').addEventListener('change',()=>{
      if(!state.info)return;closePanels();setInspector(!overlay());$('main').classList.remove('collapsed');
    });
  }
  const fragment=new URLSearchParams(location.hash.slice(1));
  const secret=fragment.get('local');
  if(secret)window.history.replaceState(null,'',location.pathname);
  let saved=secret;
  try{
    if(secret)sessionStorage.setItem('nx-local',secret);
    if(!saved)saved=sessionStorage.getItem('nx-local');
  }catch{}
  if(!saved){
    welcome('连接数据工作区','使用组织凭据查看已授权的数据表和跨表关系。',connect,'连接工作区');
    return;
  }
  local=true;
  enter(saved).catch(e=>welcome('未能连接本机服务',e.message+' 请使用本次启动时的完整链接。',()=>location.reload(),'重试'));
}
bootstrap();
