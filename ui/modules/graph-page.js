/* 本体图谱页:列表、绘图、节点与关系详情。 */
// 对象的完整记录:定义、属性及来源、证据。在页面内的对话框里显示,Esc 或关闭按钮收起
async function objDetail(k,oid){
 const d=await J('/api/ont/object/'+encodeURIComponent(k)+'/'+encodeURIComponent(oid));
 if(d.error){toast(d.error,false);return;}
 const line=(key,value)=>value?`<div><b>${tx('graph.rec.'+key)}</b> ${esc(value)}</div>`:'';
 const box=document.createElement('dialog');box.className='g-record';box.setAttribute('aria-labelledby','g_record_title');
 box.innerHTML=`<div class="row items-center"><h3 id="g_record_title">${esc(d.cn||d.name)}</h3><span class="muted">${esc(KNM(d.kind))} · ${esc((d.tables||[]).join(tx('qa.bar.sep'))||d.table||tx('graph.rec.no_table'))}</span><span class="grow"></span><button type="button" class="ghost" data-close>${tx('common.close')}</button></div>
  ${line('bfo',d.bfo)}${line('maturity',d.maturity)}${line('definition',d.definition)}${line('example',d.example)}${line('counter',d.counterExample)}${line('source',(d.provenance||{}).directSource)}
  <h4>${tx('graph.rec.attrs',{n:(d.attrs||[]).length})}</h4><div class="scroll"><table><tr><th>${tx('graph.rec.col')}</th><th>${tx('graph.rec.cn')}</th><th>${tx('graph.rec.type')}</th><th>${tx('graph.rec.from')}</th></tr>${(d.attrs||[]).map(a=>`<tr><td>${esc(a.col)}</td><td>${esc(a.cn||'')}</td><td>${esc(a.type||'')}</td><td>${esc((a.sources||[]).join('/'))}</td></tr>`).join('')}</table></div>
  ${d.reused_from?`<h4>${tx('graph.rec.isa95')}</h4><pre>${esc(JSON.stringify(d.reused_from,null,1))}</pre>`:''}${d.foundational_kind?`<h4>${tx('graph.rec.ufo')}</h4><pre>${esc(JSON.stringify(d.foundational_kind,null,1))}</pre>`:''}
  <h4>${tx('graph.rec.evidence')}</h4><pre>${esc(JSON.stringify(d.evidence,null,1))}</pre>`;
 box.querySelector('[data-close]').onclick=()=>box.close();
 box.addEventListener('close',()=>box.remove());
 document.body.append(box);box.showModal();}
let gChart;
function expOnt(fmt){location='/api/graph/'+encodeURIComponent($('#g_sel').value)+'/export.'+fmt;}
// 「可读」「全图」是仅有的两个会重置视图的入口;窗口尺寸变化不会覆盖用户自己平移、缩放后的位置(见 graph-render.js)。
function gReadable(){if(gChart)gChart.__setView('readable');}
function gFitAll(){if(gChart)gChart.__setView('all');}
function gZoom(scale){if(!gChart)return;try{gChart.zoomTo(Math.max(.2,Math.min(2.5,gChart.getZoom()*scale)));}catch(_){}}
// 为缺定义对象提出属加种差定义、正例和反例；生成内容仍需人工复核。
async function enrichOnt(btn){const k=$('#g_sel').value;if(!k)return;
 if(btn){btn.disabled=true;btn.textContent=tx('graph.enrich.running');}
 const P=(p)=>appFetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:k})}).then(x=>x.json());
 try{
  const r=await P('/api/ont/enrich');
  if(r.error)(window.toast||alert)(tx('graph.enrich.error')+r.error);
  if(btn)btn.textContent=tx('graph.enrich.mapping');
  const g=await P('/api/ont/reground');                 // 顺带把通用「关联」标注具体动词、接地到 BFO
  const parts=[r.note,g.note].filter(Boolean);
  (window.toast||alert)(tx('graph.enrich.done')+(parts.join(' · ')||tx('graph.enrich.ok')));
  drawGraph(k);
 }catch(e){(window.toast||alert)(tx('graph.enrich.failed')+e);}
 finally{if(btn){btn.disabled=false;btn.textContent=tx('graph.enrich');}}}
