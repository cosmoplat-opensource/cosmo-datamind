/* 指标中心的图谱切换、计算规则与溯源 — DR-054 / DR-186 / DR-187。 */
// 指标状态(DR-054):certified 业务已确认 > verified 已核验 > candidate 待核验；旧形状指标只有启发式计算规则
const MST={certified:'ok',verified:'ok',candidate:'warn',deprecated:'evt',heuristic:'warn'};
function mstLabel(st){return Object.hasOwn(MST,st)?tx('metric.status.'+st):st||'-';}
function mLayer(ly){return ['atomic','derived','composite'].includes(ly)?tx('metric.layer.'+ly):ly;}
function mStatus(x){return x.status||(x.measure&&x.measure.agg?'candidate':'heuristic');}
function mstTag(st,label){return `<span class="tag ${Object.hasOwn(MST,st)?MST[st]:'evt'}">${esc(label||mstLabel(st))}</span>`;}
function mCaliber(x){if(!(x.measure&&x.measure.agg))return '';
 if(x.measure.agg==='ratio')return (x.unit==='%'?'100 × ':'')+'SUM('+x.measure.col+') / SUM('+x.measure.denominator+')'+(I18N.lang==='en'?'':' · '+x.measure.basis);
 if(x.measure.agg==='period_end')return tx('metric.rule.period_end',{keys:(x.measure.keys||[]).join(tx('metric.sep'))});
 const a=x.measure.agg.toUpperCase().replace('COUNT_DISTINCT','COUNT DISTINCT'),c=x.measure.col||'*';
 const f=(x.filters||[]).map(f=>`${f.col} ${f.op}${f.value!==undefined&&f.value!==null?' '+JSON.stringify(f.value):''}`).join(' AND ');
 return `${a}(${c})${f?' WHERE '+f:''}${x.time&&x.time.col?tx('metric.rule.by')+x.time.col+'/'+((x.time.grain||['month'])[0]):''}`;}
function mGraph(){return ($('#m_sel')&&$('#m_sel').value)||'demo';}
const METRIC_REQUEST_TIMEOUT = 30000;
const metricRequest = (url, options) => J(url, {...options, timeoutMs: METRIC_REQUEST_TIMEOUT});
let M_GRAPHS=null, M_GRAPHS_LOADING=null, M_METRICS_REQUEST=0, M_LINEAGE_REQUEST=0, M_DATA=null, M_DETAIL=null;
async function metrics({keepDetails=false}={}){
 // DR-186: only the current request may update the table and its summary.
 const request=++M_METRICS_REQUEST, body=$('#m_body'), kpi=$('#m_kpi');
 const details=keepDetails?$('#m_lineage'):null;
 if(!details){M_DATA=M_DETAIL=null;body.innerHTML=`<div class="muted" role="status">${tx('metric.loading')}</div>`;kpi.textContent='';}
 const fail=message=>{
  if(details)toast(message,false);
  else body.innerHTML=`<div class="muted" role="alert">${esc(message)}</div><button type="button" onclick="metrics()">${tx('metric.retry')}</button>`;
  return false;
 };
 if(!M_GRAPHS){
  const graphs=await (M_GRAPHS_LOADING??=JL('/api/graphs',METRIC_REQUEST_TIMEOUT).finally(()=>{M_GRAPHS_LOADING=null;}));
  if(request!==M_METRICS_REQUEST)return false;
  if(!graphs)return fail(tx('metric.graphs_failed'));
  if(!graphs.length){pageNotice('metrics','no_graph');return false;}
  pageNotice('metrics');
  M_GRAPHS=graphs;
  const sel=$('#m_sel');
  sel.innerHTML=graphOptions(M_GRAPHS,g=>g.name);
  if(M_GRAPHS.some(g=>g.id==='demo'))sel.value='demo';
 }
 const g=mGraph(), m=await metricRequest('/api/metrics?graph='+encodeURIComponent(g));
 if(request!==M_METRICS_REQUEST||g!==mGraph())return false;
 if(m.error)return fail(m.error);
 if(!details)body.innerHTML='<div class="card" id="m_lineage" style="display:none"></div><div id="m_tables"></div>';
 M_DATA=m;metricTables();
 return true;
}
// 按名称、表和说明查找,点状态标签只看该状态;能直接计算的排在前面
let M_STATUS='';
const M_ORDER=['certified','verified','candidate','heuristic','deprecated'];
function metricFilter(){if(M_DATA)metricTables();}
function metricPick(status){M_STATUS=M_STATUS===status?'':status;metricTables();}
function metricShown(list){const q=($('#m_find')?.value||'').trim().toLowerCase(),rank=x=>{const i=M_ORDER.indexOf(mStatus(x));return i<0?9:i;};
 return list.filter(x=>(!M_STATUS||mStatus(x)===M_STATUS)&&(!q||[x.name,x.table,x.value_col,x.desc].some(v=>String(v||'').toLowerCase().includes(q)))).sort((a,b)=>rank(a)-rank(b));}
