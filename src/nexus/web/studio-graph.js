import {$,el,svg,span,btn,icon,mobile,num,mark,tone,stateLabel} from './studio-core.js';

const clamp=(n,min,max)=>Math.min(max,Math.max(min,n));
const gap=112;
const cardWidth=204;
const fieldHeight=28;
const headerHeight=55;

function placement(tables,relations,small){
  // Group parents and children around the most connected table. Sort
  // neighbors by the bound field to avoid crossing adjacent wires.
  const linked=t=>relations.filter(r=>r.parent===t.name||r.child===t.name);
  const sorted=tables.slice().sort((a,b)=>linked(b).length-linked(a).length||(b.rows||0)-(a.rows||0));
  const root=sorted.shift(),left=[],right=[],middle=[root];
  const position=r=>root.fields.findIndex(f=>(r.child===root.name?r.left:r.right).includes(f.name));
  const peers=linked(root).sort((a,b)=>position(a)-position(b));
  for(const r of peers){
    const a=r.child===root.name;
    const side=a?left:right;
    const s=sorted.findIndex(t=>t.name===(a?r.parent:r.child));
    if(s!==-1)side.push(sorted.splice(s,1)[0]);
  }
  if(!left.length&&right.length>1)left.push(...right.splice(0,Math.floor(right.length/2)));
  if(!right.length&&left.length>1)right.push(...left.splice(Math.ceil(left.length/2)));
  for(const t of sorted){
    const preferred=relations.find(r=>r.parent===t.name||r.child===t.name);
    let targets=[left,right,middle];
    if(preferred)targets=targets.filter(group=>!group.some(x=>x.name===preferred.child||x.name===preferred.parent));
    (targets.sort((a,b)=>a.length-b.length)[0]||middle).push(t);
  }
  // A single isolated source and a disconnected pair stay visually distinct.
  const columns=[left,middle,right].filter(a=>a.length);
  const positions=new Map();
  const compact=small||tables.length>6;
  const w=small?149:cardWidth;
  const maxRows=t=>Math.min(5,t.fields.length);
  const h=t=>compact?67:headerHeight+fieldHeight*maxRows(t)+16+(t.fields.length>maxRows(t)?23:0);
  const hg=t=>small?w:h(t);
  const max=Math.max(...columns.map(col=>col.reduce((a,t)=>a+hg(t),0)+(col.length-1)*(small?22:64)));
  const width=small?max:columns.length*w+(columns.length-1)*gap;
  const height=small?columns.length*67+(columns.length-1)*80:max;
  columns.forEach((column,i)=>{
    const sh=column.reduce((a,t)=>a+hg(t),0);
    const sp=(max-sh)/(column.length-1||1);
    let y=column.length>1?0:(max-sh)/2;
    for(const t of column){
      const keep=t.fields.filter(f=>f.primary||f.scope);
      const keys=new Set([...new Set([...keep,...t.fields])].slice(0,5));
      positions.set(t.name,{x:small?y:i*(w+gap),y:small?i*147:y,w,h:h(t),compact,
                            fields:compact?[]:t.fields.filter(f=>keys.has(f)),t});
      y+=hg(t)+sp;
    }
  });
  return {positions,width,height,root:root.name,small};
}