async function promoteMaturity(key,oid,mat){            // 成熟度人审:candidate/Provisional → Released 等
 try{const r=await appFetch('/api/ont/maturity',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:key,object:oid,maturity:mat})}).then(x=>x.json());
  if(r.error){(window.toast||alert)(r.error);return;}
  toast(tx('graph.mat.changed',{name:matName(r.maturity)}),true);
  const n=GRAPH_CUR.nodes.find(x=>x.id===oid);if(n){n.maturity=mat;showNodeDetail(n);}
 }catch(e){(window.toast||alert)(tx('graph.mat.failed')+e);}}
// 图谱下拉统一分组渲染：精选/场景样例/构建历史 三组 optgroup(全站三个选择器共用，消散乱堆叠)
const _GCAT=()=>[['curated',tx('graph.group.curated')],['scenario',tx('graph.group.scenario')],['built',tx('graph.group.built')]];
function graphOptions(gs,label){
 return _GCAT().map(([cat,gl])=>{const items=gs.filter(g=>(g.cat||'curated')===cat);
  if(!items.length)return '';
  return `<optgroup label="${esc(gl)}">`+items.map(g=>`<option value="${esc(g.id)}">${esc(label(g))}</option>`).join('')+`</optgroup>`;}).join('');
}
let G_DELETED_SELECTION=false, G_LIST_SEQ=0;
function clearGraphSelection(message,info=''){
 G_DELETED_SELECTION=true;
 $('#g_sel').value='';
 gQaSync(null);
 if(gChart){gChart.destroy();gChart=null;}
 GRAPH_CUR={key:'',nodes:[],edges:[]};
 GRAPH_HL=null;
 $('#g_canvas').textContent=message;
 $('#g_info').textContent=info;
 $('#g_legend').textContent='';
 $('#g_detail').style.display='none';
 $('#g_hlbar').style.display='none';
}
window.addEventListener('ontology-lifecycle-changed',e=>{
 DQ_GRAPHS=null;
 loaded.graph=0;
 if(e.detail.state!=='deleted')return;
 const keys=e.detail.legacy_keys||[];
 if(keys.includes($('#g_sel')?.value)){
  ++G_LIST_SEQ;  // 删除前发出的列表请求不再更新当前选择。
  clearGraphSelection(tx('graph.deleted'));
 }
 if(keys.includes(BC.base))bcIterClear();
});
async function graphs(pref){const seq=++G_LIST_SEQ;const got=await J('/api/graphs'),ok=Array.isArray(got),gs=ok?got:[];
 if(seq!==G_LIST_SEQ)return;            // 只认最后一次调用:重访重取与「在本体图谱中查看」先后返回不定
 pageNotice('graph',!ok?'failed':gs.length||G_DELETED_SELECTION?'':'no_graph',got&&got.error,()=>graphs(pref));
 if(ok)DQ_GRAPHS=gs;                   // 请求失败时保留原来的列表,不用空列表顶替
 $('#g_sel').innerHTML=graphOptions(gs,g=>tx('graph.option',{name:g.name,nodes:g.nodes,edges:g.edges}));
 $('#g_sel').onchange=()=>{G_DELETED_SELECTION=false;const k=$('#g_sel').value;gQaSync(k);drawGraph(k);};
 if(pref&&!gs.some(g=>g.id===pref)){
  clearGraphSelection(tx('graph.unavailable'),tx('graph.unavailable_hint'));
  return;
 }
 if(G_DELETED_SELECTION&&!pref){$('#g_sel').value='';gQaSync(null);return;}
 const want=pref||gs[0]?.id;
 if(want){G_DELETED_SELECTION=false;$('#g_sel').value=want;gQaSync(want);drawGraph(want);}}
// 业务分类决定节点颜色，关系状态决定线型和颜色。
const GKIND=Object.fromEntries(Object.keys(KIND).map(k=>[k,{fill:KCOL(k)+'12',stroke:KCOL(k),text:KCOL(k)}]));
// 关系状态 → 边样式:**集中定义**,本体图谱(G6 画布)与深度问数锚定子图(内联 SVG)共用。
// 此前两处各有一套配色(图谱 verified=灰实线，锚定 verified=绿)，同一语义两种颜色，看图易误判。
// path(两跳可达)是锚定特有的「推导所得」概念，故与 inferred 同族(紫点线)，不占用 verified 的灰。
const EST={verified:{c:'#8394ab',w:1.7,d:null},asserted:{c:'#4a5ff3',w:1.5,d:[2,2]},
           inferred:{c:'#a855f7',w:1.3,d:[1,3]},candidate:{c:'#d56600',w:1.5,d:[5,4]},
           gap:{c:'#ff7d00',w:1.2,d:[4,3],get n(){return tx('graph.est.gap')}},path:{c:'#a855f7',w:1.2,d:[1,3],get n(){return tx('graph.est.path')}}};
