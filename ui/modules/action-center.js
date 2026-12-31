/* 动作中心:动作类型、发起、审批和记录。 */
// 动作结论(DR-211):状态、是否写回、下一步都按后端给出的 outcome 显示,与 MCP 的说法一致;执行器失败时附上它自己的说明(DR-120)
function acStatusText(s){switch(s){case 'pending':return tx('action.status.pending');case 'executing':return tx('action.status.executing');case 'executed':return tx('action.status.executed');case 'denied':return tx('action.status.denied');case 'failed':return tx('action.status.failed');case 'unknown':return tx('action.status.unknown');default:return s;}}
function acWritebackText(w){switch(w){case 'written':return tx('action.writeback.written');case 'not_written':return tx('action.writeback.not_written');default:return tx('action.writeback.unknown');}}
function acNextText(n){switch(n){case 'await_approval':return tx('action.next.await_approval');case 'check_later':return tx('action.next.check_later');case 'reconcile':return tx('action.next.reconcile');case 'retry':return tx('action.next.retry');default:return '';}}
function acToast(d){const o=d.outcome||{status:d.status,writeback:'unknown',next:'none'},r=d.result||{},why=['failed','unknown'].includes(o.status)?(r.summary||r.error||''):'';
 toast([acStatusText(o.status),acWritebackText(o.writeback),acNextText(o.next),why].filter(Boolean).join(' · '),['executed','pending','denied'].includes(o.status));}
// ── 动作中心(Palantir ActionType 式)：类型化动作 · 风险分级 · 审批 · 审计 ──
let AC_TYPES=null,ACM=null;
async function acTypes(){if(!AC_TYPES){const d=await J('/api/actions').catch(()=>({types:[]}));AC_TYPES=d.types||[];}return AC_TYPES;}
async function acCenter(){const d=await J('/api/actions').catch(()=>({types:[],pending:0}));AC_TYPES=d.types||[];
 const en=AC_TYPES.filter(t=>t.enabled!==false).length;
 $('#ac_types').innerHTML=`<div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
   <h3 style="margin:0">${esc(tx('action.types'))} <span class="muted" style="font-weight:400;font-size:12px">${esc(tx('action.enabled_summary',{count:en,total:AC_TYPES.length}))}</span></h3>
   <button onclick="actNew()">+ ${esc(tx('action.new_type'))}</button></div>`
  +`<div class="kpis" style="grid-template-columns:repeat(5,1fr);margin-bottom:10px">
    <div class="kpi"><div class="n" style="color:#4A5FF3">${en}/${AC_TYPES.length}</div><div class="l">${esc(tx('action.enabled_types'))}</div></div>
    <div class="kpi"><div class="n" style="color:#d97706">${d.pending||0}</div><div class="l">${esc(acStatusText('pending'))}</div></div>
    <div class="kpi"><div class="n" style="color:#16a34a">${d.executed||0}</div><div class="l">${esc(acStatusText('executed'))}</div></div>
    <div class="kpi"><div class="n" style="color:#dc2626">${d.denied||0}</div><div class="l">${esc(acStatusText('denied'))}</div></div>
    <div class="kpi"><div class="n" style="color:#b45309">${d.failed||0}</div><div class="l">${esc(acStatusText('failed'))}</div></div></div>`
  +'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:10px">'
  +AC_TYPES.map(t=>{const off=t.enabled===false;
   return `<div class="step" style="border:1px solid #E5E9F2;border-radius:8px;padding:10px 12px;${off?'opacity:.55;background:#FAFAFA':''}">
    <b>${esc(t.cn)}</b> <span class="tag ${t.risk==='high'?'warn':'ok'}">${t.risk==='high'?tx('action.high'):tx('action.low')}</span>
    ${off?`<span class="tag" style="background:#F4F4F5">${esc(tx('action.disabled'))}</span>`:''}${t.builtin===false?`<span class="tag" style="background:#EEF2FF;color:#4A5FF3">${esc(tx('action.custom'))}</span>`:''}
    <div class="muted" style="font-size:12px;margin:4px 0">${esc(t.desc)} · ${esc(tx('action.target'))}:${esc(t.object)}</div>
    <div class="muted" style="font-size:12px">${esc(t.source||'')}</div>
    <div class="row" style="gap:6px;margin-top:6px">
     ${off?'':`<button class="ghost" onclick="acOpen(${jsAttr(t.id)})">${esc(tx('action.launch'))}</button>`}
     <button class="ghost" onclick="actToggle(${jsAttr(t.id)},${off})">${off?tx('action.enable'):tx('action.disable')}</button>
     ${t.builtin===false?`<button class="ghost" onclick="actEdit(${jsAttr(t.id)})">${esc(tx('action.edit'))}</button><button class="ghost" style="color:#b91c1c" onclick="actDel(${jsAttr(t.id)})">${esc(tx('action.delete'))}</button>`:''}
    </div></div>`;}).join('')+'</div>';
 acLogLoad();}
