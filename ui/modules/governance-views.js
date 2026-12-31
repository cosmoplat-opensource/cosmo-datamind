/* Governance controls, separate from the business graph and its review actions. */
let gvCards=[];
const gvPath=path=>(path||[]).join(' → ');
const gvWhen=t=>t?new Date(t*1000).toLocaleString(I18N.lang==='en'?'en-GB':'zh-CN',{hour12:false}):'';
function gvAlerts(d){
 const schedule=d.monitor||{}, alerts=d.alerts||[];
 $('#gv_interval').value=String(schedule.interval||0);
 $('#gv_schedule').textContent=(schedule.interval?tx('gov.next')+gvWhen(schedule.next_run):tx('gov.no_plan'))+
  (schedule.last_run?tx('gov.last')+gvWhen(schedule.last_run):'')+tx('gov.only_running');
 const active=alerts.filter(a=>a.state!=='resolved'),closed=alerts.filter(a=>a.state==='resolved');
 $('#gv_alerts').innerHTML=(active.length?`<strong>${tx('gov.open_alerts',{n:active.length})}</strong>`:'')+active.map(a=>{
  const ck=a.check||{}, assigned=a.state==='acknowledged';
  const impact=[...new Set((a.impact||[]).filter(t=>t.state!=='draft').flatMap(t=>[t.name,...(t.actions||[])]))];
  return `<section data-alert-id="${esc(a.id)}"><b>${assigned?tx('gov.ack_state'):tx('gov.todo_state')} · ${esc(a.name)}</b>　${esc(a.field)}
   <div>${ck.state==='unchecked'?tx('gov.no_rows_scope'):ck.rows!=null?tx('gov.bad_rows',{bad:Number(ck.invalid),n:Number(ck.rows)}):esc(gvState(ck.state))}　${tx('gov.owner')} ${esc(a.owner)} · ${esc(a.opened_at)}</div>
   ${gvrReasons(ck)?'<div>'+tx('gov.why_label')+'　'+esc(gvrReasons(ck))+'</div>':''}
   <div>${tx('gov.impact')}　${impact.map(esc).join(tx('gov.sep'))||tx('gov.this_field')}</div>
   ${assigned?`<div>${tx('gov.ack_by',{who:esc(a.ack_by)})} · ${esc(a.ack_at)}　${esc(a.note)}</div>`:
    '<div class="gv-tools"><label>'+tx('gov.handler')+'<input data-f="who" aria-label="'+tx('gov.handler')+'"></label><label>'+tx('gov.note')+'<input data-f="note" aria-label="'+tx('gov.note')+'" placeholder="'+tx('gov.optional')+'"></label><button class="ghost" data-op="ack">'+tx('gov.ack')+'</button></div>'}
   <small>${tx('gov.ack_hint')}</small></section>`;
 }).join('')+(closed.length?`<details><summary>${tx('gov.closed_alerts',{n:closed.length})}</summary>${closed.map(a=>
   `<div>${[a.name,a.field,a.ack_by,a.note,a.resolution,a.closed_at].filter(Boolean).map(esc).join(' · ')}</div>`).join('')}</details>`:'');
}
function gvCandidateTerms(c){
 if(c.state!=='draft'||(c.cde_code&&c.technical_at)||!c.suggested_aliases?.length)return '';
 return `<fieldset><legend>${tx('gov.accept_alias')}</legend>${c.suggested_aliases.map(a=>
  `<label><input type="checkbox" data-alias="${esc(a)}"> ${esc(a)} <small>${tx('gov.from')}${esc(c.alias_sources?.[a]||tx('gov.doc'))}</small></label>`).join('')}</fieldset>`;
}
function gvSign(c){
 if(!c.cde_code||c.state!=='draft')return '';
 if(c.technical_at)return `<p class="gv-ok">${tx('gov.tech_done',{who:esc(c.technical_reviewer),at:esc(c.technical_at)})}</p>
 <label>${tx('gov.check_def')}<textarea data-f="definition" aria-label="${tx('gov.check_def')}" readonly maxlength="500">${esc(c.definition)}</textarea></label>`;
 return `<div class="gv-tools"><label>${tx('gov.check_tech')}<textarea data-f="technical" aria-label="${tx('gov.check_tech')}">${esc(c.technical)}</textarea></label>
  <label>${tx('gov.tech_reviewer')}<input data-f="tech" aria-label="${tx('gov.tech_reviewer')}" placeholder="${tx('gov.name_or_id')}"></label>
  <button data-op="technical">${tx('gov.finish_tech')}</button></div>`;
}
const gvRevisionText=c=>tx('gov.revising',{name:c.name,ver:c.version||tx('gov.current_ver')})+(c.expression?tx('gov.keep_script')+c.expression:'');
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
  $('#gv_'+key).value=['version','technical_reviewer'].includes(key)?'':Array.isArray(val)?val.join(tx('gov.sep')):val??'';
 }
 for(const o of $('#gv_actions').options)o.selected=c.actions.includes(o.value);
 $('#gv_parse').textContent='';
 $('#gv_revision').textContent=gvRevisionText(c);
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
 list.innerHTML=edges.length?`<span>${esc(title)} · ${tx('gov.st.published')}</span>`+
  edges.map((e,i)=>`<button class="ghost" data-edge="${i}">${esc(names.get(e.s))}　${esc(e.verb)} → ${esc(names.get(e.t))}</button>`).join(''):
  tx('gov.layer_empty',{layer:esc(title)});
 list.onclick=event=>{
  const btn=event.target.closest('[data-edge]');
  if(btn)gvGraphDetail(edges[Number(btn.dataset.edge)]);
 };
 return false;
}
function gvGraphDetail(x){
 const target=$('#g_detail');
 const nodes=x.governance?[x]:[x.s,x.t].map(id=>GRAPH_CUR.nodes.find(n=>n.id===id)).filter(Boolean);
 target.innerHTML=`<button class="ghost" style="float:right" onclick="this.parentNode.style.display='none'">${tx('gov.close')}</button>
  <h3 class="gd-h">${esc($('#g_layer').selectedOptions[0].textContent)} · ${esc(x.verb||x.category)}</h3>`+
  nodes.map(n=>{
   const c=n.card||n,ck=c.check;
   const props=[[tx('gov.domain'),c.domain],[tx('gov.cde'),c.cde_code],[tx('gov.version'),c.version],[tx('gov.definition'),c.definition],
    [tx('gov.constraint'),c.rule?[n.rule_label||c.rule,c.value,c.unit].filter(v=>v!=null&&v!=='').join(' '):''],
    [tx('gov.scope'),c.scope_column?c.scope_column+' = '+c.scope_value:''],
    [tx('gov.technical'),c.technical],[tx('gov.expression'),c.expression],[tx('gov.conditions'),c.conditions_sql?.join(' · ')],
    [tx('gov.basis'),c.source],[tx('gov.owner'),c.owner],[tx('gov.tech_review'),c.technical_reviewer],[tx('gov.biz_review'),c.reviewer],
    [tx('gov.last_check'),ck?[c.kind==='reference'&&ck.state!=='error'?tx('gov.kind.reference'):gvState(ck.state),ck.rows!=null?tx('gov.bad_rows2',{bad:ck.invalid,n:ck.rows}):'',ck.checked_at].filter(Boolean).join(' · '):'']];
   return `<div class="step"><b>${esc(n.category)} · ${esc(n.name)}</b>${props.filter(p=>p[1]).map(([k,v])=>'<br>'+esc(k)+'　'+esc(v)).join('')}</div>`;
  }).join('')+'<p class="muted">'+tx('gov.graph_note')+'</p>';
 target.style.display='block';target.scrollTop=0;
}