const estDash=st=>(st&&st.d?st.d.join(' '):'');
const GEST=EST;   // 兼容既有引用名
let GRAPH_CUR={key:'demo',nodes:[],edges:[]};
// 共享 G6 渲染(本体图谱 + 建模工作台复用，统一布局/配色/自适应)
let GRAPH_HL=null;      // 本次问数的候选对象和结果 SQL 引用的表
let graphDrawSequence=0, graphDetailSequence=0;
async function drawGraph(k){const seq=++graphDrawSequence;++graphDetailSequence;$('#g_detail').style.display='none';const g=await J('/api/graph/'+k);if(G_DELETED_SELECTION||seq!==graphDrawSequence)return;
 if(g.error||!Array.isArray(g.nodes)){$('#g_info').textContent=g.error||tx('graph.load_failed');return;}
 const business=gvGraphLayer(g);
 appGraphInitialLayout(g);
 GRAPH_CUR={key:k,nodes:g.nodes,edges:g.edges};
 $('#g_info').textContent=tx('graph.count',{nodes:g.nodes.length,edges:g.edges.length});
 // 元数据覆盖率仅用于定位待补项，不代表本体完备性。
 if(business)J('/api/ont/completeness/'+k).then(cp=>{if(seq===graphDrawSequence&&cp&&cp.score!=null&&GRAPH_CUR.key===k){const c=cp.score>=70?'#15803d':cp.score>=40?'#b45309':'#b91c1c';
  $('#g_info').innerHTML=`${esc(tx('graph.count',{nodes:g.nodes.length,edges:g.edges.length}))} · <span title="${esc(tx('graph.coverage_hint',{d:cp.objects.withDefinition,o:cp.objects.total,x:cp.objects.withCounterExample,m:cp.relations.grounded,r:cp.relations.total}))}" style="color:${c};font-weight:600">${esc(tx('graph.coverage',{n:cp.score}))}</span>`;}}).catch(()=>{});
 const kset=[...new Set(g.nodes.map(n=>n.kind))].filter(x=>x);
 // 图例:对象类型(色块)+ 图中出现的关系状态(线型与颜色,附文字,不只靠颜色区分)
 const sset=[...new Set(g.edges.map(e=>e.status))].filter(x=>EST[x]);
 $('#g_legend').innerHTML=kset.map(x=>`<span class="tag" style="background:${KCOL(x)}22;color:${KCOL(x)}">${esc(KNM(x))}</span>`).join('')
  +sset.map(x=>`<span class="muted fs-12 ml-8 nowrap"><svg width="26" height="8" aria-hidden="true" style="vertical-align:middle"><line x1="1" y1="4" x2="25" y2="4" stroke="${EST[x].c}" stroke-width="2"${EST[x].d?` stroke-dasharray="${EST[x].d.join(' ')}"`:''}/></svg> ${esc(rvStatusName(x))}</span>`).join('');
 if(gChart){try{gChart.destroy();}catch(_){}gChart=null;}
 $('#g_canvas').textContent='';
 const hl=(business&&GRAPH_HL&&GRAPH_HL.key===k)?GRAPH_HL:null;
 const hb=$('#g_hlbar');
 if(hl&&hb){const inG=g.nodes.filter(x=>hl.set.has(x.id)).length;
  const matched=g.nodes.filter(x=>gNodeUsed(x,hl)).length;
  const evidence=hl.known?tx('graph.hl.used',{n:matched})
   :hl.complete?tx('graph.hl.partial',{n:matched}):tx('graph.hl.waiting');
  hb.style.display='block';
  hb.innerHTML=`<b style="color:#3046cf">${esc(tx('graph.hl.title'))}</b>　${esc(tx('graph.hl.count',{total:g.nodes.length,n:inG})+evidence+(matched?tx('graph.hl.style'):''))}`
   +`　<a href="#" onclick="GRAPH_HL=null;drawGraph(${jsAttr(k)});return false">${esc(tx('graph.hl.clear'))}</a>`;
  if(inG===0)toast(tx('graph.hl.none'),false);}
 else if(hb)hb.style.display='none';
 gChart=g6render('g_canvas',g,($('#g_layout')&&$('#g_layout').value)||'dagre',{onNode:showNodeDetail,onEdge:showEdgeDetail,hl:hl});}
