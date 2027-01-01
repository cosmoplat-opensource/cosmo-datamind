/* 深度问数页:输入、数据范围、技能、模式和报告。 */
let CHAT_HIST=[];
async function chatInit(){
 if(!DQ_CONV && !$('#dq_stream').innerHTML.trim()){$('#dq_stream').innerHTML=dqHero();$('#dqv_deep').classList.add('dqv-empty');}
 dqRenderHist();dqRenderAtts();
 const m=APP_DATA.context&&!APP_DATA.context.has_ontology?{}:await J('/api/metrics');     // 没有本体就没有指标,不必去问
 if(m.error){$('#iq_info').textContent=m.error;return;}
 $('#iq_sel').innerHTML=Object.entries(m).map(([k,arr])=>`<optgroup label="${esc(k)}">`+arr.filter(x=>x.table&&(x.value_col||x.measure?.agg)&&!x.suspension).map(x=>`<option value="${esc(x.id||x.name)}" data-version="${esc(x.model_version)}">${esc(x.name)} · ${esc(x.id||x.table)}</option>`).join('')+'</optgroup>').join('');}
async function instantQ(){const n=$('#iq_sel').value;if(!n)return;
 const version=$('#iq_sel').selectedOptions[0].dataset.version;
 const d=await J('/api/metric/quick?name='+encodeURIComponent(n)+'&version='+encodeURIComponent(version));
 if(d.error){$('#iq_chart').style.display='none';$('#iq_info').textContent=d.error;return}
 $('#iq_info').textContent=`${d.source} · ${d.agg}${d.unit?' · '+d.unit:''}${d.agg_note?' · '+d.agg_note:''}${d.status?' · '+mstLabel(d.status):''}`;  // 一并展示聚合方式说明(如比率取月均为近似)，透明不误导
 const el=$('#iq_chart');el.style.display='block';
 appMetricChart(el,d);}
let DQ_CONV=null, DQ_UID=0, DQ_ATTS=[];
// 示例问题取自所选本体里能直接计算的指标;没有这样的指标时不显示
const egHTML=()=>'<div class="egs"></div>';
async function dqExamples(){const box=$('#dq_stream .egs');if(!box)return;
 const graph=(DQ_DS&&DQ_DS.graphs||[])[0]||(APP_DATA.context||{}).default_graph;if(!graph)return;
 const d=await J('/api/metric/options?graph='+encodeURIComponent(graph));if(!box.isConnected)return;
 if(d.error){box.innerHTML=`<span class="muted" role="alert">${esc(tx('qa.eg.failed',{error:d.error}))}</span>`;return;}
 if(!Array.isArray(d.metrics))return;
 box.innerHTML=askExamples(d.metrics,I18N.lang==='en').slice(0,4).map(q=>`<button type="button" class="eg" onclick="dqAskEg(this.textContent)">${esc(q)}</button>`).join('');}
async function dqUpload(input){const fs=[...(input.files||[])];if(!fs.length)return;
 const fd=new FormData();fs.forEach(f=>fd.append('files',f));input.value='';
 toast(tx('qa.att.uploading'));
 const d=await J('/api/build/upload',{method:'POST',body:fd});
 if(d.error){toast(tx('qa.att.failed',{error:d.error}),false);return;}
  (d.tables||[]).forEach(t=>{if(t.table&&!t.error)DQ_ATTS.push({name:t.table,rows:t.rows});if(t.long_table)DQ_ATTS.push({name:t.long_table,rows:tx('qa.att.long')});});
  (d.saved||[]).filter(n=>!/\.(csv|tsv)$/i.test(n)).forEach(n=>DQ_ATTS.push({name:n,rows:tx('qa.att.file')}));
  dqRenderAtts();toast(tx('qa.att.done'),true);}
