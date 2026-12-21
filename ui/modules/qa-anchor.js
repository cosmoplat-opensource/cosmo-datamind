/* 深度问数 · 取数依据（DR-032 / DR-043）。
 * 分别展示候选表、选择依据和结果 SQL 引用的表。 */
var DQ_ANC_LAST=null, DQ_ANC_OPEN=false;
const DQ_ANC_C={'关键词命中':['#4A5FF3','#EEF2FF'],'数据源限定':['#4A5FF3','#EEF2FF'],'登记指标来源表':['#7c3aed','#F3EEFF'],
 '沿本体关系召回':['#0ea5e9','#E8F6FE'],'无命中·默认候选':['#94a3b8','#F1F5F9']};

function dqReasonInfo(reason){
 const m={
  '关键词命中':['关键词匹配','按问题用词、术语扩展词或字段名匹配'],
  '数据源限定':['用户限定的数据表','由本次选择的数据源或数据表明确限定'],
  '登记指标来源表':['指标来源表','问题提到的指标在本体中登记的计算来源表'],
  '沿本体关系召回':['关联表','与已选对象有直接关系的表'],
  '无命中·默认候选':['默认候选','未匹配到关键词时选取的表']};
 return m[reason]||[reason||'其他依据','按本体规则选入的表'];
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
 const rows=[...terms].map(([key,items])=>`术语扩展：${esc(key)} → ${[...items].map(esc).join('、')}`);
 if(other.length)rows.push(`匹配词：${other.map(esc).join('、')}`);
 return rows.join('<br>');
}
function dqObjectRow(o,expansions){
 const detail=o.outside?'该表不在候选清单中':dqMatches(o,expansions);
 return `<div class="qa-object"><span class="mark">✓</span><div class="main"><div class="cn">${esc(dqObjectName(o))}</div>`+
  `${dqObjectCode(o)}${detail?`<div class="why">${detail}</div>`:''}</div></div>`;
}
function dqTableChips(objects,limit){
 const xs=(objects||[]).slice(0,limit||50).map(o=>`<span title="${esc(o.reason||'')}">${esc(dqObjectName(o))}${dqObjectCode(o)}</span>`);
 if((objects||[]).length>xs.length)xs.push(`<span>另有 ${(objects||[]).length-xs.length} 张</span>`);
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
 let svg=`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" style="max-width:none;display:block;margin:auto" role="img" aria-label="候选表与连接关系图">`;
 drawn.forEach(r=>{const e=ends(r),st=EST[r.status]||EST.gap,others=order.filter(n=>n!==e[0]&&n!==e[1]).map(box);
  svg+=`<path d="${dqRoute(pos[e[0]],pos[e[1]],others,grid)}" fill="none" stroke="${st.c}" stroke-width="1.6"${estDash(st)?` stroke-dasharray="${estDash(st)}"`:''}><title>${esc(r.key||'')}</title></path>`;});
 order.forEach(n=>{const o=all[n],p=pos[n],c=DQ_ANC_C[o.reason]||DQ_ANC_C['关键词命中'],on=m.used.has(String(o.table||'').toLowerCase());
  const tb=String(o.table||''),label=dqObjectName(o),shown=fit(label,'650 15px',on?40:24);
  svg+=`<g><title>${esc(label)} · ${esc(tb)} · ${esc(o.reason||'')}</title><rect x="${p.x-NW/2}" y="${p.y-NH/2}" width="${NW}" height="${NH}" rx="7" fill="${on?'#effaf3':c[1]}" stroke="${on?'#16924b':c[0]}" stroke-width="${on?2.4:1}"${m.known&&!on?' opacity="0.58"':''}/>`+
   `<text x="${p.x}" y="${p.y-4}" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="${on?'650':'500'}" fill="#273244">${esc(shown)}${on?' ✓':''}</text>`+
   `<text x="${p.x}" y="${p.y+15}" text-anchor="middle" font-family="sans-serif" font-size="14" fill="#46576e">${esc(fit(tb===label?(on?'查询使用':'候选表'):tb,'14px',24))}</text></g>`;});
 svg+='</svg>';
 const est=Object.create(null);drawn.forEach(r=>{est[r.status]=(est[r.status]||0)+1;});
 const legend=Object.keys(est).map(k=>{const s=EST[k]||EST.gap;return `<span><i style="display:inline-block;width:14px;border-top:2px ${estDash(s)?'dashed':'solid'} ${s.c};margin-right:4px"></i>${esc(s.n)} ${est[k]}</span>`;}).join('');
 const note=(cut||cutR)?`<div class="qa-proof-meta">图中显示 ${keep.length} / ${all.length} 个节点、${drawn.length} / ${rels.length} 条关系。连线仅表示图内不同节点之间的关系，可展开候选连接依据核对。</div>`:'';
 return `<div class="qa-graph-wrap">${svg}<div class="qa-graph-legend">${legend}</div>${note}</div>`;
}