function metricTables(){
 const m=M_DATA, cnt={};Object.values(m).forEach(a=>(a||[]).forEach(x=>{const st=mStatus(x);cnt[st]=(cnt[st]||0)+1;}));
 $('#m_kpi').innerHTML=['certified','verified','candidate','deprecated','heuristic'].filter(k=>cnt[k]).map(k=>`<button type="button" class="tag m-pick ${MST[k]||''}" aria-pressed="${M_STATUS===k}" onclick="metricPick(${jsAttr(k)})">${esc(mstLabel(k))} ${cnt[k]}</button>`).join('')+(cnt.heuristic?`<div class="muted fs-12 mt-6">${tx('metric.heuristic_note',{n:cnt.heuristic})}</div>`:'');
 $('#m_tables').innerHTML=
  Object.entries(m).map(([k,all])=>[k,all,metricShown(all)]).filter(([,all,arr])=>arr.length||!all.length).map(([k,all,arr])=>`<div class="card"><h3>${esc(mLayer(k))} <span class="muted">${arr.length===all.length?all.length:arr.length+' / '+all.length} ${tx('metric.table_hint')}</span></h3>
  <div class="scroll m-table"><table><tr>${['name','status','rule','table','value','unit','desc'].map(c=>`<th>${tx('metric.col.'+c)}</th>`).join('')}</tr>`+
  arr.map(x=>`<tr class="cursor-hand" onclick="lineage(${jsAttr(x.id||x.name)})"><td><b>${esc(x.name)}</b></td><td>${mstTag(mStatus(x))}${x.suspension?'<div class="muted">'+esc(x.suspension)+'</div>':''}</td><td><code class="fs-12">${esc(mCaliber(x))||`<span class=muted>${tx('metric.undeclared')}</span>`}</code></td><td>${esc(x.table)}</td><td>${esc(x.value_col)}</td><td>${esc(x.unit)}</td><td>${esc(x.desc||x.formula)}</td></tr>`).join('')+'</table></div></div>').join('');
}
// 切换语言:用已取得的数据重画;只有计算规则一行由服务端按语言生成,要再读一次。正在读取时按新语言重新读取。
async function metricsRefreshLang(){
 if(!M_DATA)return metrics();
 metricTables();
 const el=$('#m_lineage');
 if(!el||el.style.display==='none')return;
 if(!M_DETAIL)return lineage(el.dataset.metric);
 const detail=M_DETAIL, redraw=()=>{
  const typed=['#ml_who','#ml_reason'].map(id=>[id,$(id)&&$(id).value]);
  lineageRender(el);
  for(const [id,value] of typed)if($(id)&&value!=null)$(id).value=value;
 };
 redraw();
 if(!detail.c.is_contract)return;
 const lang=I18N.lang, c=await metricRequest(metricContractUrl(mGraph(),detail.name));
 if(detail!==M_DETAIL||lang!==I18N.lang||el!==$('#m_lineage')||c.error||c.version!==detail.c.version)return;
 detail.c=c;redraw();
}
function metricContractUrl(g,name){return '/api/metric/contract?graph='+encodeURIComponent(g)+'&name='+encodeURIComponent(name)+'&lang='+I18N.lang;}
async function metricReadjudicate(){const g=mGraph(), view=M_METRICS_REQUEST;toast(tx('metric.rechecking'));
 const d=await metricRequest('/api/metric/adjudicate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:g})});
 if(d.error){toast(d.error,false);return;}
 toast(tx('metric.rechecked',{rules:d.contracts,verified:d.verified}),true);
 if(view===M_METRICS_REQUEST&&g===mGraph())metrics();
}
async function metricStatus(name,status){const g=mGraph(), details=$('#m_lineage');const who=($('#ml_who')&&$('#ml_who').value.trim())||'';const reason=($('#ml_reason')&&$('#ml_reason').value.trim())||'';
 if(status==='certified'&&!who){toast(tx('metric.need_reviewer'),false);$('#ml_who').focus();return;}
 try{localStorage.setItem('rv_reviewer',who);}catch(e){}
 const d=await metricRequest('/api/metric/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:g,metric:name,status,reviewer:who,reason,version:details?.dataset.version})});
 if(d.error){toast(d.error,false);return;}
 toast(tx('metric.set_to',{status:mstLabel(status)}),true);
 if(details&&details===$('#m_lineage')&&g===mGraph()&&await metrics({keepDetails:true})&&details.dataset.metric===name)lineage(name);
}
async function lineage(name){
 const el=$('#m_lineage');if(!el)return;
 const g=mGraph(), request=++M_LINEAGE_REQUEST;
 el.dataset.metric=name;M_DETAIL=null;
 el.style.display='block';
 el.innerHTML='<p class="muted" role="status">'+tx('metric.detail_loading')+'</p>';
 const query='?graph='+encodeURIComponent(g)+'&name='+encodeURIComponent(name);
 const [d,c]=await Promise.all([metricRequest('/api/metric/lineage'+query),metricRequest(metricContractUrl(g,name))]);
 if(request!==M_LINEAGE_REQUEST||el!==$('#m_lineage')||g!==mGraph())return;
 if(d.error||c.error){el.innerHTML=`<h3>${esc(name)}</h3><div class="muted" role="alert">${esc(d.error||c.error)}</div><button type="button" onclick="lineage(${jsAttr(name)})">${tx('metric.retry')}</button>`;return;}
 if(c.version!==d.version){el.textContent=tx('metric.version_changed');return;}
 el.dataset.version=d.version||'';
 M_DETAIL={name,d,c};lineageRender(el);
 el.scrollIntoView({behavior:'smooth'});
}
function lineageRender(el){
 const {name,d,c}=M_DETAIL;
 const m=d.metric||{},ly=m.layer,st=mStatus(m),ev=m.evidence||{},ref=ev.reference||{};
 const srcLine=d.source_table
   ? `<b>${tx('metric.d.source')}</b>: ${esc([d.source_table,d.source_col].filter(Boolean).join('.'))} <a href="#" onclick="event.preventDefault();document.querySelector('[data-p=catalog]').click();setTimeout(()=>tbl(${jsAttr((d.source_table||'').toLowerCase())}),400)">${tx('metric.d.open_table')}</a>`
   : `<b>${tx('metric.d.source')}</b>: <span class="muted">${ly==='derived'?tx('metric.d.derived'):ly==='composite'?tx('metric.d.composite'):tx('metric.d.unbound')}</span>`;
 const isC=!!(c&&c.is_contract);
 const evLine=isC?`<div class="step"><b>${tx('metric.d.evidence')}</b>: ${ev.executed?`<span class="tag ok">${tx('metric.d.executed')}</span>`:`<span class="tag warn">${tx('metric.d.not_executed')}</span>`}`+
   (ev.match===true?`<span class="tag ok">${tx('metric.d.match')}</span>`:ev.match===false?`<span class="tag warn">${tx('metric.d.mismatch')}</span>`:`<span class="tag evt">${tx('metric.d.no_reference')}</span>`)+
   (ref.source?`<span class="muted">${tx('metric.d.reference')}${esc(ref.source)}${ref.note?' · '+esc(ref.note):''}</span>`:'')+(ev.error?`<div class="muted" style="color:var(--warn)">${esc(ev.error)}</div>`:'')+
   (ev.value!==undefined?`<div class="muted">${tx('metric.d.value')}${esc(String(ev.value))}${m.unit?' '+esc(m.unit):''}${ev.checked_at?tx('metric.d.checked_at')+esc(ev.checked_at):''}</div>`:'')+`</div>`:'';
 const dims=(c&&c.allowed_dimensions)||null;
 const dimLine=dims?`<div class="step"><b>${tx('metric.d.dimensions')}</b>: ${(dims.columns||[]).map(x=>`<code>${esc(x)}</code>`).join(' ')||`<span class=muted>${tx('metric.d.none')}</span>`}${(dims.objects||[]).length?tx('metric.d.linked')+dims.objects.map(o=>`${esc(o.object)}${o.role?tx('metric.d.role',{role:esc(o.role)}):''}<span class="muted">(${esc(o.table)}${o.fan_out_risk?tx('metric.d.fan_out'):''})</span>`).join(tx('metric.sep')):''}</div>`:'';
 const prov=(m.provenance||[]).map(p=>`${esc(p.kind||'-')}:${esc(p.source||'')}`).join('; ');
 const who=localStorage.getItem('rv_reviewer')||'';
 const actions=isC?`<div class="step" style="border-top:1px dashed #E5E9F2;padding-top:8px">
   <div class="row gap-8 flex-wrap items-center">
    ${tx('metric.d.reviewer')} <input id="ml_who" placeholder="${tx('metric.d.reviewer_hint')}" value="${esc(who)}" style="width:140px"> ${tx('metric.d.reason')} <input id="ml_reason" placeholder="${tx('metric.d.reason_hint')}" style="width:260px">
    ${st!=='certified'?`<button onclick="metricStatus(${jsAttr(name)},'certified')" title="${tx('metric.d.certify_title')}">${tx('metric.d.certify')}</button>`:''}
    ${st!=='deprecated'?`<button class="ghost" onclick="metricStatus(${jsAttr(name)},'deprecated')">${tx('metric.d.deprecate')}</button>`:''}
    ${(st==='certified'||st==='deprecated')?`<button class="ghost" onclick="metricStatus(${jsAttr(name)},'candidate')">${tx('metric.d.withdraw')}</button>`:''}
   </div><div class="muted mt-4">${tx('metric.d.verified_rule')}</div></div>`
  :`<div class="step muted">${tx('metric.d.legacy')}</div>`;
 el.innerHTML=`<h3>${esc(m.name||name)} ${mstTag(st)}<span class="tag ok">${esc(mLayer(ly))}</span>${m.unit?`<span class="tag" style="background:#F4F4F5;color:#606266">${esc(m.unit)}</span>`:''}${m.certified_by?`<span class="muted fs-12">${tx('metric.d.reviewer')} ${esc(m.certified_by)}${m.certified_at?' · '+esc(m.certified_at):''}</span>`:''}</h3>
  ${isC?`<div class="step"><b>${tx('metric.d.rule')}</b>: <code>${esc(c.caliber||'')}</code></div><div class="step"><b>${tx('metric.d.sql')}</b>: <code class="fs-12 keep-breaks">${esc(c.compiled_sql||c.compile_error||'')}</code></div>`:''}
  ${m.desc?`<div class="step"><b>${tx('metric.d.desc')}</b>: ${esc(m.desc)}</div>`:''}
  <div class="step">${srcLine}</div>${govMetric(d)}${d.formula?`<div class="step"><b>${tx('metric.d.formula')}</b>: ${esc(d.formula)}</div>`:''}
  ${evLine}${dimLine}
  ${prov?`<div class="step"><b>${tx('metric.d.origin')}</b>: <span class="muted">${prov}</span></div>`:''}
  ${(d.inputs||[]).length?`<div class="step"><b>${tx('metric.d.inputs')}</b>: ${d.inputs.map(i=>`<a href="#" onclick="event.preventDefault();lineage(${esc(JSON.stringify(i))})">${esc(i)}</a>`).join(tx('metric.sep'))}</div>`:''}
  <div class="step"><b>${tx('metric.d.used_by',{n:(d.referenced_by||[]).length})}</b>: ${(d.referenced_by||[]).map(r=>`${esc(r.object)}<span class="muted">(${esc(r.kind)})</span>`).join(tx('metric.sep'))||`<span class=muted>${tx('metric.d.not_used')}</span>`}</div>
  <div class="step"><b>${tx('metric.d.code')}</b>: <code>${esc(m.id||'-')}</code>${m.review_reason?` · <span class="muted">${esc(m.review_reason)}</span>`:''}</div>${actions}`;}