function dqRenderAtts(){$('#dq_atts').innerHTML=DQ_ATTS.map((a,i)=>`<span class="dq-att"><b>${esc(a.name)}</b> <span class="muted">${typeof a.rows==='number'?tx('qa.att.rows',{n:a.rows}):esc(''+a.rows)}</span> <span class="x" onclick="DQ_ATTS.splice(${i},1);dqRenderAtts()">✕</span></span>`).join('');}
// ── 数据源 / 技能 弹窗(仿平台)──
let DQ_DS={graphs:[],tables:[],allTables:true}, DQ_SKILL='demo-deep-qa', DQ_GRAPHS=null, DQ_TABLES=null;
async function dqOpenDs(){dqDsBegin();$('#dq_dsmodal').style.display='flex';dqDsTab('graph');}
let DQ_DS_SEQ=0;async function dqDsTab(t){const seq=++DQ_DS_SEQ;   // 连续切换页签时,只渲染最后一次切换的结果:晚到的本体列表不能盖掉数据表列表
 $('#dstab_graph').classList.toggle('on',t==='graph');$('#dstab_table').classList.toggle('on',t==='table');
 const body=$('#dq_ds_body');body.innerHTML=`<div class="muted">${tx('common.loading')}</div>`;
 if(t==='graph'){
  if(!DQ_GRAPHS)DQ_GRAPHS=await JL('/api/graphs');if(seq!==DQ_DS_SEQ)return;
  if(!DQ_GRAPHS){body.innerHTML=`<div class="muted">${tx('qa.ds.graph_failed')}</div>`;return;}
  const sel=new Set(DQ_DS.graphs);
  const qgs=DQ_GRAPHS.filter(g=>g.queryable);
  body.innerHTML=`<label style="display:block;margin-bottom:6px;font-size:13px;cursor:pointer"><input type="checkbox" id="ds_all_g" ${qgs.length&&qgs.every(g=>sel.has(g.id))?'checked':''} onchange="dqDsAllG(this.checked)"> ${tx('qa.ds.all_graphs',{n:`<b id="ds_gcount">${sel.size}</b>`})}</label>
   <div class="muted fs-12 mb-10">${tx('qa.ds.graph_hint')}</div>
   <div class="ds-grid">`+DQ_GRAPHS.map(g=>`<div class="ds-card ${sel.has(g.id)?'sel':''}" data-g="${esc(g.id)}" onclick="dqDsToggleG(${esc(JSON.stringify(g.id))})" style="${g.queryable?'':'opacity:.58;cursor:not-allowed'}" title="${esc(g.reason||'')}"><div class="ck">${g.queryable?'✓':'—'}</div><div class="nm">${esc(g.name)}</div><div class="ds">${tx('qa.ds.graph_meta',{nodes:g.nodes,edges:g.edges})} · ${g.queryable?tx('qa.ds.queryable',{n:g.available_table_count||0}):tx('qa.ds.not_queryable')}</div></div>`).join('')+`</div>`;
 }else{
  if(!DQ_TABLES)DQ_TABLES=await JL('/api/tables');if(seq!==DQ_DS_SEQ)return;
  if(!DQ_TABLES){body.innerHTML=`<div class="muted">${tx('qa.ds.table_failed')}</div>`;return;}
  const sel=new Set(DQ_DS.tables);
  body.innerHTML=`<label style="display:block;margin-bottom:10px;font-size:13px;cursor:pointer"><input type="checkbox" id="ds_notable" ${DQ_DS.allTables?'checked':''} onchange="dqDsSetAllTables(this.checked)"> ${tx('qa.ds.no_table')}</label>
   <input id="ds_tsearch" aria-label="${tx('qa.ds.search_label')}" placeholder="${tx('qa.ds.search')}" oninput="dqDsTblFilter()">
   <div class="ds-grid" id="ds_tgrid">`+DQ_TABLES.map(t=>`<div class="ds-card ${sel.has(t.name)?'sel':''}" data-t="${esc(t.name)}" role="button" tabindex="0" aria-pressed="${sel.has(t.name)}" onclick="dqDsToggleT(${esc(JSON.stringify(t.name))})"><div class="ck" aria-hidden="true">✓</div><div class="nm">${esc(t.name)}</div><div class="ds">${tx('qa.ds.table_meta',{rows:t.rows??'-',cols:t.cols??'-'})}</div></div>`).join('')+`</div>`;
 }}
function dqDsConfirm(){dqDsCommit();}
async function dqOpenSkill(){$('#dq_skmodal').style.display='flex';const body=$('#dq_sk_body');body.innerHTML=`<div class="muted">${tx('common.loading')}</div>`;
 let sinked=[];try{sinked=await J('/api/chat/skills');}catch(e){}
 const cards=[{id:'demo-deep-qa',name:'demo-deep-qa',builtin:true,desc:tx('qa.sk.demo_desc')}]
  .concat((sinked||[]).map(s=>({id:s.id,name:(s.question||s.id).slice(0,24),desc:tx('qa.sk.saved_desc',{n:s.analyses?s.analyses.length:0}),used:s.analyses?s.analyses.length:0})));
 body.innerHTML=cards.map(c=>`<div class="sk-card ${DQ_SKILL===c.id?'sel':''}" onclick="dqSkillPick(${esc(JSON.stringify(c.id))})"><div class="grow"><div class="nm">${esc(c.name)}<span class="badge">${tx(c.builtin?'qa.sk.builtin':'qa.sk.saved')}</span></div><div class="ds">${esc(c.desc)}</div></div></div>`).join('')
  +`<div class="muted ta-center mt-8">${tx('qa.sk.single')}</div>`;}
