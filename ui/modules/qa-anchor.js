/* 深度问数 · 取数依据（DR-032 / DR-043）。
 * 分别展示候选表、选择依据和结果 SQL 引用的表。 */
var DQ_ANC_LAST=null, DQ_ANC_OPEN=false;
const DQ_ANC_C={'关键词命中':['#4A5FF3','#EEF2FF'],'数据源限定':['#4A5FF3','#EEF2FF'],'登记指标来源表':['#7c3aed','#F3EEFF'],
 '沿本体关系召回':['#0ea5e9','#E8F6FE'],'无命中·默认候选':['#94a3b8','#F1F5F9']};

function dqReasonInfo(reason){
 const m={
  '关键词命中':[tx('qa.anc.r.keyword'),tx('qa.anc.r.keyword_d')],
  '数据源限定':[tx('qa.anc.r.source'),tx('qa.anc.r.source_d')],
  '登记指标来源表':[tx('qa.anc.r.metric'),tx('qa.anc.r.metric_d')],
  '沿本体关系召回':[tx('qa.anc.r.linked'),tx('qa.anc.r.linked_d')],
  '无命中·默认候选':[tx('qa.anc.r.default'),tx('qa.anc.r.default_d')]};
 return m[reason]||[reason&&reason!=='其他依据'?reason:tx('qa.anc.r.other'),tx('qa.anc.r.other_d')];
}

function dqAnchorWithResults(a,results){
 // 历史记录只采用已保存的读表清单。浏览器不按字符串猜测 SQL 中的表和连接。
 if(!a||!Array.isArray(results))return a;
 if(a.explanation?.phase==='complete')return {...a,emptyResults:results.length===0};
 if(!results.length)return a;
 const tables=Array.isArray(a.used)?a.used:[];
 return {...a,explanation:{...a.explanation,phase:'complete',used_tables:tables,usage_complete:false,sql_join_count:null}};
}

function dqAnchorModel(a){
 a=a||{};const objects=a.objects||[],rels=(a.relations||[]).filter(r=>r&&r.s&&r.t),x=a.explanation||{};
 const byTable=new Map();
 for(const o of objects){
  const key=String(o?.table||'').toLowerCase();
  if(key&&!byTable.has(key))byTable.set(key,o);
 }
 const all=[...byTable.values()];
 const recorded=Array.isArray(x.used_tables)?x.used_tables:(Array.isArray(a.used)?a.used:[]);
 const used=new Set(recorded.filter(Boolean).map(t=>String(t).toLowerCase()));
 const usedTables=[...used];
 const complete=x.phase==='complete'||usedTables.length>0;
 const empty=x.phase==='complete'&&a.emptyResults===true&&x.result_sql_count===0&&!usedTables.length;
 const known=x.phase==='complete'&&Array.isArray(x.used_tables)&&x.usage_complete===true&&x.result_sql_count!==0;
 const usedObjects=usedTables.map(table=>byTable.get(table)||{table,outside:true});
 const contextOnly=known?all.filter(o=>!used.has(String(o.table).toLowerCase())):[];
 const grouped=Object.create(null);all.forEach(o=>(grouped[o.reason||'其他依据']=grouped[o.reason||'其他依据']||[]).push(o));
 const joinCount=known&&Number.isInteger(x.sql_join_count)&&x.sql_join_count>=0?x.sql_join_count:null;
 // 一次回答可能有多条结果 SQL(主答案、排名、趋势):JOIN 次数是各条之和,要写明条数,免得读成一条查询连了这么多次
 const sqlCount=Number.isInteger(x.result_sql_count)?x.result_sql_count:0;
 return {all,rels,x,usedTables,used,usedObjects,contextOnly,grouped,joinCount,sqlCount,complete,known,empty,ont:a.ontology||{}};
}

