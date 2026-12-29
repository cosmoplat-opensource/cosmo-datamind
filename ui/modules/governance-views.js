/* Governance controls, separate from the business graph and its review actions. */
let gvCards=[];
const gvPath=path=>(path||[]).join(' → ');
const gvWhen=t=>t?new Date(t*1000).toLocaleString('zh-CN',{hour12:false}):'';
function gvAlerts(d){
 const schedule=d.monitor||{}, alerts=d.alerts||[];
 $('#gv_interval').value=String(schedule.interval||0);
 $('#gv_schedule').textContent=(schedule.interval?'下次检查 '+gvWhen(schedule.next_run):'未开启定时检查')+
  (schedule.last_run?' · 上次执行 '+gvWhen(schedule.last_run):'')+' · 仅在服务运行时执行';
 const active=alerts.filter(a=>a.state!=='resolved'),closed=alerts.filter(a=>a.state==='resolved');
 $('#gv_alerts').innerHTML=(active.length?`<strong>未关闭的质量预警 · ${active.length}</strong>`:'')+active.map(a=>{
  const ck=a.check||{}, assigned=a.state==='acknowledged';
  const impact=[...new Set((a.impact||[]).filter(t=>t.state!=='draft').flatMap(t=>[t.name,...(t.actions||[])]))];
  return `<section data-alert-id="${esc(a.id)}"><b>${assigned?'已认领':'待处理'} · ${esc(a.name)}</b>　${esc(a.field)}
   <div>${ck.state==='unchecked'?'适用范围内无数据':ck.rows!=null?Number(ck.invalid)+' / '+Number(ck.rows)+' 行异常':esc(gvStates[ck.state])}　责任方 ${esc(a.owner)} · ${esc(a.opened_at)}</div>
   ${gvrReasons(ck)?'<div>异常原因　'+esc(gvrReasons(ck))+'</div>':''}
   <div>影响范围　${impact.map(esc).join('、')||'本字段'}</div>
   ${assigned?`<div>由 ${esc(a.ack_by)} 认领 · ${esc(a.ack_at)}　${esc(a.note)}</div>`:
    '<div class="gv-tools"><label>处理人<input aria-label="处理人"></label><label>处理说明<input aria-label="处理说明" placeholder="选填"></label><button class="ghost" data-op="ack">认领预警</button></div>'}
   <small>认领后仍会限制受影响的问数与动作。修复后可重新检查。</small></section>`;
 }).join('')+(closed.length?`<details><summary>已关闭预警 · 最近 ${closed.length} 条</summary>${closed.map(a=>
   `<div>${[a.name,a.field,a.ack_by,a.note,a.resolution,a.closed_at].filter(Boolean).map(esc).join(' · ')}</div>`).join('')}</details>`:'');
}
function gvCandidateTerms(c){
 if(c.state!=='draft'||(c.cde_code&&c.technical_at)||!c.suggested_aliases?.length)return '';
 return `<fieldset><legend>勾选确认采用的别名</legend>${c.suggested_aliases.map(a=>
  `<label><input type="checkbox" data-alias="${esc(a)}"> ${esc(a)} <small>来自${esc(c.alias_sources?.[a]||'文档')}</small></label>`).join('')}</fieldset>`;
}
function gvSign(c){
 if(!c.cde_code||c.state!=='draft')return '';
 if(c.technical_at)return `<p class="gv-ok">技术复核已完成 · ${esc(c.technical_reviewer)} · ${esc(c.technical_at)}，请由另一位业务同事确认发布。</p>
 <label>核对业务口径<textarea aria-label="核对业务口径" readonly maxlength="500">${esc(c.definition)}</textarea></label>`;
 return `<div class="gv-tools"><label>核对技术口径<textarea aria-label="核对技术口径">${esc(c.technical)}</textarea></label>
  <label>技术复核人<input aria-label="技术复核人" placeholder="姓名或工号"></label>
  <button data-op="technical">完成技术复核</button></div>`;
}
async function gvRevise(id){
 const c=gvCards.find(i=>i.id===id);
 if(!c)return;
 const form=$('#gv_new');
 form.open=false;
 form.inert=true;
 $('#gv_table').value=c.table;
 try{await gvColumns();}finally{form.inert=false;}
 if($('#gv_table').value!==c.table)return;
 form.dataset.replaces=id;
 for(const key of gvFields){
  if(key==='table')continue;
  const val={document:'',sql:'',technical_reviewer:'',version:'',kind:'reference',asset_type:'物理表',...c}[key];
  $('#gv_'+key).value=['version','technical_reviewer'].includes(key)?'':Array.isArray(val)?val.join('、'):val??'';
 }
 for(const o of $('#gv_actions').options)o.selected=c.actions.includes(o.value);
 $('#gv_parse').textContent='';
 $('#gv_revision').textContent='正在修订 '+c.name+' · '+(c.version||'当前版')+'。请填写新版本号。'+(c.expression?'不填写新脚本将沿用 '+c.expression:'');
 $('#gv_cancel').hidden=false;
 form.open=true;
 $('#gv_suggestions').textContent='';
 $('#gv_status').textContent='';
 form.scrollIntoView({block:'start'});
}
function gvEndRevision(){
 delete $('#gv_new').dataset.replaces;
 $('#gv_revision').textContent='';
 $('#gv_cancel').hidden=true;
}
function gvGraphLayer(g){
 const selector=$('#g_layer');
 const overlay=g.governance||{};
 const current=selector.value;
 if(overlay.layers){
  selector.innerHTML=Object.entries(overlay.layers).map(([key,label])=>gvOption(key,({business:tx('graph.layer.business'),annotation:tx('graph.layer.annotation'),lineage:tx('graph.layer.lineage'),constraint:tx('graph.layer.constraint')})[key]||label)).join('');
  selector.value=Object.hasOwn(overlay.layers,current)?current:'business';
 }
 const mode=selector.value, business=mode==='business';
 const list=$('#g_evidence');
 $('#g_detail').style.display='none';
 list.hidden=business;
 list.innerHTML='';
 if(business)return true;
 const edges=(overlay.edges||[]).filter(e=>e.relation_kind===mode);
 const keep=new Set(edges.flatMap(e=>[e.s,e.t]));
 g.nodes=(overlay.nodes||[]).filter(n=>keep.has(n.id));
 g.edges=edges;
 const names=new Map(g.nodes.map(n=>[n.id,n.name]));
 const title=selector.selectedOptions[0].textContent;
 list.innerHTML=edges.length?`<span>${esc(title)} · 已发布</span>`+
  edges.map((e,i)=>`<button class="ghost" data-edge="${i}">${esc(names.get(e.s))}　${esc(e.verb)} → ${esc(names.get(e.t))}</button>`).join(''):
  '当前本体暂无已发布的'+esc(title)+'。可在「数据质量」中登记相应字段、规则或加工脚本。';
 list.onclick=event=>{
  const btn=event.target.closest('[data-edge]');
  if(btn)gvGraphDetail(edges[Number(btn.dataset.edge)]);
 };
 return false;
}
function gvGraphDetail(x){
 const target=$('#g_detail');
 const nodes=x.governance?[x]:[x.s,x.t].map(id=>GRAPH_CUR.nodes.find(n=>n.id===id)).filter(Boolean);
 target.innerHTML=`<button class="ghost" style="float:right" onclick="this.parentNode.style.display='none'">关闭</button>
  <h3 class="gd-h">${esc($('#g_layer').selectedOptions[0].textContent)} · ${esc(x.verb||x.category)}</h3>`+
  nodes.map(n=>{
   const c=n.card||n,ck=c.check;
   const props=[['业务域',c.domain],['关键数据元',c.cde_code],['版本',c.version],['业务定义',c.definition],
    ['字段约束',c.rule?[n.rule_label||c.rule,c.value,c.unit].filter(v=>v!=null&&v!=='').join(' '):''],
    ['适用范围',c.scope_column?c.scope_column+' = '+c.scope_value:''],
    ['技术口径',c.technical],['计算表达式',c.expression],['计算条件',c.conditions_sql?.join(' · ')],
    ['标准依据',c.source],['责任方',c.owner],['技术复核',c.technical_reviewer],['业务复核',c.reviewer],
    ['最近检查',ck?[c.kind==='reference'&&ck.state!=='error'?'仅登记定义':gvStates[ck.state],ck.rows!=null?ck.invalid+' / '+ck.rows+' 行异常':'',ck.checked_at].filter(Boolean).join(' · '):'']];
   return `<div class="step"><b>${esc(n.category)} · ${esc(n.name)}</b>${props.filter(p=>p[1]).map(([k,v])=>'<br>'+esc(k)+'　'+esc(v)).join('')}</div>`;
  }).join('')+'<p class="muted">治理证据供核对来源、规则和口径，不参与业务关联推断。</p>';
 target.style.display='block';target.scrollTop=0;
}