export class Graph{
  constructor(onselect){
    this.port=$('viewport');this.surface=$('world');
    this.choose=onselect;this.offset={x:0,y:0};this.zoom=1;
    this.gestures();
    this.resize=new ResizeObserver(()=>{
      if(!this.data||!this.port.clientWidth)return;
      if(mobile()!==this.layout?.small)this.load(this.data);
      else if(this.frame!==this.port.clientWidth+':'+this.port.clientHeight)this.fit();
    });
    this.resize.observe(this.port);
    $('minus').onclick=()=>this.scale(1/1.18);
    $('plus').onclick=()=>this.scale(1.18);
    $('scale').onclick=()=>this.scale(1/this.zoom);
    $('fit').onclick=()=>this.load(this.data);
  }
  load(data){
    this.data=data;
    this.layout=placement(data.tables,data.relations,mobile());
    const {positions,root}=this.layout;
    $('nodes').replaceChildren();
    this.boxes=new Map();
    for(const [name,c] of positions){
      const t=c.t;
      const node=el('section','node '+tone(t)+(c.compact?' compact':''));
      node.style.width=c.w+'px';node.style.height=c.h+'px';node.dataset.key=name;
      const b=btn('',()=>this.choose({table:name}),'node-head');
      b.append(mark(t),el('span','node-title',el('b','',t.title),el('small','',t.kind,
               span('·'),t.rows!=null?num(t.rows)+' 行':t.fields.length+' 列')));
      b.title=t.title+' · '+t.name;
      node.append(b);
      for(const f of c.fields){
        const row=btn('',()=>this.choose({table:name,field:f.name}),'nfield');
        row.dataset.col=f.name;
        const linked=f.scope&&data.relations.some(r=>r.child===name&&r.state==='verified'&&r.left.includes(f.name));
        row.append(f.primary?icon('key',14):f.scope?icon('link',14):span(
          {integer:'#',number:'#',boolean:'T/F',text:'Aa'}[f.kind]||'Aa','t-symbol'),
          span(f.title,'nf-title'),el('small','',f.composite?'PK ∗':f.primary?'PK':linked?'FK':f.scope?'范围':
            {text:'text',integer:'int',number:'num',boolean:'bool'}[f.kind]));
        if(f.primary||f.scope)row.classList.add(f.primary?'pk':'fk');
        row.title=t.title+' · '+f.title+'\n'+f.name;
        node.append(row);
      }
      if(!c.compact&&t.fields.length>c.fields.length){
        node.append(btn('另有 '+(t.fields.length-c.fields.length)+' 个字段',()=>this.choose({table:name}),'more-fields'));
      }
      node.addEventListener('pointerenter',()=>this.hover({table:name}));
      node.addEventListener('pointerleave',()=>this.hover(null));
      this.boxes.set(name,node);
      $('nodes').append(node);
    }
    this.initEdges();
    this.redraw();
    this.focus(this.sel||{table:root});
    this.fit();
  }
  initEdges(){
    const base=$('edges'),labels=$('edge-labels');
    base.replaceChildren();labels.replaceChildren();
    this.wires=this.data.relations.map((r,i)=>{
      const col=r.state==='verified'?(r.child===this.layout.root?'blue':'purple'):
                r.state==='declared'?'dim':'amber';
      const g=svg('g',{class:'wire '+col}),p=svg('path',{class:'line'}),hit=svg('path',{class:'hit'});
      const a=svg('circle',{r:3.9}),b=svg('circle',{r:3.9});
      const badge=btn(r.cardinality||stateLabel(r),()=>this.choose({edge:i}),'cardinality '+col);
      const title=k=>this.layout.positions.get(k).t.title;
      badge.title=title(r.parent)+' → '+title(r.child)+' · '+stateLabel(r);
      badge.setAttribute('aria-label',badge.title);
      g.append(p,hit,a,b);
      base.append(g);labels.append(badge);
      g.addEventListener('click',()=>this.choose({edge:i}));
      for(const target of [g,badge]){
        target.addEventListener('pointerenter',()=>this.hover({edge:i}));
        target.addEventListener('pointerleave',()=>this.hover(null));
      }
      return {r,i,p,hit,a,b,badge,g};
    });
  }
  lineFor(r,i){
    const {positions,small}=this.layout;
    const par=positions.get(r.parent),ch=positions.get(r.child);
    const direction=small?Math.sign(ch.y-par.y):Math.sign(ch.x-par.x);
    const port=(c,side,fields)=>{
      const index=c.fields.findIndex(f=>fields.includes(f.name));
      if(small)return [c.x+c.w/2,c.y+(side>0?c.h:0)];
      return [c.x+(side>0?c.w:0),c.y+(index<0?c.h/2:headerHeight+9+fieldHeight*(index+.5))];
    };
    let [x,y]=port(par,direction||1,r.right);
    let [u,v]=port(ch,-direction||1,r.left);
    const same=!direction;
    let ax=x,ay=y,bx=u,by=v;
    if(small){
      const d=Math.max(34,Math.abs(v-y)*.46);
      ay+=same?-44:d*direction;by+=same?-44:-d*direction;
    }else{
      const d=Math.max(42,Math.abs(x-u)*.5);
      ax+=same?56:d*direction;bx+=same?56:-d*direction;
      if(Math.abs(x-u)>gap*2&&!same){
        ay=by=Math.min(y,v)-Math.max(184,Math.abs(y-v)*.6)-i*5;
      }
    }
    return {x,y,u,v,path:`M ${x} ${y} C ${ax} ${ay} ${bx} ${by} ${u} ${v}`,
            lx:(x+3*ax+3*bx+u)/8,ly:(y+3*ay+3*by+v)/8};
  }
  redraw(){
    for(const [k,box] of this.boxes){
      const c=this.layout.positions.get(k);
      box.style.transform=`translate(${c.x}px,${c.y}px)`;
    }
    for(const {r,i,p,hit,a,b,badge} of this.wires){
      const {x,y,u,v,path,lx,ly}=this.lineFor(r,i);
      p.setAttribute('d',path);hit.setAttribute('d',path);
      a.setAttribute('cx',x);a.setAttribute('cy',y);
      b.setAttribute('cx',u);b.setAttribute('cy',v);
      badge.style.left=lx+'px';badge.style.top=ly+'px';
    }
  }
  focus(selection){
    this.sel=selection;
    const edge=this.data?.relations[selection.edge];
    for(const [name,box] of this.boxes||[]){
      box.classList.toggle('chosen',selection.table===name);
      box.classList.toggle('linked',!!edge&&(edge.parent===name||edge.child===name));
      for(const row of box.querySelectorAll('.nfield')){
        const keys=edge?(edge.parent===name?edge.right:edge.child===name?edge.left:[]):[];
        row.classList.toggle('chosen',keys.includes(row.dataset.col)||
          (name===selection.table&&row.dataset.col===selection.field));
      }
    }
    this.hover(null);
  }
  hover(temp){
    const sel=temp||this.sel;
    if(!sel)return;
    for(const {r,i,g,badge} of this.wires){
      const on=i===sel.edge||(sel.table===r.child&&(!sel.field||r.left.includes(sel.field)))
        ||(sel.table===r.parent&&(!sel.field||r.right.includes(sel.field)));
      for(const n of [g,badge]){
        n.classList.toggle('hot',sel.edge===i||(on&&!!(temp||sel.field)));
        n.classList.toggle('faint',!on&&!!(temp||sel.edge!=null||sel.field));
      }
    }
  }
  apply(){
    this.surface.style.transform=`translate(${this.offset.x}px,${this.offset.y}px) scale(${this.zoom})`;
    $('scale').textContent=Math.round(this.zoom*100)+'%';
  }
  fit(){
    if(!this.layout||!this.port.clientWidth)return;
    const {clientWidth:w,clientHeight:h}=this.port;
    this.frame=w+':'+h;
    const {width,height,small}=this.layout;
    this.zoom=clamp(Math.min((w-(small?24:54))/width,(h-(small?8:26))/height),.3,small?1.14:1.18);
    this.offset={x:(w-width*this.zoom)/2,y:(h-height*this.zoom)/2};
    this.apply();
  }
  scale(factor,x=this.port.clientWidth/2,y=this.port.clientHeight/2){
    const z=clamp(this.zoom*factor,.27,2.3);
    this.offset={x:x+(this.offset.x-x)*z/this.zoom,y:y+(this.offset.y-y)*z/this.zoom};
    this.zoom=z;this.apply();
  }
  gestures(){
    const port=this.port,pointers=new Map();
    let drag=null,pinch=0,skip=false;
    port.addEventListener('wheel',e=>{
      e.preventDefault();
      const rect=port.getBoundingClientRect();
      this.scale(Math.exp(-clamp(e.deltaY,-120,120)*.0019),e.clientX-rect.left,e.clientY-rect.top);
    },{passive:false});
    port.addEventListener('keydown',e=>{
      if(e.target!==port)return;
      const step=({ArrowUp:[0,30],ArrowDown:[0,-30],ArrowLeft:[30,0],ArrowRight:[-30,0]})[e.key];
      if(step){e.preventDefault();this.offset.x+=step[0];this.offset.y+=step[1];this.apply();}
      if(e.key==='+'||e.key==='=')this.scale(1.15);
      if(e.key==='-')this.scale(1/1.15);
      if(e.key==='0')this.load(this.data);
    });
    port.addEventListener('pointerdown',e=>{
      if(e.button!==0||!this.layout)return;
      skip=false;
      pointers.set(e.pointerId,[e.clientX,e.clientY]);
      if(pointers.size>1){drag=null;pinch=0;skip=true;return;}
      const key=e.target.closest('.node')?.dataset.key;
      const target=key?this.layout.positions.get(key):this.offset;
      drag={key,target,x:e.clientX,y:e.clientY,start:{x:target.x,y:target.y},id:e.pointerId};
    });
    port.addEventListener('pointermove',e=>{
      if(!pointers.has(e.pointerId))return;
      pointers.set(e.pointerId,[e.clientX,e.clientY]);
      if(pointers.size===2){
        const [[x,y],[u,v]]=pointers.values(),dist=Math.hypot(x-u,y-v);
        const rect=port.getBoundingClientRect();
        if(pinch>10)this.scale(dist/pinch,(x+u)/2-rect.left,(y+v)/2-rect.top);
        pinch=dist;return;
      }
      if(!drag||drag.id!==e.pointerId)return;
      const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
      if(!skip&&Math.hypot(dx,dy)<5)return;
      if(!skip){port.setPointerCapture(e.pointerId);port.classList.add('dragging');}
      skip=true;
      const factor=drag.key?this.zoom:1;
      Object.assign(drag.target,{x:drag.start.x+dx/factor,y:drag.start.y+dy/factor});
      drag.key?this.redraw():this.apply();
    });
    for(const type of ['pointerup','pointercancel','lostpointercapture','pointerleave']){
      port.addEventListener(type,e=>{
        if(type==='pointerleave'&&port.hasPointerCapture(e.pointerId))return;
        pointers.delete(e.pointerId);
        if(drag?.id===e.pointerId)drag=null;
        port.classList.remove('dragging');
      });
    }
    port.addEventListener('click',e=>{
      if(skip&&e.detail){e.preventDefault();e.stopPropagation();skip=false;}
    },true);
  }
}