function dqAnchorHTML(a,bare){
 const m=dqAnchorModel(a);if(!m.all.length&&!m.usedTables.length)return '';
 const total=m.x.ontology_object_count??m.ont.objects,nm=(m.ont.names||[]).join('、')||'本体名称未记录';
 const reasons=Object.entries(m.grouped).map(([reason,objs])=>{const info=dqReasonInfo(reason);return `<div class="qa-reason"><div class="qa-reason-hd"><b>${esc(info[0])}</b><span class="count">${objs.length} 张</span></div><div class="desc">${esc(info[1])}</div>${dqTableChips(objs,4)}</div>`;}).join('');
 if(m.empty){
  const inner=`<div class="qa-proof"><div class="qa-proof-lead">本次没有返回结果集。下列候选表仅供核对问题范围。</div>
   <section class="qa-proof-panel"><h5>候选表的选择依据</h5><div class="qa-reason-list">${reasons}</div></section></div>`;
  return bare?inner:`<details class="dq-exec"><summary class="qa-proof-summary">候选表 ${m.all.length} 张 · 无查询结果</summary>${inner}</details>`;
 }
 const joinText=m.joinCount===null?(m.complete?'JOIN 次数未记录':'待 SQL 生成'):(m.sqlCount>1?`${m.sqlCount} 条 SQL 共 ${m.joinCount} 个 JOIN`:`${m.joinCount} 个 JOIN`);
 const lead=m.complete&&!m.known?'取数记录不完整，表数和连接次数未核实。下方仅列出记录中可识别的表。':m.complete
  ?`候选表共 <b>${m.all.length}</b> 张。查询使用 <b>${m.usedTables.length}</b> 张表，<b>${joinText}</b>。${m.contextOnly.length?`另有 ${m.contextOnly.length} 张候选表未用于本次查询。`:''}`
  :`已选择 <b>${m.all.length}</b> 张候选表和 <b>${m.rels.length}</b> 条候选连接关系。SQL 生成后可查看实际用表。`;
 const used=m.usedObjects.length?m.usedObjects.map(o=>dqObjectRow(o,a.term_expansions)).join(''):`<div class="qa-proof-empty">${m.complete?(m.known?'结果 SQL 未引用数据表。':'未保存可核实的用表清单。'):'SQL 生成后可查看 FROM 和 JOIN 引用的表。'}</div>`;
 let relationNote='';
 if(!m.complete)relationNote=`已列出 ${m.rels.length} 条候选连接关系，实际连接以执行的 SQL 为准。`;
 else if(m.joinCount===0)relationNote=`查询未使用 JOIN 子句。`;
 else if(m.joinCount===null)relationNote=`显式 JOIN 次数未核实，请查看结果中的 SQL。`;
 else relationNote=`${m.sqlCount>1?`本次 ${m.sqlCount} 条结果 SQL 合计包含 ${m.joinCount} 个 JOIN（逐条见结果区）`:`本次结果的 SQL 共包含 ${m.joinCount} 个 JOIN`}。本体提供了 ${m.rels.length} 条候选连接依据。具体采用哪条连接，请以结果区的“查看 SQL”为准。`;
 const ev=m.all.filter(o=>(o.hits||[]).length),LIM=20;
 const evidence=ev.length?`<details><summary>查看关键词匹配结果（${ev.length} 张表）</summary><div class="qa-evidence">${ev.map(o=>`<div><code>${esc(o.table)}</code>　${dqMatches(o,a.term_expansions)}</div>`).join('')}</div></details>`:'';
 const relEvidence=m.rels.length?`<details><summary>查看候选连接依据（${m.rels.length}）</summary><div class="qa-evidence">${m.rels.slice(0,LIM).map(r=>{const st=EST[r.status]||EST.gap;const key=r.key_src==='name_mismatch'?`<span style="color:#9a5b0a">键名不匹配，未采用 ${esc(r.dropped_key||'')}</span>`:(r.key_src==='note'?'<span class="muted">连接键取自备注</span>':(r.has_key===false?'<span style="color:#9a5b0a">未记录连接键</span>':''));return `<div class="qa-rel-row"><span style="color:${st.c}">${r.hop===2?'⋈⋈':'⋈'}</span> <code>${esc(r.key||'')}</code> <span class="muted">${esc(r.verb||'关联')} · ${esc(st.n)}</span> ${key}</div>`;}).join('')}${m.rels.length>LIM?`<div class="qa-proof-meta">另有 ${m.rels.length-LIM} 条候选依据。</div>`:''}</div></details>`:'';
 const inner=`<div class="qa-proof">
  ${a.fallback?`<div class="qa-proof-alert">${esc(a.fallback)}</div>`:''}${a.focus_miss?`<div class="qa-proof-alert">显式选择的 ${esc(a.focus_miss)} 张表不在该本体中，已改为按问题匹配。</div>`:''}${a.scope_warning?`<div class="qa-proof-alert">${esc(a.scope_warning)}</div>`:''}
  <div class="qa-proof-lead">${lead}</div>
  <div class="qa-proof-flow">
   <div class="qa-proof-step"><div class="k">1 · 查询问题</div><div class="v">${esc(a.question||'未记录问题')}</div><div class="s">识别问题中的业务对象与指标</div></div>
   <div class="qa-proof-step"><div class="k">2 · 本体范围</div><div class="v">${esc(nm)}</div><div class="s">${total==null?'对象类型数未记录':esc(total)+' 个对象类型'}${m.ont.relations!=null?` / ${esc(m.ont.relations)} 条关系`:''}</div></div>
   <div class="qa-proof-step"><div class="k">3 · 候选范围</div><div class="v">${m.all.length} 张候选表</div><div class="s">可用连接关系 ${m.rels.length} 条</div></div>
   <div class="qa-proof-step actual"><div class="k">4 · 结果 SQL</div><div class="v">${m.complete?(m.known?`${m.usedTables.length} 张表`:'未核实'):'生成中'}</div><div class="s">${m.complete?joinText:'等待执行结果'}</div></div>
  </div>
  <div class="qa-proof-grid">
   <section class="qa-proof-panel actual"><h5>${m.complete&&!m.known?'记录中的数据表':'查询使用的数据表'} <span class="n">同一张表只计一次</span></h5><div class="qa-object-list">${used}</div></section>
   <section class="qa-proof-panel"><h5>候选表的选择依据 <span class="n">按匹配方式分组</span></h5><div class="qa-reason-list">${reasons}</div></section>
  </div>
  <section class="qa-proof-panel"><h5>表间连接</h5><div class="qa-relation-note ${m.joinCount===0?'zero':''}">${esc(relationNote)}</div>${m.contextOnly.length?`<div class="qa-proof-meta">未用于查询的候选表（${m.contextOnly.length}）：</div>${dqTableChips(m.contextOnly,12)}`:''}${evidence}${relEvidence}<details><summary>查看关系图（技术证据）</summary>${dqAnchorGraph(a,m)}</details></section>
  ${(a.metrics||[]).length?`<div class="qa-proof-meta">命中指标：${a.metrics.slice(0,LIM).map(x=>`${esc(x.name)} <code>${esc(x.table||'')}.${esc(x.col||'')}</code>`).join('、')}</div>`:''}
 </div>`;
 const summary=`取数依据 · 候选 ${m.all.length} 张表${m.complete?(m.known?` · SQL 用 ${m.usedTables.length} 张表 · ${joinText}`:' · 取数依据不完整'):''}`;
 return bare?inner:`<details class="dq-exec" open style="margin:8px 0"><summary class="qa-proof-summary">${summary}</summary>${inner}</details>`;
}

