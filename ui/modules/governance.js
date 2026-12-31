/* Source-scoped, reviewed field definitions. The draft is kept until submit succeeds. */
const GV_STATES=['draft','published','retired','passed','unchecked','failed','error'];
const gvState=v=>GV_STATES.includes(v)?tx('gov.st.'+v):String(v??'');
// 接口用中文名称作为取值,显示时按界面语言换成对应名称;不认识的取值原样显示
const GV_ASSETS={'物理表':'table','指标':'metric','数据产品':'product','知识文档':'document'},GV_TYPES={'金额':'amount','数值':'number','枚举':'enum','日期':'date','文本':'text'};
const gvAsset=v=>GV_ASSETS[v]?tx('gov.asset.'+GV_ASSETS[v]):v||'',gvType=v=>GV_TYPES[v]?tx('gov.type.'+GV_TYPES[v]):v||'';
const GV_KINDS=['required','unique','minimum','maximum','enum','date','text','numeric','reference'];
// 本地建议按规则类型显示,模型建议原样显示
const gvTip=s=>!s.model&&['required','unique','date'].includes(s.kind)?tx('gov.tip.'+s.kind):s.reason;
const gvKind=(v,label)=>GV_KINDS.includes(v)?tx('gov.kind.'+v):label||v||'';
const gvOption=(v,label=v)=>`<option value="${esc(v)}">${esc(label)}</option>`;
const gvSplit=x=>x.split(/[,，、\n]+/).map(w=>w.trim()).filter(Boolean);
const gvFields=['table','column','cde_code','domain','data_type','name','owner','asset_type','kind','definition','source','version','effective',
 'technical','technical_reviewer','aliases','scope_column','scope_value','unit','value','sql','document','output'];