// ── 动作类型管理(DR-020)──
let ACTM=null;
function actNew(){ACTM={mode:'create'};actmRender({params:[{name:'',cn:'',type:'text',required:true}]});}
function actEdit(tid){const t=AC_TYPES.find(x=>x.id===tid);if(!t)return;ACTM={mode:'edit',id:tid};
 actmRender(JSON.parse(JSON.stringify(t)));}
function actmRender(t){$('#actm_title').textContent=ACTM.mode==='create'?tx('action.new_type'):tx('action.edit_type',{name:t.cn||''});
 $('#actm_cn').value=t.cn||'';$('#actm_obj').value=t.object_table||'';$('#actm_risk').value=t.risk||'high';
 $('#actm_desc').value=t.desc||'';$('#actm_eff').value=(t.effects&&t.effects[0]&&t.effects[0].event)||'';
 $('#actm_creator').value=localStorage.getItem('rv_reviewer')||'';
 ACTM.params=(t.params||[]).map(p=>({...p}));actmRows();aoConditions(t.preconditions);$('#act_modal').style.display='flex';}
function actmRows(){$('#actm_rows').innerHTML=ACTM.params.map((p,i)=>`<div class="row" style="gap:6px;margin-bottom:6px;align-items:center">
  <input placeholder="${esc(tx('action.param_key'))}" value="${esc(p.name||'')}" style="width:110px" oninput="ACTM.params[${i}].name=this.value">
  <input placeholder="${esc(tx('action.param_name'))}" value="${esc(p.cn||'')}" style="width:100px" oninput="ACTM.params[${i}].cn=this.value">
  <select aria-label="${esc(tx('action.param_type'))}" style="width:86px" onchange="ACTM.params[${i}].type=this.value;actmRows()"><option value="text" ${p.type==='text'?'selected':''}>${esc(tx('action.short'))}</option><option value="textarea" ${p.type==='textarea'?'selected':''}>${esc(tx('action.long'))}</option><option value="number" ${p.type==='number'?'selected':''}>${esc(tx('action.number'))}</option><option value="select" ${p.type==='select'?'selected':''}>${esc(tx('action.select'))}</option></select>
  ${p.type==='select'?`<input placeholder="${esc(tx('action.options'))}" value="${esc((p.options||[]).join(','))}" style="flex:1" oninput="ACTM.params[${i}].options=this.value.split(/[,,]/).filter(x=>x.trim())">`:''}
  <label style="font-size:12px;white-space:nowrap"><input type="checkbox" ${p.required?'checked':''} onchange="ACTM.params[${i}].required=this.checked"> ${esc(tx('action.required'))}</label>
  <span class="x" onclick="ACTM.params.splice(${i},1);actmRows()">✕</span></div>`).join('')
 +`<button class="ghost" style="font-size:12px" onclick="ACTM.params.push({name:'',cn:'',type:'text',required:false});actmRows()">+ ${esc(tx('action.add_param'))}</button>`;}