async function showEdgeDetail(e){
 const seq=++graphDetailSequence;
 if(e.relation_kind&&e.relation_kind!=='business')return gvGraphDetail(e);
 const k=GRAPH_CUR.key,det=$('#g_detail'),params=new URLSearchParams({s:e.s,t:e.t,role:e.role||''});
 det.style.display='block';det.scrollTop=0;det.textContent=tx('graph.edge.loading');
 const rd=await J('/api/ont/relation/'+encodeURIComponent(k)+'?'+params).catch(()=>({error:tx('graph.edge.failed')}));
 if(seq!==graphDetailSequence||k!==GRAPH_CUR.key)return;
 if(rd.error){det.textContent=rd.error;return;}
 const target=rvKey(e),semantic=rd.semantic_status||rd.semantic;
 det.innerHTML=`<span onclick="$('#g_detail').style.display='none'" style="position:absolute;top:8px;right:10px;cursor:pointer;color:#909399;font-size:15px" title="${esc(tx('graph.close'))}">✕</span>
  ${rvRelationDetail(rd,GRAPH_CUR.nodes)}
  ${rd.note?`<div class="step">${esc(tx('graph.edge.note'))}　${esc(rd.note)}</div>`:''}${rd.grounding_status==='mapped'?`<div class="step" title="${esc(tx('graph.edge.mapped_hint'))}">${esc(tx('graph.edge.mapping'))}　<code>${esc(rd.founded_relation)}</code> <span class="muted">${esc(rd.grounding_iri||'')}${rd.temporal?' · '+esc(rd.temporal):''}</span></div>`:`<div class="step">${esc(tx('graph.edge.mapping'))}　<span class="tag warn">${esc(tx('graph.edge.unmapped'))}</span> <span class="muted">${esc(rd.grounding_reason||tx('graph.edge.unmapped_why'))}</span></div>`}${semantic&&semantic!=='skipped'?`<div class="step">${esc(tx('graph.edge.semantic'))} ${rvSemanticStatus(semantic)}</div>`:''}
  ${rd.usable===false&&rd.evidence_status!=='configured'?`<div class="step">${esc(tx('graph.edge.unusable'))}</div>`:''}
  <div class="step" style="margin-top:8px;border-top:1px solid #EEF1F6;padding-top:8px">${esc(tx('graph.edge.review'))}
   <button class="ghost" onclick="gEdgeOp('confirm_relation',${jsAttr(target)})">${esc(tx('graph.edge.confirm'))}</button>
   <button class="ghost" onclick="gEdgeOp('reject_relation',${jsAttr(target)})">${esc(tx('graph.edge.reject'))}</button>
   <button class="ghost" onclick="gEdgeOp('verb',${jsAttr(target)},${jsAttr(rd.verb||'')})">${esc(tx('graph.edge.verb'))}</button>
   <a href="#" class="ml-6" onclick="event.preventDefault();goReview(GRAPH_CUR.key)">${esc(tx('graph.edge.queue'))} ↗</a></div>`;}