function govNode(n){
 if(!n.standards?.length)return '';
 return '<h3 class="gd-h">'+tx('gov.node.title')+'</h3>'+n.standards.map(i=>`<div class="step">${[i.name,i.domain,i.cde_code,i.version,i.column,i.owner].filter(Boolean).map(esc).join(' · ')}
   <br>${esc(i.kind==='reference'&&i.check.state!=='error'?tx('gov.kind.reference'):gvState(i.check.state))} · ${esc(i.check.checked_at)}</div>`).join('')+
  (n.upstream_alerts||[]).map(i=>`<div class="step"><b>${tx('gov.node.alert')} · ${esc(i.name)}</b><br>${i.path.map(esc).join(' ← ')}<br>${[gvState(i.check.state),i.owner,i.check.checked_at].map(esc).join(' · ')}</div>`).join('');
}
function gvStatus(text){ $('#gv_status').textContent=text; }
function gvRequest(op,body={}){
 return J('/api/governance',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,op})});
}
function gvControl(id,title,hint='',kind='input'){
 const inner=kind==='select'?`<select id="gv_${id}"></select>`:kind==='textarea'?`<textarea rows="2" id="gv_${id}" placeholder="${esc(hint)}"></textarea>`:
 `<input id="gv_${id}" autocomplete="off" placeholder="${esc(hint)}">`;
 return `<label>${esc(title)}${inner}</label>`;
}
async function gvColumns(){
 const name=$('#gv_table').value;
 $('#gv_column').innerHTML=''; $('#gv_scope_column').innerHTML=gvOption('',tx('gov.all_rows'));
 $('#gv_profile').textContent='';$('#gv_impact').textContent='';
 if(!name)return;
 const d=await J('/api/governance?table='+encodeURIComponent(name));
 if(name!==$('#gv_table').value)return;
 if(d.error){gvStatus(d.error);return;}
 const opts=(d.columns||[]).map(c=>gvOption(c)).join('');
 $('#gv_column').innerHTML=opts;
 $('#gv_scope_column').innerHTML+=opts;
}
function gvSummary(c){
 const ck=c.check||{};
 const outcome=c.kind==='reference'&&ck.state!=='error'?tx('gov.kind.reference'):`${gvState(ck.state||'unchecked')}${ck.rows!=null?` · ${tx('gov.bad_rows2',{bad:ck.invalid,n:ck.rows})}`:''}`;
 return `<span class="gv-badge">${esc(gvState(c.state))}</span>${[c.domain,c.name,c.cde_code,c.version].filter(Boolean).map(esc).join(' · ')} · ${esc(c.table)}.${esc(c.column)}　<span class="${['failed','error'].includes(ck.state)?'gv-warn':'gv-ok'}">${esc(outcome)}</span>`;
}
function gvRows(d){
 const host=$('#gv_records');
 if(d.error){gvStatus(d.error);return;}
 const items=d.items||[];
 gvCards=items;gvAlerts(d);
 $('#gv_total').textContent=tx('gov.total',{p:items.filter(i=>i.state==='published').length,d:items.filter(i=>i.state==='draft').length});
 host.innerHTML=items.map(c=>{
   const defs=[[tx('gov.domain'),c.domain],[tx('gov.cde'),c.cde_code],[tx('gov.dtype'),gvType(c.data_type)],[tx('gov.asset_short'),gvAsset(c.asset_type)],[tx('gov.owner'),c.owner],[tx('gov.source'),c.source],[tx('gov.version'),c.version],[tx('gov.effective'),c.effective],
    [tx('gov.definition'),c.definition],[tx('gov.technical'),c.technical],[tx('gov.tech_confirm'),c.technical_reviewer],[tx('gov.unit'),c.unit],[tx('gov.terms'),c.aliases.join(tx('gov.sep'))],
    [tx('gov.rule'),gvKind(c.kind,d.kinds[c.kind])+(c.value!=null?' '+String(c.value):'')],[tx('gov.scope2'),c.scope_column?c.scope_column+' = '+c.scope_value:tx('gov.whole')],
    [tx('gov.expression'),c.expression],[tx('gov.inputs'),c.inputs?.join(tx('gov.sep'))],[tx('gov.condition_fields'),c.condition_fields?.join(tx('gov.sep'))],[tx('gov.conditions'),c.conditions_sql?.join(' · ')],[tx('gov.actions'),c.actions.join(tx('gov.sep'))],
    [tx('gov.publish_review'),c.reviewer?c.reviewer+' · '+c.published_at:''],[tx('gov.retire'),c.retired_by?c.retired_by+' · '+c.retired_at:'']];
   const review=c.state==='retired'?'':`<div class="gv-tools"><label>${tx('gov.reviewer')}<input data-f="reviewer" aria-label="${tx('gov.reviewer')}" placeholder="${tx('gov.name_or_id')}"></label>
    ${c.state==='draft'?`<button data-op="publish" ${c.cde_code&&!c.technical_at?'disabled':''}>${tx('gov.publish')}</button>`:'<button class="ghost" data-op="revise">'+tx('gov.revise')+'</button>'}<button class="ghost" data-op="retire">${c.state==='draft'?tx('gov.withdraw'):tx('gov.retire')}</button></div>`;
   const history=(c.history||[]).slice().reverse().map(s=>esc(s.checked_at)+' · '+esc(gvrCheck(s,c.kind==='reference')));
   return `<details data-id="${esc(c.id)}"><summary>${gvSummary(c)}</summary><div class="gv-details">
    ${defs.filter(x=>x[1]).map(([k,v])=>`<div><b>${k}</b>　${esc(v)}</div>`).join('')}
    <div class="gv-note">${tx('gov.last_one')}　${history[0]||tx('gov.none')}</div>
    ${history.length>1?'<details><summary>'+tx('gov.history')+'</summary>'+history.join('<br>')+'</details>':''}
    <button type="button" class="ghost" data-review aria-expanded="false">${tx('gov.versions')}</button>
    <div class="gvr-review" hidden></div>
    ${gvSign(c)}${gvCandidateTerms(c)}
    ${review}</div></details>`;
 }).join('')||'<p class="gv-note">'+tx('gov.empty')+'</p>';
 gvrSetup(d);
}
async function gvOperate(event){
 const reviewButton=event.target.closest("[data-review]");
 if(reviewButton){await gvrReview(reviewButton);return;}
 const btn=event.target.closest('button[data-op]'); if(!btn||btn.disabled)return;
 const op=btn.dataset.op;
 const vals=Object.fromEntries(gvFields.map(k=>[k,$('#gv_'+k).value.trim()]));
 const {table,column}=vals;
 const target=btn.closest('details[data-id]');
 btn.disabled=true;
 try{
  let res;
  if(op==='profile'){
   gvStatus(tx('gov.scanning'));
   res=await gvRequest(op,{table,column,model:$('#gv_model').checked});
   if(res.error){gvStatus(res.error); return;}
   if(table!==$('#gv_table').value||column!==$('#gv_column').value){gvStatus(tx('gov.switched'));return;}
   const p=res.profile;
   $('#gv_profile').textContent=tx('gov.profile',{f:table,c:column,type:p.type,rows:p.rows,distinct:p.distinct,missing:p.missing,full:p.complete_pct==null?tx('gov.no_data'):p.complete_pct+'%',min:p.minimum??tx('gov.none'),max:p.maximum??tx('gov.none'),at:p.checked_at});
   $('#gv_suggestions').innerHTML=res.candidates.map(s=>`<button class="ghost" data-kind="${esc(s.kind)}">${s.model?tx('gov.model_tip'):tx('gov.tip')} · ${esc(gvTip(s))}${tx('gov.use')}</button>`).join('');
   const candidate=res.cde_candidate;
   if(candidate){
    const btn=document.createElement('button');
    btn.type='button';btn.className='ghost';btn.dataset.op='apply-cde';
    btn.textContent=tx('gov.cde_tip',{why:candidate.reasons.join(tx('gov.sep'))});
    btn.candidate=candidate;
    $('#gv_suggestions').appendChild(btn);
   }
   gvStatus($('#gv_model').checked&&!res.candidates.some(i=>i.model)?tx('gov.model_none'):tx('gov.tip_note'));return;
  }
  if(op==='apply-cde'){
   const c=btn.candidate;
   if(!c||c.table!==table||c.column!==column)return;
   $('#gv_new').open=true;
   if(!vals.data_type)$('#gv_data_type').value=c.data_type;
   if(!vals.unit)$('#gv_unit').value=c.unit;
   if(vals.kind==='reference')$('#gv_kind').value=c.kind;
   gvStatus(tx('gov.cde_filled'));
   return;
  }
  if(op==='impact'){
   res=await J('/api/governance?field='+encodeURIComponent(table+'.'+column));
   $('#gv_impact').textContent=res.error||res.impact.map(i=>[i.type,i.name,gvPath(i.path),i.owner,gvState(i.state)||'',i.actions?.join(tx('gov.sep'))].filter(Boolean).join(' · ')).join('\n')||tx('gov.imp.nothing');
   return;
  }
  if(op==='lineage'||op==='caliber'){
   res=await gvRequest('lineage',{sql:vals.sql});
   if(vals.sql!==$('#gv_sql').value.trim()||vals.output!==$('#gv_output').value.trim()){gvStatus(tx('gov.script_changed'));return;}
   $('#gv_parse').textContent=res.error||Object.entries(res.outputs).map(([k,v])=>k+' ← '+v.join(tx('gov.sep'))).join('\n')+'\n'+tx('gov.condition_fields')+'　'+(res.conditions.join(tx('gov.sep'))||tx('gov.none'))+'\n'+res.conditions_sql.join('\n');
   if(!res.error&&Object.keys(res.outputs).length===1)$('#gv_output').value=Object.keys(res.outputs)[0];
   if(op==='caliber'&&!res.error){
    const name=$('#gv_output').value.trim().toLowerCase();
    const draft=Object.hasOwn(res.calibers||{},name)?res.calibers[name]:null;
    if(!draft){gvStatus(tx('gov.need_output'));return;}
    if(!$('#gv_technical').value.trim())$('#gv_technical').value=draft.technical;
    if(!$('#gv_definition').value.trim())$('#gv_definition').value=draft.definition;
    gvStatus(tx('gov.kept')+
     (!draft.technical||!draft.definition?tx('gov.too_long'):''));
   }
   return;
  }
  if(op==='draft'){
   vals.replaces=$('#gv_new').dataset.replaces||'';
   vals.aliases=gvSplit(vals.aliases);
   vals.actions=Array.from($('#gv_actions').selectedOptions).map(o=>o.value).filter(Boolean);
   if(vals.kind==='enum')vals.value=gvSplit(vals.value);
   res=await gvRequest(op,vals);
  }else if(op==='scan'){
   gvStatus(tx('gov.checking'));res=await gvRequest(op);
  }else if(op==='monitor'){
   res=await gvRequest(op,{interval:Number($('#gv_interval').value)});
  }else if(op==='ack'){
   const panel=btn.closest('[data-alert-id]');
   res=await gvRequest(op,{id:panel.dataset.alertId,reviewer:panel.querySelector('[data-f=who]').value.trim(),note:panel.querySelector('[data-f=note]').value.trim()});
  }else if(op==='cancel'){
   gvEndRevision();$('#gv_new').open=false;gvStatus(tx('gov.left_revision'));return;
  }else if(target){
   if(op==='revise'){await gvRevise(target.dataset.id);return;}
   const who=op==='technical'?tx('gov.tech_reviewer'):tx('gov.reviewer');
   const reviewer=target.querySelector(op==='technical'?'[data-f=tech]':'[data-f=reviewer]').value.trim();
   if(!reviewer){gvStatus(tx('gov.need',{who}));return;}
   const accepted_aliases=Array.from(target.querySelectorAll('[data-alias]:checked'),x=>x.dataset.alias);
   const technical=target.querySelector('[data-f=technical]')?.value;
   const definition=op==='publish'?target.querySelector('[data-f=definition]')?.value:undefined;
   res=await gvRequest(op,{id:target.dataset.id,reviewer,technical,definition,accepted_aliases});
  }else return;
  if(res.error){gvStatus(res.error);return;}
  gvStatus(({technical:tx('gov.ok.technical'),monitor:tx('gov.ok.monitor'),ack:tx('gov.ok.ack'),draft:tx('gov.ok.draft'),scan:tx('gov.ok.scan'),publish:tx('gov.ok.publish'),retire:tx('gov.ok.retire')})[op]);
  gvRows(await J('/api/governance'));
  if(op==='draft'||op==='technical'){
   gvEndRevision();
   const row=$('#gv_records details[data-id="'+res.item.id+'"]');
   if(row){row.open=true;row.scrollIntoView({block:'nearest'});}
  }
  if(op!=='draft')qualityLoad(false);
 }finally{btn.disabled=false;}
}
async function gvRefreshLang(){
 const box=$('#gov_workspace');if(!box||!$('#gv_records'))return;
 const form=$('#gv_new'),open=form.open,replaces=form.dataset.replaces,revision=replaces&&gvCards.find(c=>c.id===replaces);
 const typed=gvFields.map(k=>[k,$('#gv_'+k).value]),actions=Array.from($('#gv_actions').selectedOptions,o=>o.value),model=$('#gv_model').checked;
 box.innerHTML='';await govLoad();
 for(const [k,v] of typed){if(k==='column'&&$('#gv_table').value)await gvColumns();const el=$('#gv_'+k);if(el)el.value=v;}
 for(const o of $('#gv_actions').options)o.selected=actions.includes(o.value);
 $('#gv_model').checked=model;$('#gv_new').open=open;
 if(revision){$('#gv_new').dataset.replaces=replaces;$('#gv_cancel').hidden=false;$('#gv_revision').textContent=gvRevisionText(revision);}
}
async function govLoad(){
 const box=$('#gov_workspace');
 if(!box)return;
 const d=await J('/api/governance');
 if(d.error){box.textContent=d.error;return;}
 if($('#gv_records')){gvRows(d);return;}
 box.innerHTML=`<div class="gv-head"><div><strong>${tx('gov.title')}</strong>　<span class="gv-note" id="gv_total"></span></div>
 <div class="gv-tools"><label>${tx('gov.schedule')}<select id="gv_interval" aria-label="${tx('gov.schedule')}">${[0,5,15,60,1440].map(m=>gvOption(m,m===0?tx('gov.off'):m===1440?tx('gov.daily'):m===60?tx('gov.hourly'):tx('gov.every',{m}))).join('')}</select></label><button class="ghost" data-op="monitor">${tx('gov.save_plan')}</button><button class="ghost" data-op="scan">${tx('gov.recheck')}</button></div></div>
 <div id="gv_schedule" class="gv-note"></div><div id="gv_alerts"></div>
 <div class="gv-form">${gvControl('table',tx('gov.table'),'','select')}${gvControl('column',tx('gov.column'),'','select')}</div>
 <div class="gv-tools"><button data-op="profile">${tx('gov.see_profile')}</button><button class="ghost" data-op="impact">${tx('gov.see_impact')}</button>
 <label class="gv-note"><input type="checkbox" id="gv_model"> ${tx('gov.ask_model')}</label></div>
 <div id="gv_profile" class="gv-result"></div><div id="gv_suggestions" class="gv-tools"></div><div id="gv_impact" class="gv-result"></div>
 <details id="gv_new"><summary>${tx('gov.new')}</summary>
 <div id="gv_revision" class="gv-result"></div><button hidden class="ghost" id="gv_cancel" data-op="cancel">${tx('gov.leave')}</button>
 <p class="gv-note">${tx('gov.cde_help')}</p>
 <div class="gv-form">
 ${gvControl('name',tx('gov.f.name'),tx('gov.f.name_ph'))}${gvControl('owner',tx('gov.f.owner'),tx('gov.f.owner_ph'))}
 ${gvControl('domain',tx('gov.domain'),tx('gov.f.domain_ph'))}${gvControl('cde_code',tx('gov.f.cde'),tx('gov.f.cde_ph'))}${gvControl('data_type',tx('gov.dtype'),'','select')}
 ${gvControl('asset_type',tx('gov.asset'),'','select')}${gvControl('kind',tx('gov.rule'),'','select')}
 ${gvControl('value',tx('gov.f.value'),tx('gov.f.value_ph'))}${gvControl('unit',tx('gov.unit'),tx('gov.f.unit_ph'))}
 ${gvControl('scope_column',tx('gov.f.scope'),'','select')}${gvControl('scope_value',tx('gov.f.scope_value'),tx('gov.f.scope_ph'))}
 ${gvControl('aliases',tx('gov.f.aliases'),tx('gov.f.aliases_ph'))}${gvControl('source',tx('gov.source'),tx('gov.f.source_ph'))}
 ${gvControl('version',tx('gov.version'),tx('gov.f.version_ph'))}${gvControl('effective',tx('gov.f.effective'),tx('gov.f.effective_ph'))}
 ${gvControl('definition',tx('gov.definition'),tx('gov.f.definition_ph'),'textarea')}
 ${gvControl('technical',tx('gov.technical'),tx('gov.f.technical_ph'),'textarea')}
 ${gvControl('technical_reviewer',tx('gov.f.contact'),tx('gov.f.contact_ph'))}
 <label>${tx('gov.f.actions')}<select multiple id="gv_actions" size="3"></select></label></div>
 <details><summary>${tx('gov.f.extra')}</summary>
 <div class="gv-form">${gvControl('document',tx('gov.f.document'),tx('gov.f.document_ph'),'textarea')}
 ${gvControl('sql',tx('gov.f.sql'),'SELECT SUM(amount) AS total FROM orders','textarea')}
 ${gvControl('output',tx('gov.f.output'),tx('gov.f.output_ph'))}</div>
 <button class="ghost" data-op="lineage">${tx('gov.parse')}</button> <button class="ghost" data-op="caliber">${tx('gov.extract')}</button>
 <p class="gv-note">${tx('gov.parse_note')}</p><div class="gv-result" id="gv_parse"></div></details>
 <p class="gv-note">${tx('gov.draft_note')}</p>
 <button data-op="draft">${tx('gov.save_draft')}</button></details>
 <div id="gv_status" class="gv-result" role="status"></div>${gvrPanel()}<div id="gv_records" class="gv-reviews"></div>`;
 box.onclick=e=>{const b=e.target.closest('button[data-kind]');if(b){$('#gv_new').open=true;$('#gv_kind').value=b.dataset.kind;}else gvOperate(e);};
 $('#gv_data_type').innerHTML=gvOption('',tx('gov.pick_type'))+d.data_types.map(v=>gvOption(v,gvType(v))).join('');
 $('#gv_kind').innerHTML=Object.entries(d.kinds).map(([value,text])=>gvOption(value,gvKind(value,text))).join('');
 $('#gv_kind').value='reference';
 $('#gv_asset_type').innerHTML=d.assets.map(v=>gvOption(v,gvAsset(v))).join('');
 gvRows(d);
 const [tables,ac]=await Promise.all([J('/api/tables'),J('/api/actions')]);
 $('#gv_actions').innerHTML=(ac.types||[]).filter(x=>x.enabled!==false).map(t=>gvOption(t.id,t.cn||t.id)).join('');
 $('#gv_table').innerHTML=gvOption('',tx('gov.pick_table'))+(Array.isArray(tables)?tables:[]).map(t=>gvOption(t.name,t.name+(t.cn?' · '+t.cn:''))).join('');
 $('#gv_table').onchange=()=>{gvColumns();$('#gv_suggestions').textContent='';};
 $('#gv_column').onchange=()=>{for(const key of ['profile','suggestions','impact','status'])$('#gv_'+key).textContent='';};
}