function dqObjectName(o){
 const cn=String(o.cn||'').trim(),tb=String(o.table||'').trim();
 return cn&&cn.toLowerCase()!==tb.toLowerCase()?cn:tb;
}
function dqObjectCode(o){
 return o.table&&dqObjectName(o)!==o.table?`<code>${esc(o.table)}</code>`:'';
}
function dqMatches(o,expansions){
 const terms=new Map(),other=[];
 for(const hit of o.hits||[]){
  if(!hit)continue;
  const source=Object.prototype.hasOwnProperty.call(expansions||{},hit)&&expansions[hit];
  if(source){
   if(!terms.has(source))terms.set(source,new Set());
   terms.get(source).add(hit);
  }else other.push(hit);
 }
 const rows=[...terms].map(([key,items])=>`${tx('qa.anc.expanded',{key:esc(key),items:[...items].map(esc).join(tx('qa.bar.sep'))})}`);
 if(other.length)rows.push(`${tx('qa.anc.words',{items:other.map(esc).join(tx('qa.bar.sep'))})}`);
 return rows.join('<br>');
}
function dqObjectRow(o,expansions){
 const detail=o.outside?tx('qa.anc.outside'):dqMatches(o,expansions);
 return `<div class="qa-object"><span class="mark">✓</span><div class="main"><div class="cn">${esc(dqObjectName(o))}</div>`+
  `${dqObjectCode(o)}${detail?`<div class="why">${detail}</div>`:''}</div></div>`;
}
function dqTableChips(objects,limit){
 const xs=(objects||[]).slice(0,limit||50).map(o=>`<span title="${esc(o.reason||'')}">${esc(dqObjectName(o))}${dqObjectCode(o)}</span>`);
 if((objects||[]).length>xs.length)xs.push(`<span>${tx('qa.anc.more_tables',{n:(objects||[]).length-xs.length})}</span>`);
 return `<div class="qa-table-chips">${xs.join('')}</div>`;
}

// 连线避让:直线不穿过其他对象框时照画直线;否则走网格间的空白通道(行间横向通道、列间纵向通道),
// 从源框竖直进入相邻的行间通道,横移到目标列旁的列间通道,再沿目标行的通道进入目标框。
// 直线从中间框底下穿过,读者会以为两端之外还连到了那个框。
function dqRoute(a,b,boxes,g){
 // 计算线段与矩形在两个坐标轴上的参数区间，避免采样漏掉框角。
 const cross=(p,q)=>boxes.some(r=>{
  let low=0,high=1;
  for(const axis of ['x','y']){
   const start=p[axis],d=q[axis]-start,min=r[axis+'0'],max=r[axis+'1'];
   if(!d){if(start<min||start>max)return false;continue;}
   const u=(min-start)/d,v=(max-start)/d;
   low=Math.max(low,Math.min(u,v));high=Math.min(high,Math.max(u,v));
   if(low>high)return false;
  }
  return true;
 });
 if(!cross(a,b)){                                            // 直线从框边起止:框半透明时线不压在框内文字上
  const dx=b.x-a.x,dy=b.y-a.y,k=Math.min(dx?g.NW/2/Math.abs(dx):1,dy?g.NH/2/Math.abs(dy):1);
  return `M${(a.x+dx*k).toFixed(1)},${(a.y+dy*k).toFixed(1)} L${(b.x-dx*k).toFixed(1)},${(b.y-dy*k).toFixed(1)}`;}
 const rowTop=r=>g.PAD+r*g.CH,chanBelow=r=>rowTop(r)+g.NH+(g.CH-g.NH)/2,chanAbove=r=>rowTop(r)-(g.CH-g.NH)/2;
 const down=b.r>=a.r,ys=down?chanBelow(a.r):chanAbove(a.r),yt=b.r>a.r?chanAbove(b.r):(b.r<a.r?chanBelow(b.r):ys);
 const xg=g.PAD+b.c*g.CW-(g.CW-g.NW)/4;                     // 目标列左侧的列间通道
 const sy=a.y+(down?g.NH/2:-g.NH/2),ty=b.y+(yt>b.y?g.NH/2:-g.NH/2);
 return `M${a.x},${sy} L${a.x},${ys} L${xg},${ys} L${xg},${yt} L${b.x},${yt} L${b.x},${ty}`;
}

