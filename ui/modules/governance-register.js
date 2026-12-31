/* Filter, export, compare and trace the reviewed records for the selected source. */
const gvrKeys=['q','domain','asset_type','owner','state','outcome'];
let gvrGeneration=0,gvrSnapshot='';
function gvrReasons(check){
 const parts=Object.entries(check?.reasons||{}).map(([key,count])=>tx('gov.why.'+key)+' '+count);
 return parts.join(' · ')||check?.reason||'';
}
function gvrCheck(check,reference=false){
 if(!check)return tx('gov.st.unchecked');
 if(check.state==='unchecked')return reference?tx('gov.kind.reference'):tx('gov.no_rows');
 const desc=check.rows!=null?tx('gov.rows_bad',{n:check.rows,bad:check.invalid}):'';
 return [gvState(check.state),desc,gvrReasons(check)].filter(Boolean).join(' · ');
}
function gvrPanel(){
 return `<details id="gv_register" class="gvr-panel"><summary>${tx('gov.reg.title')}</summary>
 <div class="gvr-fields">
  <label>${tx('gov.reg.q')}<input id="gvr_q" type="search" maxlength="120" placeholder="${tx('gov.reg.q_ph')}"></label>
  ${[['domain',tx('gov.domain')],['asset_type',tx('gov.asset')],['owner',tx('gov.owner')],['state',tx('gov.reg.state')],['outcome',tx('gov.reg.outcome')]].map(([key,label])=>
   `<label>${label}<select id="gvr_${key}"></select></label>`).join('')}
 </div>
 <div class="gv-tools"><button id="gvr_filter">${tx('gov.reg.filter')}</button><button class="ghost" id="gvr_reset">${tx('gov.reg.reset')}</button>
 <button class="ghost" id="gvr_export">${tx('gov.reg.export')}</button></div>
 <p id="gvr_result" role="status"></p><div class="gv-note">${tx('gov.reg.note')}</div>
 </details>
 <details id="gvr_impact" class="gvr-panel"><summary>${tx('gov.imp.title')}</summary>
 <label>${tx('gov.imp.fields')}<textarea id="gvr_fields" rows="3" placeholder="${tx('gov.imp.ph')}"></textarea></label>
 <div class="gv-tools"><button id="gvr_analyze">${tx('gov.imp.go')}</button><span class="gv-note">${tx('gov.imp.note')}</span></div>
 <div id="gvr_paths" aria-live="polite"></div></details>`;
}
function gvrSelect(id,choices){
 $('#gvr_'+id).innerHTML=gvOption('',tx('gov.reg.all'))+Object.entries(choices).map(([key,label])=>gvOption(key,label)).join('');
}
function gvrSetup(d){
 const panel=$('#gv_register');
 if(!panel)return;
 ++gvrGeneration;
 gvrSnapshot=d.snapshot;
 const items=d.items||[];
 for(const attr of ['domain','owner']){
  const choices=Array.from(new Set(items.map(i=>i[attr]).filter(Boolean))).sort((a,b)=>a.localeCompare(b,'zh-CN'));
  gvrSelect(attr,Object.fromEntries(choices.map(k=>[k,k])));
 }
 gvrSelect('asset_type',Object.fromEntries((d.assets||[]).map(k=>[k,gvAsset(k)])));
 gvrSelect('state',Object.fromEntries(['draft','published','retired'].map(k=>[k,gvState(k)])));
 gvrSelect('outcome',{...Object.fromEntries(['failed','error','unchecked','passed'].map(k=>[k,gvState(k)])),reference:gvKind('reference')});
 const reset=()=>{
  for(const key of gvrKeys)$('#gvr_'+key).value='';
  for(const row of document.querySelectorAll('#gv_records > details'))row.hidden=false;
  $('#gvr_result').textContent=tx('gov.reg.total',{n:items.length});
  $('#gvr_export').disabled=!items.length;
 };
 reset();
 let ticket=0;
 const clear=()=>{++ticket;$('#gvr_result').textContent=tx('gov.reg.changed');};
 panel.oninput=clear;
 $('#gvr_reset').onclick=()=>{++ticket;reset();};
 $('#gvr_filter').onclick=()=>filter(false);
 $('#gvr_export').onclick=()=>filter(true);
 $('#gvr_q').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();filter(false);}};
 async function filter(download){
  const generation=gvrGeneration, request=++ticket;
  const params=new URLSearchParams({view:'register'});
  for(const key of gvrKeys)params.set(key,$('#gvr_'+key).value.trim());
  if(download)params.set('download','csv');
  const res=await J('/api/governance?'+params);
  if(generation!==gvrGeneration||ticket!==request)return;
  const msg=$('#gvr_result');
  if(res.error){msg.textContent=res.error;return;}
  const ids=new Set(res.ids),available=new Set(items.map(i=>i.id));
  if(res.snapshot!==gvrSnapshot||res.total!==items.length||res.ids.some(id=>!available.has(id))){
   msg.textContent=tx('gov.reg.stale');return;
  }
  for(const row of document.querySelectorAll('#gv_records > details'))row.hidden=!ids.has(row.dataset.id);
  const counts=Object.entries(res.summary).map(([k,n])=>(k==='reference'?tx('gov.kind.reference'):gvState(k))+' '+n);
  msg.textContent=[tx('gov.reg.matched',{n:res.count,all:res.total}),...counts].join('　');
  if(download&&res.count){
   const url=URL.createObjectURL(new Blob([res.csv],{type:'text/csv;charset=utf-8'}));
   const a=document.createElement('a');a.href=url;a.download=tx('gov.reg.file');a.click();
   setTimeout(()=>URL.revokeObjectURL(url),3000);
  }
 }
 let analysis=0;
 const output=$('#gvr_paths'),fields=$('#gvr_fields');
 fields.value='';output.innerHTML='';
 fields.oninput=()=>{++analysis;output.textContent='';};
 $('#gvr_analyze').onclick=async()=>{
  const generation=gvrGeneration,request=++analysis;
  const names=fields.value.split(/\r?\n/).map(t=>t.trim()).filter(Boolean);
  if(!names.length||names.length>50){output.textContent=tx('gov.imp.limit');return;}
  const r=await gvRequest('impact',{fields:names});
  if(generation!==gvrGeneration||request!==analysis)return;
  if(r.error){output.textContent=r.error;return;}
  output.innerHTML=`<p>${tx('gov.imp.sum',{f:r.affected_fields.length,d:r.dependents.length,a:r.actions.length})}</p>`+
   (r.unknown.length?'<p class="gv-warn">'+tx('gov.imp.unknown')+'　'+r.unknown.map(esc).join(tx('gov.sep'))+'</p>':'')+gvrPaths(r.dependents);
 };
}
function gvrPaths(impacts){
 return impacts.map(row=>`<section class="gvr-path"><strong>${esc(row.name)}</strong>　${[row.type,row.domain,row.owner,gvState(row.state)].filter(Boolean).map(esc).join(' · ')}
 ${row.paths.map(p=>'<div>'+p.map(esc).join(' → ')+'</div>').join('')}
 ${row.actions?.length?tx('gov.actions')+'　'+row.actions.map(esc).join(tx('gov.sep')):''}</section>`).join('');
}
function gvrValue(v){
 return v==null||v===''||(Array.isArray(v)&&!v.length)?tx('gov.empty_value'):esc(Array.isArray(v)?v.join(tx('gov.sep')):v);
}
async function gvrReview(button){
 const row=button.closest('[data-id]'),box=row.querySelector('.gvr-review');
 if(!box.hidden){box.hidden=true;button.setAttribute('aria-expanded','false');return;}
 const generation=gvrGeneration;
 button.disabled=true;
 try{
  const data=await J('/api/governance?view=review&id='+encodeURIComponent(row.dataset.id));
  if(generation!==gvrGeneration||!row.isConnected)return;
  if(data.error){gvStatus(data.error);return;}
  const records=data.versions.map(v=>gvCards.find(c=>c.id===v.id));
  if(data.snapshot!==gvrSnapshot||records.some(c=>!c)){gvStatus(tx('gov.ver.changed'));return;}
  const [current,previous]=records;
  const diff=(name,before,after)=>`<div class="gvr-diff"><b>${esc(name)}</b><span>${gvrValue(before)}</span><span>${gvrValue(after)}</span></div>`;
  box.innerHTML=(data.stale?'<p class="gv-warn">'+tx('gov.ver.stale')+'</p>':'')+
    (previous?`<h4>${tx('gov.ver.compare')}</h4>${diff(tx('gov.ver.item'),previous.version||tx('gov.ver.before'),current.version||tx('gov.ver.now'))}
      ${data.changes.map(v=>diff(v.label,v.before,v.after)).join('')}
      ${diff(tx('gov.ver.checks'),gvrCheck(previous.check,previous.kind==='reference'),gvrCheck(current.check,current.kind==='reference'))}
      <div class="gv-note">${tx('gov.ver.note')}</div>`:'')+
    '<h4>'+tx('gov.ver.list')+'</h4>'+records.map(v=>`<section class="gvr-path"><b>${esc(v.version||v.name)}　${esc(gvState(v.state))}</b>
      ${[v.owner,v.technical_at?tx('gov.ver.tech')+v.technical_reviewer:'',v.reviewer?tx('gov.ver.biz')+v.reviewer:'',v.published_at,v.retired_at?tx('gov.ver.retired')+v.retired_at:''].filter(Boolean).map(esc).join(' · ')}</section>`).join('')+
    (data.conflicts.length?'<h4>'+tx('gov.same.title')+'</h4>'+data.conflicts.map(c=>`<div class="gvr-path"><b>${esc(c.term)}</b>　${c.pending?tx('gov.same.pending'):tx('gov.same.known')} · ${tx('gov.same.see')} ${[c.domain,c.name,c.field,c.scope_column?c.scope_column+' = '+c.scope_value:''].filter(Boolean).map(esc).join(' · ')}</div>`).join(''):'')+
    (data.actions_added.length?'<p>'+tx('gov.act.added')+'　'+data.actions_added.map(esc).join(tx('gov.sep'))+'</p>':'')+
    (data.actions_removed.length?'<p>'+tx('gov.act.removed')+'　'+data.actions_removed.map(esc).join(tx('gov.sep'))+'</p>':'')+
    '<h4>'+tx('gov.imp.linked')+'</h4>'+(gvrPaths(data.impact)||tx('gov.imp.none'));
  box.hidden=false;
  button.setAttribute('aria-expanded','true');
 }finally{button.disabled=false;}
}