// 检查记录带 code 和 values 时按界面语言组成文字,其余原样显示接口给的规则名和说明
const GV_CHECKS=['alert','reconcile','reconcile_zero','empty','no_columns','field_unchecked','field_passed','field_failed','field_error'];
function gvCheckText(c,part){
 if(!GV_CHECKS.includes(c.code))return c[part];
 const v={...c.values,kind:gvKind(c.values.kind)};
 return tx('gov.ck.'+c.code+'.'+part,v).trim();
}
async function qualityLoad(loadCards=true){const d=await J('/api/quality');
 if(d.error){$('#quality_fields').textContent='';$('#quality_kpis').textContent='';$('#quality_list').textContent=d.error;return;}
 if(loadCards)await govLoad();
 $('#quality_fields').textContent=tx('gov.q.fields',{n:d.checked_fields??0,bad:d.failed_fields??0});
 const L=d.levels||{};
 $('#quality_kpis').innerHTML=[[tx('gov.q.scanned'),d.scanned??'-','#4A5FF3'],[tx('gov.q.passed'),d.passed??'-','#16a34a'],[tx('gov.q.warn'),L.warn||0,'#d97706'],[tx('gov.q.error'),L.error||0,'#dc2626']].map(([l,n,c])=>`<div class="kpi"><div class="n" style="color:${c}">${n}</div><div class="l">${l}</div></div>`).join('');
 $('#quality_list').innerHTML='<table><tr><th>'+tx('gov.q.object')+'</th><th>'+tx('gov.rule')+'</th><th>'+tx('gov.q.level')+'</th><th>'+tx('gov.q.detail')+'</th></tr>'+
  (d.checks||[]).map(c=>`<tr><td>${esc(c.target)}</td><td>${esc(gvCheckText(c,'rule'))}</td><td><span class="tag ${c.level==='error'?'warn':c.level==='warn'?'warn':'ok'}">${esc(({error:tx('gov.lv.error'),warn:tx('gov.lv.warn'),ok:tx('gov.st.passed')})[c.level]||c.level)}</span></td><td>${esc(gvCheckText(c,'detail'))}</td></tr>`).join('')+'</table>'+(!(d.checks||[]).length?'<div class="muted" style="padding:10px">'+tx('gov.q.none')+'</div>':'');}