async function actmSubmit(){const body={cn:$('#actm_cn').value.trim(),object_table:$('#actm_obj').value.trim(),
  risk:$('#actm_risk').value,desc:$('#actm_desc').value.trim(),effects_note:$('#actm_eff').value.trim(),
  creator:$('#actm_creator').value.trim(),params:ACTM.params.filter(p=>p.name&&p.name.trim()),preconditions:ACTM.conditions.filter(c=>c.col&&c.col.trim())};
 if(!body.cn){toast(tx('action.need_name'),false);return;}
 if(!body.creator){toast(tx('action.need_creator'),false);return;}
 try{localStorage.setItem('rv_reviewer',body.creator);}catch(_){}
 const url=ACTM.mode==='create'?'/api/action/type':'/api/action/type/update';
 if(ACTM.mode==='edit')body.id=ACTM.id;
 const d=await J(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 $('#act_modal').style.display='none';toast(ACTM.mode==='create'?tx('action.created'):tx('action.saved'),true);AC_TYPES=null;acCenter();}
function acOperator(what){let who='';try{who=localStorage.getItem('rv_reviewer')||'';}catch(_){}
 who=(window.prompt(tx('action.operator_prompt',{what}),who)||'').trim();if(!who){toast(tx('action.cancelled'),false);return '';}
 try{localStorage.setItem('rv_reviewer',who);}catch(_){}return who;}
async function actToggle(tid,enable){const operator=acOperator(enable?tx('action.enable_type'):tx('action.disable_type'));if(!operator)return;
 const d=await J('/api/action/type/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:tid,enabled:!!enable,operator})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}toast(enable?tx('action.enabled'):tx('action.disabled_note'),true);AC_TYPES=null;acCenter();}
let ACT_DEL_ARM={};
async function actDel(tid){const t=AC_TYPES.find(x=>x.id===tid);
 if(!ACT_DEL_ARM[tid]){ACT_DEL_ARM[tid]=1;toast(tx('action.confirm_delete',{name:t?t.cn:tid}),false);
  setTimeout(()=>{delete ACT_DEL_ARM[tid];},4000);return;}
 delete ACT_DEL_ARM[tid];const operator=acOperator(tx('action.delete_type'));if(!operator)return;
 const d=await J('/api/action/type/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:tid,operator})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}toast(tx('action.deleted'),true);AC_TYPES=null;acCenter();}
let AC_LOG=[];
async function acLogLoad(){const d=await J('/api/action/log').catch(e=>({error:''+e}));if(d.error||!Array.isArray(d.items)){AC_LOG=[];$('#ac_log').innerHTML=`<div class="tag warn" style="margin:8px 0">${esc(tx('action.load_error',{reason:d.error||tx('action.invalid_response')}))}</div>`;return;}AC_LOG=d.items;
 const pend=AC_LOG.filter(x=>x.status==='pending');
 const pd=$('#ac_pending');
 if(pend.length){pd.style.display='block';
  pd.innerHTML=`<h3 style="margin:0 0 8px">${esc(tx('action.pending_title'))}</h3><table><tr><th>${esc(tx('action.time'))}</th><th>${esc(tx('action.action'))}</th><th>${esc(tx('action.params'))}</th><th>${esc(tx('action.operator'))}</th><th>${esc(tx('action.approval'))}</th></tr>`
   +pend.map(x=>`<tr style="background:#FFFBEB"><td class="muted" style="font-size:12px;white-space:nowrap">${esc(x.ts)}</td><td><b>${esc(x.action_cn)}</b></td>
    <td class="muted" style="font-size:12px">${esc(Object.entries(x.params||{}).map(([k,v])=>k+':'+v).join(' · ').slice(0,300))}${acObjectText(x)}</td>
    <td>${esc(x.operator)}</td>
     <td><button class="ghost" onclick="acApprove(${jsAttr(x.id)},'approve')">${esc(tx('action.approve'))}</button> <button class="ghost" style="color:#b91c1c" onclick="acApprove(${jsAttr(x.id)},'deny')">${esc(tx('action.deny'))}</button></td></tr>`).join('')+'</table>';}
 else pd.style.display='none';
 acLogRender();}
function acLogRender(){const items=AC_LOG;
 const SB={pending:'warn',executing:'evt',executed:'ok',denied:'evt',failed:'warn',unknown:'warn'};
 const st=($('#acf_status')&&$('#acf_status').value)||'';
 const kw=(($('#acf_kw')&&$('#acf_kw').value)||'').trim();
 const rows=acLogRows();
 $('#ac_log').innerHTML=`<div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
   <h3 style="margin:0">${esc(tx('action.records'))}<span class="muted" style="font-weight:400;font-size:12px"> ${esc(tx('action.count',{count:rows.length,total:items.length}))}</span></h3>
   <div class="row" style="gap:6px"><select id="acf_status" aria-label="${esc(tx('action.filter'))}" onchange="acLogRender()" style="width:110px">
     <option value="" ${st===''?'selected':''}>${esc(tx('action.all_status'))}</option>${['pending','executed','denied','failed','executing','unknown'].map(v=>`<option value="${v}" ${st===v?'selected':''}>${esc(acStatusText(v))}</option>`).join('')}</select>
    <input id="acf_kw" placeholder="${esc(tx('action.search'))}" value="${esc(kw)}" style="width:180px" oninput="acLogRender()">
    <button class="ghost" onclick="acLogCsv()" ${rows.length?'':'disabled'} title="${esc(tx('action.export_title',{count:rows.length}))}">${esc(tx('action.export'))}</button></div></div>`
  +(rows.length?`<table><tr><th>${esc(tx('action.time'))}</th><th>${esc(tx('action.action'))}</th><th>${esc(tx('action.status_label'))}</th><th>${esc(tx('action.operator'))}</th><th>${esc(tx('action.review'))}</th><th>${esc(tx('action.effects'))}</th></tr>`
   +rows.slice(0,60).map(x=>`<tr><td class="muted" style="font-size:12px;white-space:nowrap">${esc(x.ts)}</td><td>${esc(x.action_cn)}</td>
    <td><span class="tag ${SB[x.status]||'warn'}">${esc(acStatusText(x.status))}</span>${x.outcome&&!['pending','denied'].includes(x.status)?`<div class="muted ac-wb" style="font-size:12px">${esc(acWritebackText(x.outcome.writeback))}</div>`:''}${x.status==='unknown'?` <button class="ghost ac-resolve" style="padding:1px 8px;font-size:12px" onclick="acResolve(${jsAttr(x.id)})">${esc(tx('action.resolve'))}</button>`:''}</td><td>${esc(x.operator)}</td>
    <td class="muted" style="font-size:12px">${esc(x.approver||'-')}${x.approve_comment?' · '+esc(x.approve_comment):''}${x.resolved_by?`<div>${esc(tx('action.resolved_by'))}${esc(x.resolved_by)} · ${esc(x.resolve_comment||'')} · ${esc(x.resolve_ts||'')}</div>`:''}</td>
    <td class="muted" style="font-size:12px">${esc((x.effects||[]).join(' / '))||'-'}</td></tr>`).join('')+'</table>'
   :'<div class="muted">'+(items.length?tx('action.no_match'):tx('action.empty'))+'</div>');
 const el=$('#acf_kw');if(el&&kw){el.focus();el.setSelectionRange(kw.length,kw.length);}}
async function acOpen(tid,prefill){if($('#acm_ok'))$('#acm_ok').textContent=tx('action.submit');
 await acTypes();const t=AC_TYPES.find(x=>x.id===tid);if(!t){toast(tx('action.missing_type'),false);return;}
 ACM={t,mode:'invoke'};$('#acm_oplabel').textContent=tx('action.operator');
 $('#acm_title').textContent=tx('action.start_named',{name:t.cn});
 $('#acm_sub').textContent=t.desc+(t.risk==='high'?tx('action.high_note'):tx('action.low_note'));
 $('#acm_fields').innerHTML=t.params.map(p=>{
  const v=esc((prefill&&prefill[p.name])||'');
  if(p.type==='select')return `<div style="margin-bottom:10px"><label for="acm_p_${esc(p.name)}">${esc(p.cn)}${p.required?tx('action.required_suffix'):''}</label><br><select id="acm_p_${esc(p.name)}" style="width:100%;margin-top:4px"><option value="">${esc(tx('action.choose'))}</option>${(p.options||[]).map(o=>`<option>${esc(o)}</option>`).join('')}</select></div>`;
  if(p.type==='textarea')return `<div style="margin-bottom:10px"><label for="acm_p_${esc(p.name)}">${esc(p.cn)}${p.required?tx('action.required_suffix'):''}</label><br><textarea id="acm_p_${esc(p.name)}" rows="3" style="width:100%;margin-top:4px;resize:vertical">${v}</textarea></div>`;
  return `<div style="margin-bottom:10px"><label for="acm_p_${esc(p.name)}">${esc(p.cn)}${p.required?tx('action.required_suffix'):''}</label><br><input id="acm_p_${esc(p.name)}" value="${v}" style="width:100%;margin-top:4px"></div>`;}).join('');
 $('#acm_op').value=localStorage.getItem('rv_reviewer')||'';
 $('#ac_modal').style.display='flex';}
function acmClose(){$('#ac_modal').style.display='none';ACM=null;}
async function acmSubmit(){if(!ACM)return;
 if(ACM.mode==='resolve'){const operator=$('#acm_op').value.trim();const outcome=$('#acm_p_outcome').value;const comment=$('#acm_p_comment').value.trim();
  if(!outcome){toast(tx('action.need_outcome'),false);return;}if(!operator){toast(tx('action.need_resolver'),false);$('#acm_op').focus();return;}if(!comment){toast(tx('action.need_evidence'),false);$('#acm_p_comment').focus();return;}
  const d=await J('/api/action/resolve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ACM.id,outcome,operator,comment})}).catch(e=>({error:''+e}));
  if(d.error){toast(d.error,false);return;}
  try{localStorage.setItem('rv_reviewer',operator);}catch(e){}
  acmClose();toast(outcome==='executed'?tx('action.marked_done'):tx('action.marked_failed'),true);acLogLoad();return;}
 if(ACM.mode==='approve'){const approver=$('#acm_op').value.trim();const comment=($('#acm_p_comment')&&$('#acm_p_comment').value.trim())||'';
  if(!approver){toast(tx('action.need_reviewer'),false);return;}
  const d=await J('/api/action/approve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ACM.id,decision:ACM.decision,approver,comment})}).catch(e=>({error:''+e}));
  if(d.error){toast(d.error,false);return;}
  try{localStorage.setItem('rv_reviewer',approver);}catch(e){}
  acmClose();acToast(d);acLogLoad();return;}
 const t=ACM.t;const params={};
 for(const p of t.params){const el=$('#acm_p_'+p.name);const v=(el&&el.value.trim())||'';
  if(p.required&&!v){toast(tx('action.need_field',{name:p.cn}),false);el&&el.focus();return;}params[p.name]=v;}
 const operator=$('#acm_op').value.trim();if(!operator){toast(tx('action.need_operator'),false);$('#acm_op').focus();return;}
 try{localStorage.setItem('rv_reviewer',operator);}catch(e){}
 const d=await J('/api/action/invoke',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action_id:t.id,params,operator,...(ACM.objects?{objects:ACM.objects}:{})})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 acmClose();acToast(d);
 if($('#p_actioncenter').classList.contains('on'))acLogLoad();}
function acResolve(id){const x=AC_LOG.find(r=>r.id===id);if(!x)return;ACM={mode:'resolve',id};
 $('#acm_title').textContent=tx('action.resolve_title',{name:x.action_cn||''});
 $('#acm_sub').textContent=tx('action.resolve_help');
 $('#acm_fields').innerHTML=`<div class="muted" style="font-size:12px;margin-bottom:10px">${esc(tx('action.record'))} ${esc(x.id)} · ${esc(x.ts||'')} · ${esc(tx('action.params'))}:${esc(Object.entries(x.params||{}).map(([k,v])=>k+'='+v).join(';')||tx('action.none'))}</div>
  <div style="margin-bottom:10px"><label for="acm_p_outcome">${esc(tx('action.outcome'))}</label><br><select id="acm_p_outcome" style="width:100%;margin-top:4px"><option value="">${esc(tx('action.choose'))}</option><option value="executed">${esc(tx('action.done'))}</option><option value="failed">${esc(tx('action.not_done'))}</option></select></div>
  <div style="margin-bottom:10px"><label for="acm_p_comment">${esc(tx('action.evidence'))}</label><br><textarea id="acm_p_comment" rows="3" style="width:100%;margin-top:4px;resize:vertical" placeholder="${esc(tx('action.evidence_hint'))}"></textarea></div>`;
 if($('#acm_ok'))$('#acm_ok').textContent=tx('action.save_outcome');$('#acm_oplabel').textContent=tx('action.resolver');
 $('#acm_op').value=localStorage.getItem('rv_reviewer')||'';$('#ac_modal').style.display='flex';}
function acApprove(id,decision){ACM={mode:'approve',id,decision};$('#acm_oplabel').textContent=tx('action.reviewer');
 $('#acm_ok').textContent=decision==='approve'?tx('action.submit_approve'):tx('action.submit_deny');
 $('#acm_title').textContent=decision==='approve'?tx('action.approve_title'):tx('action.deny_title');
 $('#acm_sub').textContent=decision==='approve'?tx('action.approve_note'):tx('action.deny_note');
 $('#acm_fields').innerHTML=`<div style="margin-bottom:10px"><label for="acm_p_comment">${esc(tx('action.comment'))}${decision==='deny'?tx('action.required_suffix'):tx('action.optional')}</label><br><textarea id="acm_p_comment" rows="3" style="width:100%;margin-top:4px"></textarea></div>`;
 $('#acm_op').value=localStorage.getItem('rv_reviewer')||'';
 $('#ac_modal').style.display='flex';}