function dqSkillPick(id){DQ_SKILL=id;$('#dq_skill_lbl').textContent=tx('qa.skill',{name:id||tx('qa.skill_auto')});$('#dq_skill_chip').title=$('#dq_skill_lbl').textContent;document.querySelectorAll('#dq_sk_body .sk-card').forEach(c=>c.classList.remove('sel'));if($('#dq_skmodal').style.display!=='none')dqOpenSkill();}
function dqHero(){
 if(typeof dqHeroScoped==='function')return dqHeroScoped();
 return `<div class="dq-hero"><h1>${tx('qa.hero.title')}</h1><p>${tx('qa.hero.broken')}</p>`
  +egHTML()+`</div>`;
}
function dqAskEg(q){$('#chat_q').value=q;ask();}
function dqToggleSide(){const s=$('#dq_side');if(s)s.classList.toggle('collapsed');}

let DQ_MODE='deep';
function dqMode(m){DQ_MODE=m;['deep','instant','report','diag'].forEach(x=>{const el=$('#mode_'+x);if(el)el.classList.toggle('on',x===m)});
 $('#dqv_deep').style.display=(m==='deep'||m==='diag')?'flex':'none';
 // 根因诊断与深度问数共用同一视图容器：切过去要清掉深度问数的锚定条，免得指向另一条链路
 if(m==='diag'&&typeof dqAncBar==='function'){DQ_ANC_LAST=null;dqAncBar(null);}
 $('#dqv_instant').style.display=m==='instant'?'block':'none';
 $('#dqv_report').style.display=m==='report'?'block':'none';
 const inp=$('#chat_q');if(inp)inp.setAttribute('data-i18n-placeholder',m==='diag'?'qa.diag_placeholder':'qa.input_placeholder');inp.placeholder=tx(inp.getAttribute('data-i18n-placeholder'));
 if(m==='report')dqReport();}
function dqReport(){const el=$('#dq_report');const conv=DQ_CONV||dqAllConv()[0];disposeCharts(el);
 if(!conv||!(conv.turns||[]).length){el.innerHTML=`<div class="dq-hero" style="height:auto;padding:70px 20px"><h1>${tx('qa.mode.report')}</h1><p>${tx('qa.report.empty')}</p></div>`;return;}
 let html=`<div class="dq-report"><div class="rp-hd"><h1>${esc(conv.title||tx('qa.report.title'))}</h1>
   <div class="rp-meta">COSMO DataMind · ${tx('qa.report.meta',{n:conv.turns.length})} · ${new Date().toLocaleString(I18N.lang==='en'?'en-US':'zh-CN')}</div></div>`;
 conv.turns.forEach((t,i)=>{const d=t.d||{};html+=`<div class="rp-sec"><h2>${i+1}. ${esc(t.q)}</h2>`;
  if(d.narrative)html+=`<div class="rp-insight">${dqMD(d.narrative)}</div>`;
  (d.results||[]).forEach((r,j)=>{const data=dqData(r),cols=data.columns;
   html+=`<h3>${esc(r.title)}</h3>${cols.length>1?`<div class="chart" id="rpc_${i}_${j}"></div>`:''}<div class="muted fs-12 mt-4">${tx('qa.report.data',{rows:esc(dqRowSummary(data)),n:cols.length,names:cols.map(c=>esc(dqColumn(c))).join(tx('qa.bar.sep'))})}</div>${govCheckSummary(r)}`;});
  html+=`</div>`;});
 html+=`<div class="rp-foot">${tx('qa.report.foot',{name:esc(dqScopeReportName(conv.scope))})}</div>
  <div class="mt-14"><button class="ghost" onclick="window.print()">${tx('qa.report.print')}</button></div></div>`;
 el.innerHTML=html;
 conv.turns.forEach((t,i)=>{((t.d&&t.d.results)||[]).forEach((r,j)=>{const c=el.querySelector('#rpc_'+i+'_'+j);if(c)dqChart(c,r);});});}
function dqNew(){dqAbort();DQ_CONV=null;window.DQ_VIEW_MODE='new';CHAT_HIST=[];DQ_ANC_LAST=null;dqAncBar(null);$('#dq_save_warning').hidden=true;disposeCharts($('#dq_stream'));$('#dq_stream').innerHTML=dqHero();dqRenderHist();$('#dqv_deep').classList.add('dqv-empty');dqMode('deep');if(typeof a11yScan==='function')a11yScan();}
