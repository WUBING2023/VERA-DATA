import {$,el,span,btn,ib,icon,modal,tableOf,notify,save,num} from './studio-core.js';

const control=(name,node)=>el('label','control',span(name),node);
function select(entries,selected){
  const input=el('select');
  for(const [key,text] of entries)input.add(new Option(text,key));
  if(selected!=null&&entries.some(([k])=>k===selected))input.value=selected;
  return input;
}
function list(title,copy,code){
  const row=el('section','tip',el('h3','',title),el('p','',copy));
  if(code){
    const block=el('div','snippet',el('code','',code),ib('复制命令',async()=>{
      try{await navigator.clipboard.writeText(code);notify('已复制命令');}
      catch{notify('请选中命令并复制。');}
    },'copy'));
    row.append(block);
  }
  return row;
}
function connection(area,state,api){
  const info=state.info;
  area.append(el('p','','你的 Agent 负责理解问题，Nexus 在本机读表和核对结果。无需再给 Nexus 配置模型密钥。'));
  if(state.actor.imported){
    area.append(list('先保存连接配置','这次用的是临时副本。把 workspace.json 放到原文件所在目录。用「接入数据 → 打开已有配置」重新打开，再生成 Agent 配置。也可以把它拖到 Nexus.exe 上。'));
    if(state.config)area.append(btn('保存连接配置',()=>save('workspace.json',JSON.stringify(state.config,null,2)),'primary','download'));
    area.append(list('也可以在终端打开','示例允许预览 6 行结果，请把路径换成你的连接配置。','.\\Nexus.cmd open --config "D:\\我的数据\\workspace.json" --preview 6'));
    return;
  }
  const format=select([['codex','Codex · TOML'],['powershell','Codex · PowerShell 命令'],['json','通用 MCP · JSON']]);
  const preview=select([['0','仅共享目录'],...Array.from({length:info.max_rows},(_,i)=>[''+(i+1),'每次最多 '+(i+1)+' 行结果'])]);
  const consent=el('input');consent.type='checkbox';
  const agree=el('label','check consent',consent,'我同意将目录和所选预览范围分享给这个 Agent');
  const code=el('textarea','config-text');code.readOnly=true;code.spellcheck=false;
  code.setAttribute('aria-label','Agent 配置');
  const error=el('p','error');error.setAttribute('role','alert');
  const copied=el('small','muted');
  const copy=btn('复制配置',async()=>{
    try{await navigator.clipboard.writeText(code.value);copied.textContent='已复制';}
    catch{code.focus();code.select();copied.textContent='已选中，请手动复制';}
  },'primary','copy');
  const next=el('p','muted');
  const reply=el('div','config-reply',next,code,el('div','actions',copied,copy));
  let serial=0;
  function clear(){
    serial++;code.value='';copied.textContent=error.textContent='';
    reply.hidden=true;create.hidden=false;create.disabled=!consent.checked;
  }
  const create=btn('生成配置',async()=>{
    if(!consent.checked)return;
    const which=++serial;create.disabled=true;
    try {
      const response=await api('/v1/agent-config',{revision:info.revision,kind:format.value,
                                                 preview:Number(preview.value),share_schema:true});
      if(which!==serial||!consent.checked||!area.isConnected)return;
      code.value=response.text;
      next.textContent=format.value==='codex'?'将下面这段合并到 Codex 的 config.toml，保留原有配置。若已有同名条目，请更新它。':
        format.value==='powershell'?'适用于已安装 Codex CLI 的 Windows。先用 codex mcp list 确认没有同名连接，核对路径后在 PowerShell 执行。已有 nexus 时请改用 TOML。':
        '把 nexus 这一项合并到客户端的 mcpServers。请勿覆盖已有连接。';
      reply.hidden=false;create.hidden=true;
      reply.scrollIntoView({block:'nearest'});
    }catch(e){if(which===serial)error.textContent=e.message;}
    finally{if(which===serial)create.disabled=false;}
  },'primary','code');
  format.onchange=consent.onchange=clear;
  preview.onchange=()=>{consent.checked=false;clear();};
  clear();
  const total=info.tables.reduce((s,t)=>s+t.fields.length,0);
  area.append(el('div','connection-id',icon('db'),el('b','',info.title),span(info.tables.length+' 张表 · '+total+' 个字段','muted')),
    el('div','pairs',control('使用的客户端',format),control('允许返回的结果',preview)),
    el('p','muted',state.actor.synthetic?'本次只连接合成示例。':'本次使用当前已登记的表和字段。配置中含本机路径，请勿公开。'),
    el('p','note','若 Agent 使用云模型，服务商可能收到表名、列名和计算结果。每次请求的行数限制无法替代脱敏。'),
    agree,error,el('div','actions',create),reply,
    list('连接后试一试',Number(info.max_rows)>0?'重载客户端。仅共享目录时可以问有哪些表。允许预览后，再向它提出统计问题。':'重载客户端后，让它核对目录。'),
    el('p','mcp-example','先调用 nexus_catalog，告诉我有哪些表，可以通过什么编号关联。'));
  if(info.questions.length)area.append(el('p','mcp-example','再用 Nexus '+info.questions[0]+'，列出来源和核对依据。'));
  const skill=el('details','tip',el('summary','','搭配 Skill 使用'),
    el('p','','MCP 提供本机工具。随包的 nexus-data 技能告诉 Agent 如何选工具、检查重复计数和说明结果。两者可以分开配置。'),
    list('可选安装','把解压目录中 skills 下的 nexus-data 文件夹放到客户端的技能目录。如果使用 Codex，也可在解压目录里运行下方命令。已有同名技能时不会覆盖。',
         '.\\Nexus.cmd skill --out "$env:USERPROFILE\\.agents\\skills"'));
  area.append(skill);
}
export function help(state,agents=false,api=null){
  const local=state.actor?.standalone;
  const area=modal(agents?'连接 Agent':'如何使用 Nexus',agents?'connect-dialog':'');
  const launch='.\\Nexus.cmd';
  if(agents){
    if(!local||!state.info||!api){
      area.append(list('使用本地程序','浏览器登录不会把组织权限转给 Agent。请让管理员单独登记工作区和允许的字段。'));
      return;
    }
    connection(area,state,api);
    return;
  }
  if(local){
    area.append(list('直接在本机提问','先选一条建议问题，或用「选择指标」指定统计对象和分组。基础汇总无需配置模型。'),
      list('接入自己的数据','点「接入数据」打开 CSV、TSV 或 SQLite。也可以把 SQLite 文件拖到 Nexus.cmd 上。要登记 PostgreSQL 或多库，运行下面的命令，把路径换成自己的新配置文件。',
        launch+' setup "D:\\我的数据\\workspace.json"'),
      list('打开已有配置','在「接入数据」中选择保存的 JSON。也可把它拖到 Nexus.exe 上，或在终端运行下方命令。需要预览原始列时，另加 --source-preview 3。',
        launch+' open --config workspace.json --preview 10'),
      list('接入模型','配置 NEXUS_MODEL_BASE_URL、NEXUS_MODEL 和 NEXUS_MODEL_API_KEY，启动时加 --local-model。只支持本机回环地址。本机代理可能把问题和授权目录转发到外部服务，请先确认数据去向。'),
      btn('连接 Agent',()=>help(state,true,api),'secondary','plug'));
  }else{
    area.append(list('登录组织工作区','请使用管理员发给你的 Nexus 访问凭据。可用的数据、用途与预览范围由管理员登记。'),
      list('使用数据','在关系图查看编号能否对上，再提出问题。统计口径不明确时，先确认分组或时间依据。'),
      list('复核和交付','当前页面只提供候选结果。需要审核或发布时，进入治理与审批。'));
    const link=el('a','secondary','治理与审批');link.href='/workspace?advanced=1';area.append(link);
  }
}
export function askExamples(data,set){
  const area=modal('从一个问题开始');
  if(!data.questions.length){
    area.append(el('p','','本次未开放自动建议。请按已授权的字段和用途提问。'));return;
  }
  area.append(el('p','','以下问题根据当前可用的表和字段生成。选择后可以改写。'));
  for(const q of data.questions){
    const b=btn(q,()=>{$('dialog').close();set(q);},'question-line');b.append(icon('arrow'));area.append(b);
  }
}
function matchingPanel(api,output,blocks,data,grants){
  const status=el('p','muted'),items=el('div','match-list');
  const name=([i,c])=>data.files[i].name.slice(0,-4)+' · '+data.files[i].columns[c];
  const input=([i,c])=>blocks[i][c];
  const shape=()=>JSON.stringify(grants().map(f=>f.columns));
  let epoch=0;
  const reset=()=>{epoch++;items.replaceChildren();status.textContent='';find.disabled=false;};
  output.oninput=reset;
  const find=btn('查找可关联的编号',async()=>{
    reset();
    const stamp=shape(),version=epoch,files=grants();
    if(files.some(f=>!f.columns.length)){
      status.textContent='请为每张表勾选至少一列。';return;
    }
    find.disabled=true;status.textContent='正在核对已选列…';
    try{
      const r=await api('/v1/files/suggest',{files});
      if(version!==epoch||shape()!==stamp||!items.isConnected)return;
      status.textContent=(r.candidates.length?'只比较了编号取值。请按实际业务选择，再核对下方两列。':
        '未找到足够的单列证据。可手动填写相同的编号含义，联合编号需要勾选多列。')+
        (r.more?' 本次最多检查 8 个唯一列、列出 12 组候选。':'');
      for(const row of r.candidates){
        const label=name(row.detail)+' → '+name(row.directory);
        const summary=num(row.matched)+' / '+num(row.total)+' 行匹配 · 右表 '+num(row.directory_rows)+' 个编号均唯一';
        const a=input(row.directory),b=input(row.detail);
        const apply=btn('使用这对编号',()=>{
          if(version!==epoch||shape()!==stamp||!row.complete)return;
          const prefix='编号 '+(row.directory[0]+1)+'-'+(row.directory[1]+1);
          const taken=new Set(blocks.flat().map(k=>k.role.value.trim()));
          let role=prefix,dupe=1;
          while(taken.has(role))role=prefix+'-'+(++dupe);
          a.unique.checked=true;a.role.value=b.role.value=role;
          for(const k of [a,b])k.role.closest('details').open=true;
          reset();
          status.textContent='已将 '+label+' 填为「'+role+'」。可继续编辑，打开后将重新核对全部记录。';
        },'secondary');
        items.append(el('div','match-choice',el('div','',el('b','',label),el('small','',summary)),
          row.complete?apply:span('有缺失，暂不关联','muted')));
      }
    }catch(e){if(version===epoch)status.textContent=e.message;}
    finally{if(version===epoch)find.disabled=false;}
  },'secondary','map');
  status.setAttribute('aria-live','polite');
  return el('section','match-panel',find,status,items);
}
export async function chooseDatabase(api,activate,source='desktop'){
  const area=modal('接入 SQLite','wide connect-sqlite');
  area.append(el('p','muted',source==='desktop'?'正在读取表名和字段名…':'请在系统窗口中选择数据库文件。'));
  let offer;
  try{
    offer=await api('/v1/database/inspect',{source});
  }catch(e){
    if(area.isConnected)area.replaceChildren(el('p','error',e.message),el('p','','也可把 .db、.sqlite 或 .sqlite3 文件拖到 Nexus.cmd 上。'));
    return;
  }
  if(!area.isConnected||!$('dialog').open)return;
  if(offer.cancelled){$('dialog').close();return;}
  const error=el('p','error');error.setAttribute('role','alert');
  const section=el('div','file-grants');
  area.replaceChildren(el('div','connection-id',icon('db'),el('b','',offer.database),span(offer.tables.length+' 张表 · 只读','muted')),
    el('p','','仅勾选需要读取的字段，最多 8 张表。数据库已声明的编号关系会预填，跨表使用前还会核对每条记录。'),section);
  const preview=select([['0','仅目录'],['5','最多 5 行结果'],['10','最多 10 行结果'],['20','最多 20 行结果']],'10');
  const samples=select([['0','不展示'],['3','最多 3 行'],['5','最多 5 行']]);
  preview.onchange=()=>{samples.disabled=preview.value==='0';if(samples.disabled)samples.value='0';};
  const tally=el('span','muted');
  const submit=btn('保存配置并打开',submitGrant,'primary','check');
  const rows=offer.tables.map((t,i)=>{
    const wrap=el('details','file-block');wrap.open=i===0;
    const count=span('','muted');
    const all=el('input');all.type='checkbox';all.setAttribute('aria-label','选择 '+t.name+' 的全部列');
    const grid=el('div','file-grid db-fields',el('label','check',all,'允许使用'),span('编号含义（可选）'));
    const cols=t.columns.map((c,index)=>{
      const use=el('input'),role=el('input');use.type='checkbox';role.type='text';
      use.setAttribute('aria-label',t.name+' '+c.name);
      role.setAttribute('aria-label',t.name+' '+c.name+' 编号含义');
      role.placeholder='不参与关联';role.maxLength=64;role.value=c.role;role.disabled=true;
      const kind=el('small','muted',[c.kind||'未声明',c.pk?'主键 '+c.pk:''].filter(Boolean).join(' · '));
      grid.append(el('label','check',use,el('span','',c.name,kind)),role);
      use.onchange=update;
      return {use,role,index};
    });
    all.onchange=()=>{for(const c of cols)c.use.checked=all.checked;update();};
    section.append(wrap);
    wrap.append(el('summary','',t.name,count),grid);
    return {index:i,cols,all,count};
  });
  function selected(){
    return rows.map(({index,cols})=>({index,columns:cols.filter(c=>c.use.checked)
      .map(c=>({index:c.index,role:c.role.value.trim()}))})).filter(t=>t.columns.length);
  }
  function update(){
    for(const row of rows){
      const n=row.cols.filter(c=>c.use.checked).length;
      row.count.textContent=n+' / '+row.cols.length+' 列';
      row.all.indeterminate=n>0&&n<row.cols.length;row.all.checked=n===row.cols.length;
      for(const c of row.cols)c.role.disabled=!c.use.checked;
    }
    const tables=selected();
    tally.textContent='已选 '+tables.length+' 张表 · '+tables.reduce((k,t)=>k+t.columns.length,0)+' 列';
    submit.disabled=!tables.length||tables.length>8||tables.some(t=>t.columns.length>96);
    error.textContent=tables.length>8?'最多可选 8 张表。':tables.some(t=>t.columns.length>96)?'每张表最多可选 96 列。':'';
  }
  async function submitGrant(){
    if(submit.disabled)return;
    submit.disabled=true;section.inert=true;error.textContent='';
    try{
      const next=await api('/v1/database/open',{ticket:offer.ticket,tables:selected(),
        preview:Number(preview.value),source_preview:Number(samples.value),confirm:'create_local_registration'});
      $('dialog').close();await activate(next);
      notify('已保存 '+next.saved+'。下次用「打开已有配置」继续。');
    }catch(e){section.inert=false;submit.disabled=false;error.textContent=e.message;}
  }
  section.append(el('div','pairs',control('计算结果',preview),control('来源记录',samples)),
    el('p','muted','将在数据库旁新建 '+offer.destination+'，只记所选字段和连接规则。不修改原库，不向 Agent 授权。'));
  area.append(error,el('div','actions file-actions',tally,submit));
  update();
}
export async function reopen(api,activate,source='picker'){
  const body=modal('打开已有配置','connect-saved');
  body.append(el('p','muted',source==='desktop'?'正在读取连接配置…':'在系统窗口中选择你保存过的 Nexus 连接文件。'));
  let saved;
  try{
    saved=await api('/v1/saved/select',{source});
  }catch(e){
    if(body.isConnected)body.replaceChildren(el('p','error',e.message),
      btn('重新选择',()=>reopen(api,activate),'secondary','return'));
    return;
  }
  if(!body.isConnected||!$('dialog').open)return;
  if(saved.cancelled){$('dialog').close();return;}
  const scope=el('div','file-grants');
  for(const t of saved.tables){
    const section=el('details','file-block');
    section.append(el('summary','',t.title,span(t.kind+' · '+t.fields.length+' 列','muted')),
      el('p','muted',[t.source,t.physical===t.source?'':t.physical].filter(Boolean).join(' / ')),
      el('p','',t.fields.join('、')));
    scope.append(section);
  }
  const preview=select([['0','仅目录'],...(saved.allow_preview?
    [['5','最多 5 行结果'],['10','最多 10 行结果'],['20','最多 20 行结果']]:[])]);
  const samples=select([['0','不展示'],['3','最多 3 行'],['5','最多 5 行']]);
  preview.onchange=()=>{samples.disabled=preview.value==='0';if(samples.disabled)samples.value='0';};
  preview.onchange();
  const error=el('p','error');error.setAttribute('role','alert');
  const confirm=el('input');confirm.type='checkbox';
  const submit=btn('打开工作区',async()=>{
    if(!confirm.checked||submit.disabled)return;
    submit.disabled=true;error.textContent='';
    try{
      const data=await api('/v1/saved/open',{ticket:saved.ticket,preview:Number(preview.value),
        source_preview:Number(samples.value),confirm:'reopen_checked_registration'});
      $('dialog').close();await activate(data);
    }catch(e){submit.disabled=false;error.textContent=e.message;}
  },'primary','check');
  submit.disabled=true;confirm.onchange=()=>{submit.disabled=!confirm.checked;};
  body.replaceChildren(el('div','connection-id',icon('folder'),el('b','',saved.name),
    span(saved.tables.length+' 张表','muted')),
    el('p','',[saved.organization,saved.purpose].filter(Boolean).join(' / ')||'本机连接'),
    scope,el('p','muted','展开表名可查看文件或服务和字段。打开后将读取当前数据，重新核对关联。'+
      (saved.references?'此配置还引用了规则库和标准表。':'')),
    el('div','pairs',control('计算结果',preview),control('来源记录',samples)),
    el('label','check consent',confirm,'我已核对配置，允许本机读取上述来源'),error,
    el('div','actions',btn('重新选择',()=>reopen(api,activate),'secondary','return'),submit));
}
export function importFiles(api,activate,picker=false){
  const area=modal('打开本机文件','wide');
  const input=el('input');input.type='file';input.accept='.csv,.tsv';input.multiple=true;
  const prompt=el('label','drop',icon('folder',28),el('b','','将文件拖到这里，或选择文件'),
    el('small','','CSV 或 TSV · UTF-8 · 最多 8 份，共 4 MB'),input);
  const error=el('p','error'),output=el('div','file-grants');
  error.setAttribute('role','alert');
  const submit=btn('打开授权列',()=>{},'primary','check');submit.disabled=true;
  area.append(el('p','','文件仅在本机处理。勾选允许使用的列，可查看前 5 行来源和最多 20 行结果。关闭进程后临时副本失效。'),
    prompt,error,output,el('div','actions file-actions',btn('取消',()=>$('dialog').close(),'secondary'),submit));
  const db=picker?btn('选择 SQLite 数据库',()=>chooseDatabase(api,activate,'picker'),'secondary','db'):
    el('span','muted','SQLite 数据库可拖到 Nexus.cmd 上打开。');
  const more=el('div','database-option',db,
    picker?btn('打开已有配置',()=>reopen(api,activate),'secondary','folder'):span('','muted'),
    btn('其他数据库',()=>{
    const section=list('PostgreSQL 与多库','在解压目录运行下方命令。按提示选择本机 SQLite 文件或已登记的 PostgreSQL 服务，不要把密码粘贴在命令中。',
      '.\\Nexus.cmd setup "D:\\我的数据\\workspace.json"');
    more.replaceWith(section);
  },'text-link'));
  prompt.after(more);
  let seq=0;
  async function read(selected){
    const id=++seq;submit.disabled=true;output.replaceChildren();error.textContent='';
    more.hidden=!!selected.length;
    if(!selected.length)return;
    try{
      if(selected.length>8||Array.from(selected).reduce((sum,x)=>sum+x.size,0)>4194304)
        throw Error('文件总量超过 4 MB，或超过 8 份。');
      const files=await Promise.all(Array.from(selected,async f=>({
        name:f.name,text:new TextDecoder('utf-8',{fatal:true}).decode(await f.arrayBuffer())
      })));
      const data=await api('/v1/files/inspect',{files});
      if(id!==seq||!area.isConnected)return;
      if(data.files.length>1)output.append(el('details','scope-help',el('summary','','手动说明编号含义'),
        el('p','','给含义相同的编号填同一个名称，如“订单号”。在编号不重复的来源上勾选「唯一」。多列同时勾选代表组合编号。')));
      const blocks=data.files.map((f,i)=>{
        const all=el('input');all.type='checkbox';all.checked=true;
        const wrap=el('details','file-block'),caption=el('summary','',f.name,span(num(f.rows)+' 行 · '+f.columns.length+' 列'));
        wrap.open=i===0||data.files.length<=2;
        const box=el('div','file-grid');
        box.append(el('label','check',all,'允许使用'),span('编号含义（可选）'),span('唯一'));
        const cols=f.columns.map((name,index)=>{
          const use=el('input'),role=el('input'),unique=el('input');
          use.type='checkbox';use.checked=true;unique.type='checkbox';role.type='text';role.maxLength=64;
          role.setAttribute('aria-label',f.name+' '+name+' 编号含义');
          unique.setAttribute('aria-label',f.name+' '+name+' 唯一');
          role.placeholder='不参与关联';
          box.append(el('label','check',use,span(name)),role,unique);
          use.onchange=()=>{
            role.disabled=unique.disabled=!use.checked;
            all.checked=cols.every(c=>c.use.checked);
            all.indeterminate=!all.checked&&cols.some(c=>c.use.checked);
          };
          return {index,use,role,unique};
        });
        all.onchange=()=>{const on=all.checked;for(const c of cols){c.use.checked=on;c.use.onchange();}};
        wrap.append(caption,box);output.append(wrap);
        return cols;
      });
      const grants=()=>files.map((f,i)=>({...f,columns:blocks[i].filter(c=>c.use.checked)
        .map(c=>({index:c.index,unique:c.unique.checked,role:c.role.value.trim()}))}));
      if(data.files.length>1)output.prepend(matchingPanel(api,output,blocks,data,grants));
      submit.disabled=false;
      submit.onclick=async()=>{
        if(seq!==id)return;
        const body=grants();
        if(body.some(f=>!f.columns.length)){error.textContent='每张表至少授权一列。';return;}
        submit.disabled=true;input.disabled=true;output.inert=true;error.textContent='';
        try{
          const next=await api('/v1/files/open',{files:body});
          $('dialog').close();await activate(next);
        }catch(e){error.textContent=e.message;submit.disabled=false;input.disabled=false;output.inert=false;}
      };
    }catch(e){if(seq===id)error.textContent=e instanceof TypeError?'无法读取文件，请确认是 UTF-8 编码。':e.message;}
  }
  input.onchange=()=>read(input.files);
  prompt.ondragover=e=>{e.preventDefault();prompt.classList.add('over');};
  prompt.ondragleave=()=>prompt.classList.remove('over');
  prompt.ondrop=e=>{e.preventDefault();prompt.classList.remove('over');if(!input.disabled)read(e.dataTransfer.files);};
}
function checklistOptions(data){
  const refs=new Map(data.tables.map(t=>[t.name,t]));
  const text=t=>t.fields.filter(f=>!f.primary&&f.kind==='text');
  const out=[];
  for(const detail of data.tables){
    const parents=data.relations.filter(e=>e.state==='verified'&&e.child===detail.name);
    for(const doc of parents)for(const menu of parents){
      if(doc.parent===menu.parent||menu.right.length!==1||doc.left.some(x=>menu.left.includes(x)))continue;
      const catalog=refs.get(menu.parent);
      if(!text(catalog).length)continue;
      for(const policy of data.tables){
        if([doc.parent,menu.parent,detail.name].includes(policy.name)||
           policy.fields.filter(f=>f.primary).length!==1||!text(policy).length)continue;
        out.push({doc:refs.get(doc.parent),detail,catalog,policy,names:text(catalog),fields:text(policy)});
      }
    }
  }
  return out;
}
function checkDialog(options,run,prior){
  const body=modal('核对配套项','measure-dialog');
  const chooser=select(options.map((x,i)=>[''+i,x.detail.title+' → '+x.doc.title+' / '+x.catalog.title+' / '+x.policy.title]));
  if(prior){
    const i=options.findIndex(x=>x.detail.name===prior.lines&&x.doc.name===prior.documents&&
      x.catalog.name===prior.catalogue&&x.policy.name===prior.policies);
    if(i>=0)chooser.value=String(i);
  }
  const content=el('div');
  const submit=btn('核对每张单据',()=>{},'primary','check');
  body.append(el('p','','检查同一张清单中是否列出了文字条款要求的配套项。请使用每行都代表已列入项目的明细。'),
    control('明细 → 单据 / 项目目录 / 条款库',chooser),content,
    el('p','note','只识别明确的必选组合。选配、带条件的要求、数量、退回和审批都需要另行核对。'),
    el('div','actions',btn('取消',()=>$('dialog').close(),'secondary'),submit));
  function bind(){
    const x=options[Number(chooser.value)];
    const item=select(x.names.map(f=>[f.name,f.title]),prior?.item_name);
    const clause=select(x.fields.map(f=>[f.name,f.title]),prior?.clause);
    const keys=x.doc.fields.filter(f=>f.primary).map(f=>f.title).join('、');
    content.replaceChildren(el('p','','以「'+x.doc.title+'」中的 '+keys+' 辨认一张单据。'),
      el('div','pairs',control(x.catalog.title+' · 项目名称',item),control(x.policy.title+' · 条款原文',clause)));
    submit.onclick=()=>{
      const plan={documents:x.doc.name,lines:x.detail.name,catalogue:x.catalog.name,policies:x.policy.name,
                  item_name:item.value,clause:clause.value,scope:'listed_items'};
      $('dialog').close();
      run('按「'+x.policy.title+'」核对「'+x.doc.title+'」的配套项',plan);
    };
  }
  chooser.onchange=bind;bind();
}
function balanceOptions(data){
  const sources=new Map(data.tables.map(t=>[t.name,t]));
  const amounts=t=>t.fields.filter(f=>!f.primary&&!f.scope&&f.kind!=='boolean');
  return data.relations.filter(e=>e.state==='verified').map(e=>{
    const parent=sources.get(e.parent),detail=sources.get(e.child);
    return {parent,detail,faces:amounts(parent),items:amounts(detail)};
  }).filter(x=>!x.parent.projection&&!x.detail.projection&&x.faces.length&&x.items.length&&
    x.detail.fields.some(f=>f.primary));
}
function reconcileDialog(options,run,prior){
  const body=modal('核对主单与明细','measure-dialog');
  const pick=select(options.map((x,i)=>[String(i),x.parent.title+' → '+x.detail.title]),
    String(options.findIndex(x=>x.parent.name===prior?.parent&&x.detail.name===prior?.detail)));
  const content=el('div'),err=el('p','error'),submit=btn('核对并计算',()=>{},'primary','check');
  const text=s=>s.selectedOptions[0].text;
  body.append(el('p','','每张主单只计一次。先把同一张单的明细相加，再算最终金额。没有明细的单据也会保留。'),
    control('主单 → 明细',pick),content,err,
    el('div','actions',btn('取消',()=>$('dialog').close(),'secondary'),submit));
  function render(){
    const x=options[Number(pick.value)],p=x.parent,d=x.detail;
    const saved=p.name===prior?.parent&&d.name===prior?.detail?prior:null;
    const optionsOf=fields=>fields.map(f=>[f.name,f.title]);
    const selectMoney=(fields,value)=>select([['','选择金额列'],...optionsOf(fields)],value);
    const group=select([['','选择分组列'],...optionsOf(p.fields)],saved?.group);
    const amount=selectMoney(x.faces,saved?.amount),delta=selectMoney(x.items,saved?.adjustment);
    const op=select([['','请选择'],['subtract','扣除'],['add','加上']],saved?.operation);
    const unit=select([['','请确认单位'],['same','两边单位相同'],['hundredths','主单用元，明细用分']],saved?.unit);
    function filter(t,k){
      const field=select([['','全部记录'],...optionsOf(t.fields.filter(
        f=>!f.primary&&!f.scope&&f.kind==='text'))],saved?.[k]?.field);
      const input=el('input');input.maxLength=96;input.placeholder='填写原文';input.value=saved?.[k]?.value||'';
      const ctl=control('等于',input);
      field.onchange=()=>{ctl.hidden=!field.value;};field.onchange();
      const node=el('div','pairs',control(t.title+' · 筛选',field),ctl);
      return {node,field,input,k};
    }
    const filters=[filter(p,'parent_filter'),filter(d,'detail_filter')];
    const keys=p.fields.filter(f=>f.primary).map(f=>f.title).join('、');
    content.replaceChildren(el('p','note','按 '+keys+' 识别同一张主单。只接受非负金额，结果沿用主单单位。'),
      el('div','pairs',control('按什么分组',group),control('主单原金额',amount)),
      el('div','pairs',control('怎样计算',op),control('明细金额',delta)),control('原始单位',unit),
      ...filters.map(f=>f.node));
    err.textContent='';
    submit.onclick=()=>{
      if([group,amount,delta,op,unit].some(s=>!s.value)){err.textContent='请选择分组、两列金额、计算方式和单位。';return;}
      if(group.value===amount.value){err.textContent='请另选一列作为分组。';return;}
      const plan={parent:p.name,detail:d.name,group:group.value,amount:amount.value,
        adjustment:delta.value,operation:op.value,unit:unit.value};
      const conditions=[];
      for(const {field,input,k} of filters)if(field.value){
        if(!input.value.trim()){err.textContent='请填写筛选条件。';input.focus();return;}
        plan[k]={field:field.value,value:input.value};
        conditions.push((k==='parent_filter'?'主单':'明细')+'的'+text(field)+'为「'+input.value+'」');
      }
      const question='按「'+text(group)+'」统计「'+p.title+'」的「'+text(amount)+'」，'+text(op)+
          '「'+d.title+'」的「'+text(delta)+'」。'+text(unit)+'。'+(conditions.length?conditions.join('，')+'。':'');
      $('dialog').close();run(question,plan);
    };
  }
  pick.onchange=render;render();
}
export function buildMeasure(data,selection,run,prior=null){
  const paths=checklistOptions(data);
  const balances=balanceOptions(data);
  if(prior?.adjustment){
    if(balances.some(x=>x.parent.name===prior.parent&&x.detail.name===prior.detail))
      reconcileDialog(balances,run,prior);
    else notify('关联或来源已经变化，请重新核对。');
    return;
  }
  if(prior?.scope==='listed_items'){
    if(paths.length)checkDialog(paths,run,prior);else notify('关联或来源已经变化，请重新核对。');
    return;
  }
  const area=modal('选择指标','measure-dialog');
  const base=select(data.tables.map(t=>[t.name,t.title]),prior?.base||selection.table||data.tables[0].name);
  const fn=select(Object.entries({count:'记录数',distinct:'去重数',avg:'平均值',sum:'合计',min:'最小值',max:'最大值'}));
  const target=control('统计字段',el('select'));
  const group=el('div','group-list'),criteria=el('div','test-list');
  const err=el('p','error');
  const submit=btn('核对并计算',()=>{},'primary','arrow');
  const extra=btn('添加分组',()=>addGroup(),'quiet','plus');
  const filter=btn('添加筛选',()=>addFilter(),'quiet','plus');
  area.append(el('div','pairs',control('从哪张表开始',base),control('计算方式',fn)),target,
              el('div','bar',el('h3','','按什么分组'),extra),group,
              el('div','bar',el('h3','','筛选条件'),filter),criteria,err,
              el('div','actions',btn('取消',()=>$('dialog').close(),'secondary'),submit));
  let src,fields,by=[],filters=[],measure;
  if(paths.length)area.append(btn('核对配套项',()=>checkDialog(paths,run),'text-link','shield'));
  if(balances.length)area.append(btn('核对主单与明细',()=>reconcileDialog(balances,run),'text-link','shield'));
  const text=q=>q.selectedOptions[0].text;
  function reset(){
    src=data.tables.find(t=>t.name===base.value);
    const seen=new Set([base.value]);
    for(let i=0;i<data.tables.length;i++)
      for(const r of data.relations)if(r.state==='verified'&&seen.has(r.child))seen.add(r.parent);
    fields=data.tables.filter(t=>seen.has(t.name)).flatMap(t=>t.fields.map(f=>[t.name+'.'+f.name,t.title+' · '+f.title]));
    by=[];filters=[];group.replaceChildren();criteria.replaceChildren();delete criteria.dataset.logic;extra.disabled=filter.disabled=false;
    change();addGroup();
  }
  function change(){
    const entries=src.fields.filter(f=>fn.value==='distinct'||(!f.primary&&!f.scope&&f.kind!=='boolean'))
      .map(f=>[src.name+'.'+f.name,f.title]);
    measure=select(entries);target.lastElementChild.replaceWith(measure);target.hidden=fn.value==='count';
    submit.disabled=fn.value!=='count'&&!entries.length;
    err.textContent=submit.disabled?'这张表没有可选的数值列。':'';
  }
  function addGroup(){
    const q=select([['','全部记录'],...fields]);q.setAttribute('aria-label','分组字段');
    const row=el('div','rule',q,ib('移除分组',()=>{
      by=by.filter(c=>c!==q);row.remove();extra.disabled=false;
    },'minus'));
    group.append(row);by.push(q);extra.disabled=by.length>=3;
  }
  function addFilter(){
    const q=select(fields),op=select([['eq','等于'],['ne','不等于'],['ge','不小于'],['gt','大于'],['le','不大于'],['lt','小于']]);
    const val=el('input');val.placeholder='条件值';val.maxLength=128;val.setAttribute('aria-label','条件值');
    q.setAttribute('aria-label','筛选字段');op.setAttribute('aria-label','比较方式');
    const type=select([['text','文本'],['number','数值']]);type.setAttribute('aria-label','条件类型');
    q.onchange=()=>{
      const [n,k]=q.value.split('.');
      const f=data.tables.find(t=>t.name===n).fields.find(x=>x.name===k);
      type.value=['number','integer'].includes(f.kind)?'number':'text';
    };
    op.onchange=()=>{if(!['eq','ne'].includes(op.value))type.value='number';};
    q.onchange();
    const test={q,op,val,type};
    const row=el('div','test',q,op,type,val,ib('移除条件',()=>{
      filters=filters.filter(c=>c!==test);row.remove();filter.disabled=false;
      if(filters.length<2)delete criteria.dataset.logic;
    },'minus'));
    criteria.append(row);filters.push(test);filter.disabled=filters.length>=5;
    if(filters.length>=2)criteria.dataset.logic='同时满足所有条件';
  }
  submit.onclick=()=>{
    const selected=by.filter(c=>c.value);
    if(new Set(selected.map(c=>c.value)).size!==selected.length){err.textContent='同一字段只需选择一次。';return;}
    const plan={base:src.name,function:fn.value,by:selected.map(q=>q.value),filters:[]};
    if(!target.hidden)plan.field=measure.value;
    const descriptions=[];
    for(const {q,op,val,type} of filters){
      const value=val.value;
      if(!value.trim()){err.textContent='请补全筛选值，或删除未使用的条件。';return;}
      if(type.value==='number'&&(!/^-?(?:0|[1-9]\d{0,14})(?:\.\d{1,8})?$/.test(value)||
         !Number.isFinite(Number(value))||value.replace(/[-.]/g,'').length>15)){
        err.textContent='请使用至多 15 位、8 位小数的数值。带前导零的编号请用文本。';return;
      }
      plan.filters.push({field:q.value,op:op.value,value:type.value==='number'?Number(value):value});
      descriptions.push(text(q)+text(op)+'「'+value+'」');
    }
    const question=(selected.length?'按'+selected.map(text).join('、')+'统计':'统计')+src.title+'的'+
      (plan.field?text(measure):'')+text(fn)+(descriptions.length?'，限'+descriptions.join('且'):'');
    $('dialog').close();run(question,plan);
  };
  base.onchange=reset;fn.onchange=change;reset();
  if(prior){
    fn.value=prior.function;change();if(prior.field)measure.value=prior.field;
    prior.by.forEach((v,i)=>{if(i)addGroup();by[i].value=v;});
    for(const v of prior.filters){
      addFilter();const entry=filters.at(-1);
      entry.q.value=v.field;entry.op.value=v.op;entry.val.value=String(v.value);
      entry.type.value=typeof v.value==='number'?'number':'text';
    }
  }else if(selection.field)by[0].value=selection.table+'.'+selection.field;
}