function dqAnchorGraph(a,m){
 const all=m.all,rels=m.rels,CAP=16,ai=Object.create(null);
 all.forEach((o,i)=>{if(o.table)ai[String(o.table).toLowerCase()]=i;});
 const ends=r=>[ai[String(r.s).toLowerCase()],ai[String(r.t).toLowerCase()]];
 const deg={};rels.forEach(r=>{const e=ends(r);if(e[0]==null||e[1]==null||e[0]===e[1])return;deg[e[0]]=(deg[e[0]]||0)+1;deg[e[1]]=(deg[e[1]]||0)+1;});
 const keep=all.length<=CAP?all.map((_,i)=>i):all.map((_,i)=>i).sort((x,y)=>(deg[y]||0)-(deg[x]||0)).slice(0,CAP);
 const inK=new Set(keep),drawn=rels.filter(r=>{const e=ends(r);return e[0]!=null&&e[1]!=null&&e[0]!==e[1]&&inK.has(e[0])&&inK.has(e[1]);});
 const cut=all.length-keep.length,cutR=rels.length-drawn.length,adj={};
 drawn.forEach(r=>{const e=ends(r);(adj[e[0]]=adj[e[0]]||[]).push(e[1]);(adj[e[1]]=adj[e[1]]||[]).push(e[0]);});
 const order=[],seen=new Set();keep.slice().sort((x,y)=>(adj[y]||[]).length-(adj[x]||[]).length).forEach(st=>{if(seen.has(st))return;const q=[st];seen.add(st);while(q.length){const c=q.shift();order.push(c);(adj[c]||[]).forEach(n=>{if(!seen.has(n)){seen.add(n);q.push(n);}});}});
 // 三列、按原尺寸显示:窄面板里横向滚动,不把整图缩小(缩到三成时字只有 4 px 左右)
 const COL=Math.min(3,order.length),CW=220,CH=100,PAD=26,NW=188,NH=56,pos={},grid={PAD,CW,CH,NW,NH};
 // 框在格内左对齐,右侧留出 32 px 的列间通道;第一列左侧的通道在 PAD 范围内
 order.forEach((n,k)=>{const r=Math.floor(k/COL),c=k%COL;pos[n]={x:PAD+c*CW+(CW-NW)/2+NW/2,y:PAD+r*CH+NH/2,r,c};});
 const W=PAD*2+COL*CW,H=PAD*2+Math.ceil(order.length/COL)*CH;
 const box=n=>({n,x0:pos[n].x-NW/2-3,x1:pos[n].x+NW/2+3,y0:pos[n].y-NH/2-3,y1:pos[n].y+NH/2+3});
 const measure=globalThis.document?.createElement?.('canvas')?.getContext?.('2d');
 const width=text=>measure?.measureText(text).width??Array.from(text).length*16;
 const fit=(name,font,margin)=>{
  if(measure)measure.font=font+' sans-serif';
  if(width(name)<=NW-margin)return name;
  const letters=Array.from(name).slice(0,32);
  while(letters.length&&width(letters.join('')+'…')>NW-margin)letters.pop();
  return letters.join('')+'…';
 };
 let svg=`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" style="max-width:none;display:block;margin:auto" role="img" aria-label="${tx('qa.anc.graph_label')}">`;
 drawn.forEach(r=>{const e=ends(r),st=EST[r.status]||EST.gap,others=order.filter(n=>n!==e[0]&&n!==e[1]).map(box);
  svg+=`<path d="${dqRoute(pos[e[0]],pos[e[1]],others,grid)}" fill="none" stroke="${st.c}" stroke-width="1.6"${estDash(st)?` stroke-dasharray="${estDash(st)}"`:''}><title>${esc(r.key||'')}</title></path>`;});
 order.forEach(n=>{const o=all[n],p=pos[n],c=DQ_ANC_C[o.reason]||DQ_ANC_C['关键词命中'],on=m.used.has(String(o.table||'').toLowerCase());
  const tb=String(o.table||''),label=dqObjectName(o),shown=fit(label,'650 15px',on?40:24);
  svg+=`<g><title>${esc(label)} · ${esc(tb)} · ${esc(o.reason||'')}</title><rect x="${p.x-NW/2}" y="${p.y-NH/2}" width="${NW}" height="${NH}" rx="7" fill="${on?'#effaf3':c[1]}" stroke="${on?'#16924b':c[0]}" stroke-width="${on?2.4:1}"${m.known&&!on?' opacity="0.58"':''}/>`+
   `<text x="${p.x}" y="${p.y-4}" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="${on?'650':'500'}" fill="#273244">${esc(shown)}${on?' ✓':''}</text>`+
   `<text x="${p.x}" y="${p.y+15}" text-anchor="middle" font-family="sans-serif" font-size="14" fill="#46576e">${esc(fit(tb===label?(on?tx('qa.anc.node_used'):tx('qa.anc.node_candidate')):tb,'14px',24))}</text></g>`;});
 svg+='</svg>';
 const est=Object.create(null);drawn.forEach(r=>{est[r.status]=(est[r.status]||0)+1;});
 const legend=Object.keys(est).map(k=>{const s=EST[k]||EST.gap;return `<span><i style="display:inline-block;width:14px;border-top:2px ${estDash(s)?'dashed':'solid'} ${s.c};margin-right:4px"></i>${esc(s.n)} ${est[k]}</span>`;}).join('');
 const note=(cut||cutR)?`<div class="qa-proof-meta">${tx('qa.anc.graph_note',{a:keep.length,b:all.length,c:drawn.length,d:rels.length})}</div>`:'';
 return `<div class="qa-graph-wrap">${svg}<div class="qa-graph-legend">${legend}</div>${note}</div>`;
}