function gEdgeOp(op,key,verb){rvmOpen(op,'rel:'+key,tx('review.rel_name')+key,verb==null?{}:{verb},true);}
function showNodeDetail(n){if(!n)return;const seq=++graphDetailSequence;if(n.governance)return gvGraphDetail(n);const rel=GRAPH_CUR.edges.filter(x=>x.s===n.id||x.t===n.id);
 const det=$('#g_detail');det.style.display='block';det.scrollTop=0;
 det.innerHTML=`<span onclick="$('#g_detail').style.display='none'" style="position:absolute;top:8px;right:10px;cursor:pointer;color:#909399;font-size:15px" title="${esc(tx('graph.close'))}">✕</span>
  <h3 style="padding-right:18px">${esc(n.name)}</h3><div class="muted mb-6">${esc(KNM(n.kind))} · ${esc(tx('graph.node.fields',{n:n.fields||0}))} ${rvObjectStatus(n)}</div>
  <div id="gd_desc" class="step" style="background:#F7F9FF;border-radius:6px;padding:8px 10px;border-bottom:0">${esc(tx('graph.node.loading'))}</div>
  <div id="gd_iof"></div>${govNode(n)}
  <h3 class="gd-h mt-10">${esc(tx('graph.node.tables'))}(${(n.tables||[]).filter(Boolean).length})</h3>`+((n.tables||[]).filter(Boolean).map(t=>`<div class="step">${esc(t)} <a href="#" onclick="event.preventDefault();document.querySelector('[data-p=catalog]').click();setTimeout(()=>tbl(${jsAttr(t)}),400)">${esc(tx('graph.node.browse'))}↗</a></div>`).join('')||(['event','action'].includes(n.kind)?`<div class="muted">${esc(tx('graph.node.by_rule',{kind:KNM(n.kind)}))}</div>`:`<div class="muted">${esc(tx('graph.node.no_table'))}</div>`))+
  `<div id="gd_acts"></div><h3 class="gd-h mt-10">${esc(tx('graph.node.metrics'))} <span class="muted" id="gd_metn"></span></h3><div id="gd_mets"><div class="muted">${esc(tx('graph.loading'))}</div></div>
  <h3 class="gd-h mt-10">${esc(tx('graph.node.relations'))}(${rel.length})</h3>`+(rel.slice(0,12).map(r=>`<div class="step">${r.s===n.id?'→':'←'} ${esc(r.verb)}${r.role?' · '+esc(r.role):''} <b>${esc(r.s===n.id?r.t:r.s)}</b> <span class="muted">${esc(rvStatusName(r.status))}</span></div>`).join('')||`<div class="muted">${esc(tx('graph.none'))}</div>`)+
  `<h3 class="gd-h mt-10">${esc(tx('graph.node.columns'))} <span class="muted" id="gd_attr_n"></span></h3><div id="gd_attrs"><div class="muted">${esc(tx('graph.loading'))}</div></div>
  <div class="mt-10"><button class="ghost" onclick="objDetail(${esc(JSON.stringify(GRAPH_CUR.key))},${esc(JSON.stringify(n.id))})">${esc(tx('graph.node.evidence'))}↗</button></div>`;
 // 异步取对象详情：说明/描述、业务指标(编码+描述+类型)、字段(列名/中文/类型)
 J('/api/ont/object/'+encodeURIComponent(GRAPH_CUR.key)+'/'+encodeURIComponent(n.id)).then(d=>{
  if(seq!==graphDetailSequence||det.style.display==='none')return;
  const dsc=$('#gd_desc');if(dsc)dsc.textContent=d.summary||d.description||tx('graph.node.no_desc');
  const iof=$('#gd_iof');if(iof){                       // IOF/BFO 语义标注(借鉴 Industrial Ontology Foundry)
   const bits=[];
   if(d.bfo)bits.push(`<span class="tag" style="background:#eef2ff;color:#4a5ff3" title="${esc(tx('graph.node.bfo'))}">BFO · ${esc(d.bfo)}</span>`);
   const mat=d.maturity||'';if(mat)bits.push(`<span class="tag" style="background:${mat==='Released'?'#e7f7ec':'#fff4e5'};color:${mat==='Released'?'#15803d':'#b45309'}" title="${esc(tx('graph.node.maturity'))}">${esc(matName(mat))}</span>`);
   if(d.isPrimitive)bits.push(`<span class="tag" style="background:#f3f4f6;color:#6b7280" title="${esc(tx('graph.node.primitive_hint'))}">${esc(tx('graph.node.primitive'))}</span>`);
   let h=bits.length?`<div style="margin:6px 0;display:flex;gap:6px;flex-wrap:wrap">${bits.join('')}</div>`:'';
   if(d.definition)h+=`<div class="step"><b>${esc(tx('graph.node.definition'))}</b> ${esc(d.definition)}</div>`;
   if(d.example)h+=`<div class="step"><b>${esc(tx('graph.node.example'))}</b>:${esc(d.example)}</div>`;
   if(d.counterExample)h+=`<div class="step" style="border-left:2px solid #f0a;padding-left:8px"><b>${esc(tx('graph.node.counter'))}</b>:${esc(d.counterExample)}</div>`;
   const ds=(d.provenance&&d.provenance.directSource)||'';if(ds)h+=`<div class="step muted fs-12">${esc(tx('graph.node.source'))}:${esc(ds)}</div>`;
   if(d.kind==='action'&&d.action_spec){const a=d.action_spec;h+=`<div class="step"><b>${esc(tx('graph.act.binding'))}</b>: ${esc(a.binding_status||tx('graph.act.unbound'))} · ${esc(a.invocable?tx('graph.act.invocable'):tx('graph.act.candidate'))} · ${esc(tx('graph.act.mode'))}:${esc(a.execution_mode||tx('graph.act.unset'))}</div><div class="step muted">${esc(tx('graph.act.writeback'))}:${esc(a.real_writeback?tx('graph.act.wb_on'):tx('graph.act.wb_off'))}</div>`;}
   const mv=d.maturity||'Provisional';                  // 成熟度人审 promote(IOF 治理)
   h+=`<div class="step fs-12">${esc(tx('graph.node.review'))}:${['Provisional','Released','Deprecated'].map(m=>m===mv?`<b style="color:#4a5ff3">${esc(matName(m))}</b>`:`<a href="#" onclick="event.preventDefault();promoteMaturity(${jsAttr(GRAPH_CUR.key)},${jsAttr(n.id)},'${m}')">${esc(matName(m))}</a>`).join(' · ')}</div>`;
   iof.innerHTML=h;}
  const mets=d.metrics||[];const mn=$('#gd_metn');if(mn)mn.textContent='('+mets.length+')';
  const me=$('#gd_mets');if(me)me.innerHTML=mets.length?mets.slice(0,20).map(m=>`<div class="step"><span class="tag" style="font-size:12px;background:#EEF2FF;color:#4A5FF3">${esc(m.type)}</span> <b>${esc(m.name)}</b>${m.unit?' <span class="muted">'+esc(m.unit)+'</span>':''}<div class="muted fs-12">${esc(tx('graph.met.code'))} ${esc(m.code||'-')}${m.table?` · ${esc(tx('graph.met.table'))} ${esc(m.table)}`:''}${m.desc?' · '+esc(m.desc):''}</div></div>`).join(''):`<div class="muted">${esc(tx('graph.met.none'))}</div>`;
  const attrs=d.attrs||[];const nc=$('#gd_attr_n');if(nc)nc.textContent='('+attrs.length+')';
  const el=$('#gd_attrs');if(el)el.innerHTML=attrs.length?(`<div class="scroll" style="max-height:180px;border:1px solid var(--line);border-radius:var(--rs)"><table><tr><th>${esc(tx('graph.col.name'))}</th><th>${esc(tx('graph.col.label'))}</th><th>${esc(tx('graph.col.type'))}</th></tr>`+attrs.map(a=>`<tr><td><code>${esc(a.col)}</code></td><td>${esc(a.cn||'')}</td><td class="muted">${esc(a.type||'')}</td></tr>`).join('')+'</table></div>'):`<div class="muted">${esc(tx('graph.col.none'))}</div>`;
 }).catch(()=>{if(seq!==graphDetailSequence)return;['#gd_desc','#gd_mets','#gd_attrs'].forEach(s=>{const el=$(s);if(el)el.innerHTML=`<span class="muted">${esc(tx('graph.node.unavailable'))}</span>`;});});
 acTypes().then(ts=>{if(seq!==graphDetailSequence)return;const el=$('#gd_acts');if(!el)return;
  const tbl=(n.tables||[]).filter(Boolean).map(x=>String(x).toLowerCase());
  const mine=(ts||[]).filter(t=>t.id===n.action_id||(t.object_table&&tbl.includes(t.object_table.toLowerCase()))||t.object===n.name);
  if(mine.length)el.innerHTML=`<h3 class="gd-h mt-10">${esc(tx('graph.act.configured'))}(${mine.length})</h3>`
   +mine.map(t=>`<div class="step">${esc(t.cn)} <span class="tag ${t.risk==='high'?'warn':'ok'}" style="margin-left:4px">${esc(t.risk==='high'?tx('graph.act.approval'):tx('graph.act.direct'))}</span> <a href="#" onclick="event.preventDefault();acOpen(${jsAttr(t.id)})">${esc(tx('graph.act.start'))} ↗</a></div>`).join('');}).catch(()=>{});}
const matName=m=>({Provisional:tx('graph.mat.provisional'),Released:tx('graph.mat.released'),Deprecated:tx('graph.mat.deprecated')})[m]||m;