function dqAncBar(a){
 const bar=$('#dq_ancbar');if(!bar)return;DQ_ANC_LAST=a;
 const m=dqAnchorModel(a);
 if(!m.all.length&&!m.usedTables.length){bar.style.display='none';return;}
 const nm=(m.ont.names||[]).join('、')||'本体名称未记录',joinLabel=m.complete?(m.joinCount===null?'JOIN 待确认':(m.sqlCount>1?`个 JOIN（${m.sqlCount} 条 SQL 合计）`:'个 JOIN')):'SQL 生成中';
 const usage=m.empty?'<span class="qa-bar-chip">无查询结果</span>':
  `<span class="qa-bar-chip actual"><b>${m.known?m.usedTables.length:'—'}</b> 张实际用表</span><span class="qa-bar-chip actual"><b>${m.complete?(m.joinCount===null?'—':m.joinCount):'—'}</b> ${joinLabel}</span>`;
 bar.style.display='block';bar.innerHTML=`<div class="hd"><span>本体约束</span><span class="ont">${esc(nm)}</span><span class="fun"><span class="qa-bar-chip"><b>${m.all.length}</b> 张候选表</span>${usage}</span>${m.complete&&m.contextOnly.length?`<span class="qa-bar-note">另有 ${m.contextOnly.length} 张候选表未使用</span>`:''}${a.fallback?`<span class="qa-proof-alert" style="margin:0;padding:3px 7px">${esc(a.fallback)}</span>`:''}<span class="act"><button type="button" class="qa-link" onclick="dqAncToggle()">${DQ_ANC_OPEN?'收起说明 ▴':'查看约束说明 ▾'}</button><button type="button" class="qa-link" onclick="dqAncHighlight()" title="在本体图谱中查看候选对象和查询用表">在图谱中定位 ↗</button></span></div>${DQ_ANC_OPEN?`<div class="body">${dqAnchorHTML(a,true)}</div>`:''}`;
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
 document.querySelector('[data-p=graph]').click();setTimeout(()=>{const sel=$('#g_sel');if(!sel)return;if(![...sel.options].some(o=>o.value===gk)){toast('该图谱不在图谱列表中，无法定位',false);return;}if(sel.value===gk){drawGraph(gk);return;}sel.value=gk;drawGraph(gk);},350);
}