function dqAnchorHTML(a,bare){
 const m=dqAnchorModel(a);if(!m.all.length&&!m.usedTables.length)return '';
 const total=m.x.ontology_object_count??m.ont.objects,nm=(m.ont.names||[]).join(tx('qa.bar.sep'))||tx('qa.bar.unnamed');
 const reasons=Object.entries(m.grouped).map(([reason,objs])=>{const info=dqReasonInfo(reason);return `<div class="qa-reason"><div class="qa-reason-hd"><b>${esc(info[0])}</b><span class="count">${tx('qa.anc.n_tables',{n:objs.length})}</span></div><div class="desc">${esc(info[1])}</div>${dqTableChips(objs,4)}</div>`;}).join('');
 if(m.empty){
  const inner=`<div class="qa-proof"><div class="qa-proof-lead">${tx('qa.anc.empty_lead')}</div>
   <section class="qa-proof-panel"><h5>${tx('qa.anc.why')}</h5><div class="qa-reason-list">${reasons}</div></section></div>`;
  return bare?inner:`<details class="dq-exec"><summary class="qa-proof-summary">${tx('qa.anc.empty_summary',{n:m.all.length})}</summary>${inner}</details>`;
 }
 const joinText=m.joinCount===null?(m.complete?tx('qa.anc.joins_unrecorded'):tx('qa.anc.sql_wait')):(m.sqlCount>1?tx('qa.anc.joins_many',{s:m.sqlCount,n:m.joinCount}):tx('qa.anc.joins_n',{n:m.joinCount}));
 const lead=m.complete&&!m.known?tx('qa.anc.incomplete'):m.complete
  ?`${tx('qa.anc.lead',{a:m.all.length,b:m.usedTables.length,j:joinText})}${m.contextOnly.length?`${tx('qa.anc.lead_unused',{n:m.contextOnly.length})}`:''}`
  :`${tx('qa.anc.lead_wait',{a:m.all.length,b:m.rels.length})}`;
 const used=m.usedObjects.length?m.usedObjects.map(o=>dqObjectRow(o,a.term_expansions)).join(''):`<div class="qa-proof-empty">${m.complete?(m.known?tx('qa.anc.no_tables'):tx('qa.anc.no_list')):tx('qa.anc.used_wait')}</div>`;
 let relationNote='';
 if(!m.complete)relationNote=tx('qa.anc.rel_wait',{n:m.rels.length});
 else if(m.joinCount===0)relationNote=tx('qa.anc.rel_none');
 else if(m.joinCount===null)relationNote=tx('qa.anc.rel_unknown');
 else relationNote=`${m.sqlCount>1?tx('qa.anc.rel_many',{s:m.sqlCount,n:m.joinCount}):tx('qa.anc.rel_one',{n:m.joinCount})}${tx('qa.anc.rel_basis',{n:m.rels.length})}`;
 const ev=m.all.filter(o=>(o.hits||[]).length),LIM=20;
 const evidence=ev.length?`<details><summary>${tx('qa.anc.show_matches',{n:ev.length})}</summary><div class="qa-evidence">${ev.map(o=>`<div><code>${esc(o.table)}</code>　${dqMatches(o,a.term_expansions)}</div>`).join('')}</div></details>`:'';
 const relEvidence=m.rels.length?`<details><summary>${tx('qa.anc.show_joins',{n:m.rels.length})}</summary><div class="qa-evidence">${m.rels.slice(0,LIM).map(r=>{const st=EST[r.status]||EST.gap;const key=r.key_src==='name_mismatch'?`<span style="color:#9a5b0a">${tx('qa.anc.key_dropped',{key:esc(r.dropped_key||'')})}</span>`:(r.key_src==='note'?`<span class="muted">${tx('qa.anc.key_note')}</span>`:(r.has_key===false?`<span style="color:#9a5b0a">${tx('qa.anc.key_none')}</span>`:''));return `<div class="qa-rel-row"><span style="color:${st.c}">${r.hop===2?'⋈⋈':'⋈'}</span> <code>${esc(r.key||'')}</code> <span class="muted">${esc(r.verb||'关联')} · ${esc(st.n)}</span> ${key}</div>`;}).join('')}${m.rels.length>LIM?`<div class="qa-proof-meta">${tx('qa.anc.more_joins',{n:m.rels.length-LIM})}</div>`:''}</div></details>`:'';
 const inner=`<div class="qa-proof">
  ${a.fallback?`<div class="qa-proof-alert">${esc(a.fallback)}</div>`:''}${a.focus_miss?`<div class="qa-proof-alert">${tx('qa.anc.focus_miss',{n:esc(a.focus_miss)})}</div>`:''}${a.scope_warning?`<div class="qa-proof-alert">${esc(a.scope_warning)}</div>`:''}
  <div class="qa-proof-lead">${lead}</div>
  <div class="qa-proof-flow">
   <div class="qa-proof-step"><div class="k">${tx('qa.anc.s1')}</div><div class="v">${esc(a.question||tx('qa.anc.no_question'))}</div><div class="s">${tx('qa.anc.s1_d')}</div></div>
   <div class="qa-proof-step"><div class="k">${tx('qa.anc.s2')}</div><div class="v">${esc(nm)}</div><div class="s">${total==null?tx('qa.anc.no_total'):tx('qa.anc.types',{n:esc(total)})}${m.ont.relations!=null?`${tx('qa.anc.relations',{n:esc(m.ont.relations)})}`:''}</div></div>
   <div class="qa-proof-step"><div class="k">${tx('qa.anc.s3')}</div><div class="v">${tx('qa.anc.s3_n',{n:m.all.length})}</div><div class="s">${tx('qa.anc.s3_d',{n:m.rels.length})}</div></div>
   <div class="qa-proof-step actual"><div class="k">${tx('qa.anc.s4')}</div><div class="v">${m.complete?(m.known?tx('qa.anc.s4_n',{n:m.usedTables.length}):tx('qa.anc.unconfirmed')):tx('qa.anc.writing')}</div><div class="s">${m.complete?joinText:tx('qa.anc.wait')}</div></div>
  </div>
  <div class="qa-proof-grid">
   <section class="qa-proof-panel actual"><h5>${m.complete&&!m.known?tx('qa.anc.tables_rec'):tx('qa.anc.tables_used')} <span class="n">${tx('qa.anc.once')}</span></h5><div class="qa-object-list">${used}</div></section>
   <section class="qa-proof-panel"><h5>${tx('qa.anc.why')} <span class="n">${tx('qa.anc.by_match')}</span></h5><div class="qa-reason-list">${reasons}</div></section>
  </div>
  <section class="qa-proof-panel"><h5>${tx('qa.anc.joins_h')}</h5><div class="qa-relation-note ${m.joinCount===0?'zero':''}">${esc(relationNote)}</div>${m.contextOnly.length?`<div class="qa-proof-meta">${tx('qa.anc.unused',{n:m.contextOnly.length})}</div>${dqTableChips(m.contextOnly,12)}`:''}${evidence}${relEvidence}<details><summary>${tx('qa.anc.show_graph')}</summary>${dqAnchorGraph(a,m)}</details></section>
  ${(a.metrics||[]).length?`<div class="qa-proof-meta">${tx('qa.anc.metrics')}${a.metrics.slice(0,LIM).map(x=>`${esc(x.name)} <code>${esc(dqMetricSource(x))}</code>`).join(tx('qa.bar.sep'))}</div>`:''}
 </div>`;
 const summary=`${tx('qa.anc.summary',{n:m.all.length})}${m.complete?(m.known?tx('qa.anc.summary_used',{n:m.usedTables.length,j:joinText}):tx('qa.anc.summary_part')):''}`;
 return bare?inner:`<details class="dq-exec" open style="margin:8px 0"><summary class="qa-proof-summary">${summary}</summary>${inner}</details>`;
}