function govMetric(d){
 if(!d.upstream_fields?.length&&!d.source_fields?.length&&!d.unresolved_inputs?.length)return '';
 return `<div class="step"><b>${tx('metric.g.fields')}</b>　${(d.source_fields||[]).map(esc).join(tx('metric.sep'))||tx('metric.g.from_metrics')}</div>`+
 (d.metric_paths||d.paths||[]).filter(p=>p.length>(d.metric_paths?2:1)).map(p=>'<div class="step">'+tx('metric.g.upstream')+'　'+p.map(esc).join(' ← ')+'</div>').join('')+
 (d.unresolved_inputs?.length?'<div class="step">'+tx('metric.g.unresolved')+'　'+d.unresolved_inputs.map(esc).join(tx('metric.sep'))+'</div>':'')+
 (d.suspension?'<div class="step" role="alert">'+esc(d.suspension)+'</div>':'')+
 (d.build_standards||[]).map(s=>'<div class="step"><b>'+tx('metric.g.basis')+'</b>　'+[s.name,s.cde_code,s.version,s.unit,s.technical,s.source].filter(Boolean).map(esc).join(' · ')+'</div>').join('')+
 (d.standard_changes||[]).map(c=>'<div class="step" role="alert">'+tx('metric.g.changed',{code:esc(c.cde_code),before:esc(c.before),after:esc(c.after||tx('metric.status.deprecated'))})+'</div>').join('')+
 (d.standards||[]).map(s=>`<div class="step"><b>${tx('metric.g.current')}　${esc(s.name)}</b>　${[s.domain,s.cde_code,s.owner,s.reviewer,s.version,s.unit,s.source,s.effective,s.technical,s.check?.state!=='unchecked'?(['passed','failed','error'].includes(s.check?.state)?tx('metric.g.check.'+s.check.state):gvState(s.check?.state)):''].filter(Boolean).map(esc).join(' · ')}
 ${s.expression?'<br>'+tx('metric.g.expression')+'　'+esc(s.expression):''}${s.conditions_sql?.length?'<br>'+tx('metric.g.conditions')+'　'+s.conditions_sql.map(esc).join(' · '):''}${s.inputs?.length?'<br>'+tx('metric.g.inputs')+'　'+s.inputs.map(esc).join(tx('metric.sep')):''}</div>`).join('');
}
function govCheckSummary(result){
 if(!Array.isArray(result.quality_checks))return '';
 if(!result.quality_checks.length)return '<div class="muted">'+tx('qa.anc.no_quality')+'</div>';
 const passed=result.quality_checks.filter(c=>c.state==='passed').length;
 const text=passed===result.quality_checks.length?tx('gov.sum.ok',{n:passed}):tx('gov.sum.mix',{n:result.quality_checks.length,ok:passed});
 return '<details><summary class="muted">'+tx('gov.sum.title')+' · '+text+'</summary>'+
 result.quality_checks.map(c=>'<div class="step">'+[c.name,c.version,c.path?.join(' ← ')||c.field,c.rows==null?'':tx('gov.sum.rows',{n:c.rows}),c.checked_at].filter(Boolean).map(esc).join(' · ')+'</div>').join('')+'</details>';
}