// 指标分层与状态的显示名;没有登记的取值原样显示
// 指标按多列公式计算时没有单独的来源列,只写表名
function dqMetricSource(m){return [m.table,m.col].filter(Boolean).join('.');}
function dqLayer(layer){return ({atomic:tx('qa.anc.l.atomic'),derived:tx('qa.anc.l.derived'),composite:tx('qa.anc.l.composite'),'原子指标':tx('qa.anc.l.atomic'),'派生指标':tx('qa.anc.l.derived'),'复合指标':tx('qa.anc.l.composite')})[layer]||layer;}
function dqMetricStatus(status){return ({candidate:tx('qa.anc.m.candidate'),verified:tx('qa.anc.m.verified'),certified:tx('qa.anc.m.certified'),deprecated:tx('qa.anc.m.deprecated')})[status];}

function dqAncBar(a){
 const bar=$('#dq_ancbar');if(!bar)return;DQ_ANC_LAST=a;
 const m=dqAnchorModel(a);
 if(!m.all.length&&!m.usedTables.length){bar.style.display='none';return;}
 const nm=(m.ont.names||[]).join(tx('qa.bar.sep'))||tx('qa.bar.unnamed'),joinLabel=m.complete?(m.joinCount===null?tx('qa.bar.join_unknown'):(m.sqlCount>1?tx('qa.bar.joins_total',{n:m.sqlCount}):tx('qa.bar.joins'))):tx('qa.bar.sql_pending');
 const usage=m.empty?'<span class="qa-bar-chip">'+tx('qa.bar.empty')+'</span>':
  `<span class="qa-bar-chip actual"><b>${m.known?m.usedTables.length:'—'}</b> ${tx('qa.bar.used')}</span><span class="qa-bar-chip actual"><b>${m.complete?(m.joinCount===null?'—':m.joinCount):'—'}</b> ${joinLabel}</span>`;
 bar.style.display='block';bar.innerHTML=`<div class="hd"><span>${tx('qa.bar.title')}</span><span class="ont">${esc(nm)}</span><span class="fun"><span class="qa-bar-chip"><b>${m.all.length}</b> ${tx('qa.bar.candidates')}</span>${usage}</span>${m.complete&&m.contextOnly.length?`<span class="qa-bar-note">${tx('qa.bar.unused',{n:m.contextOnly.length})}</span>`:''}${a.fallback?`<span class="qa-proof-alert" style="margin:0;padding:3px 7px">${esc(a.fallback)}</span>`:''}<span class="act"><button type="button" class="qa-link" onclick="dqAncToggle()">${DQ_ANC_OPEN?tx('qa.bar.collapse'):tx('qa.bar.expand')}</button><button type="button" class="qa-link" onclick="dqAncHighlight()" title="${tx('qa.bar.locate_title')}">${tx('qa.bar.locate')}</button></span></div>${DQ_ANC_OPEN?`<div class="body">${dqAnchorHTML(a,true)}</div>`:''}`;
}
function dqAncToggle(){DQ_ANC_OPEN=!DQ_ANC_OPEN;dqAncBar(DQ_ANC_LAST);}
function dqGraphHighlight(a){
 const m=dqAnchorModel(a),set=new Set(),uploads=new Map();
 for(const o of a.objects||[]){
  if(!o?.key||!o.table)continue;
  set.add(o.key);
  const table=String(o.table).toLowerCase();
  if(table.startsWith('up.'))uploads.set(o.key,table);
 }
 return {key:m.ont.keys?.[0]||'demo',set,uploads,used:m.used,complete:m.complete,known:m.known};
}
function dqAncHighlight(){
 if(!DQ_ANC_LAST)return;
 GRAPH_HL=dqGraphHighlight(DQ_ANC_LAST);
 const gk=GRAPH_HL.key;
 document.querySelector('[data-p=graph]').click();setTimeout(()=>{const sel=$('#g_sel');if(!sel)return;if(![...sel.options].some(o=>o.value===gk)){toast(tx('qa.anc.no_graph'),false);return;}if(sel.value===gk){drawGraph(gk);return;}sel.value=gk;drawGraph(gk);},350);
}
