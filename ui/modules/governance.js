/* Source-scoped, reviewed field definitions. The draft is kept until submit succeeds. */
const gvStates={draft:'待复核',published:'已发布',retired:'已停用',passed:'通过',unchecked:'未检查',failed:'异常',error:'执行失败'};
const gvOption=(v,label=v)=>`<option value="${esc(v)}">${esc(label)}</option>`;
const gvSplit=x=>x.split(/[,，、\n]+/).map(w=>w.trim()).filter(Boolean);
const gvFields=['table','column','cde_code','domain','data_type','name','owner','asset_type','kind','definition','source','version','effective',
 'technical','technical_reviewer','aliases','scope_column','scope_value','unit','value','sql','document','output'];
function govNode(n){
 if(!n.standards?.length)return '';
 return '<h3 class="gd-h">已发布标准 · 上次检查</h3>'+n.standards.map(i=>`<div class="step">${[i.name,i.domain,i.cde_code,i.version,i.column,i.owner].filter(Boolean).map(esc).join(' · ')}
   <br>${esc(i.kind==='reference'&&i.check.state!=='error'?'仅登记定义':gvStates[i.check.state])} · ${esc(i.check.checked_at)}</div>`).join('')+
  (n.upstream_alerts||[]).map(i=>`<div class="step"><b>上游预警 · ${esc(i.name)}</b><br>${i.path.map(esc).join(' ← ')}<br>${[gvStates[i.check.state],i.owner,i.check.checked_at].map(esc).join(' · ')}</div>`).join('');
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
 $('#gv_column').innerHTML=''; $('#gv_scope_column').innerHTML=gvOption('','全部记录');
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
 const outcome=c.kind==='reference'&&ck.state!=='error'?'仅登记定义':`${gvStates[ck.state]||'未查'}${ck.rows!=null?' · '+ck.invalid+' / '+ck.rows+' 行异常':''}`;
 return `<span class="gv-badge">${esc(gvStates[c.state])}</span>${[c.domain,c.name,c.cde_code,c.version].filter(Boolean).map(esc).join(' · ')} · ${esc(c.table)}.${esc(c.column)}　<span class="${['failed','error'].includes(ck.state)?'gv-warn':'gv-ok'}">${esc(outcome)}</span>`;
}
function gvRows(d){
 const host=$('#gv_records');
 if(d.error){gvStatus(d.error);return;}
 const items=d.items||[];
 gvCards=items;gvAlerts(d);
 $('#gv_total').textContent=`${items.filter(i=>i.state==='published').length} 项已发布 · ${items.filter(i=>i.state==='draft').length} 项待复核`;
 host.innerHTML=items.map(c=>{
   const defs=[['业务域',c.domain],['关键数据元',c.cde_code],['数据元类型',c.data_type],['资产',c.asset_type],['责任方',c.owner],['依据',c.source],['版本',c.version],['适用期',c.effective],
    ['业务定义',c.definition],['技术口径',c.technical],['技术确认人',c.technical_reviewer],['单位',c.unit],['术语',c.aliases.join('、')],
    ['规则',(d.kinds[c.kind]||'')+(c.value!=null?' '+String(c.value):'')],['作用范围',c.scope_column?c.scope_column+' = '+c.scope_value:'整列'],
    ['计算表达式',c.expression],['加工来源',c.inputs?.join('、')],['筛选与连接字段',c.condition_fields?.join('、')],['计算条件',c.conditions_sql?.join(' · ')],['关联动作',c.actions.join('、')],
    ['发布复核',c.reviewer?c.reviewer+' · '+c.published_at:''],['停用',c.retired_by?c.retired_by+' · '+c.retired_at:'']];
   const review=c.state==='retired'?'':`<div class="gv-tools"><label>复核人<input aria-label="复核人" placeholder="姓名或工号"></label>
    ${c.state==='draft'?`<button data-op="publish" ${c.cde_code&&!c.technical_at?'disabled':''}>确认发布</button>`:'<button class="ghost" data-op="revise">创建修订</button>'}<button class="ghost" data-op="retire">${c.state==='draft'?'撤回草稿':'停用'}</button></div>`;
   const history=(c.history||[]).slice().reverse().map(s=>esc(s.checked_at)+' · '+esc(gvrCheck(s,c.kind==='reference')));
   return `<details data-id="${esc(c.id)}"><summary>${gvSummary(c)}</summary><div class="gv-details">
    ${defs.filter(x=>x[1]).map(([k,v])=>`<div><b>${k}</b>　${esc(v)}</div>`).join('')}
    <div class="gv-note">最近一次检查　${history[0]||'无'}</div>
    ${history.length>1?'<details><summary>历史检查</summary>'+history.join('<br>')+'</details>':''}
    <button type="button" class="ghost" data-review aria-expanded="false">版本与影响范围</button>
    <div class="gvr-review" hidden></div>
    ${gvSign(c)}${gvCandidateTerms(c)}
    ${review}</div></details>`;
 }).join('')||'<p class="gv-note">当前库还没有标准。选择表和字段，查看画像后即可建立待复核的定义或质量规则。</p>';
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
   gvStatus('正在只读扫描…');
   res=await gvRequest(op,{table,column,model:$('#gv_model').checked});
   if(res.error){gvStatus(res.error); return;}
   if(table!==$('#gv_table').value||column!==$('#gv_column').value){gvStatus('已切换字段，请重新探查');return;}
   const p=res.profile;
   $('#gv_profile').textContent=`${table}.${column}　${p.type} · ${p.rows} 行 · 去重 ${p.distinct} · 缺失 ${p.missing} · 完整度 ${p.complete_pct==null?'无数据':p.complete_pct+'%'}\n最小值 ${p.minimum??'无'}　最大值 ${p.maximum??'无'}　${p.checked_at}`;
   $('#gv_suggestions').innerHTML=res.candidates.map(s=>`<button class="ghost" data-kind="${esc(s.kind)}">${s.model?'模型建议':'建议'} · ${esc(s.reason)} · 选用</button>`).join('');
   const candidate=res.cde_candidate;
   if(candidate){
    const btn=document.createElement('button');
    btn.type='button';btn.className='ghost';btn.dataset.op='apply-cde';
    btn.textContent='关键数据元候选 · '+candidate.reasons.join('、')+' · 参考类型与约束';
    btn.candidate=candidate;
    $('#gv_suggestions').appendChild(btn);
   }
   gvStatus($('#gv_model').checked&&!res.candidates.some(i=>i.model)?'模型未提供有效建议，已列出本地候选。':'候选仅供参考。选择后可修改，发布前不会影响问数。');return;
  }
  if(op==='apply-cde'){
   const c=btn.candidate;
   if(!c||c.table!==table||c.column!==column)return;
   $('#gv_new').open=true;
   if(!vals.data_type)$('#gv_data_type').value=c.data_type;
   if(!vals.unit)$('#gv_unit').value=c.unit;
   if(vals.kind==='reference')$('#gv_kind').value=c.kind;
   gvStatus('已参考字段依据，保留已填写的内容。是否纳入关键数据元请由责任方确认，确定后填写编码。');
   return;
  }
  if(op==='impact'){
   res=await J('/api/governance?field='+encodeURIComponent(table+'.'+column));
   $('#gv_impact').textContent=res.error||res.impact.map(i=>[i.type,i.name,gvPath(i.path),i.owner,gvStates[i.state]||'',i.actions?.join('、')].filter(Boolean).join(' · ')).join('\n')||'尚未登记该字段的下游依赖。';
   return;
  }
  if(op==='lineage'||op==='caliber'){
   res=await gvRequest('lineage',{sql:vals.sql});
   if(vals.sql!==$('#gv_sql').value.trim()||vals.output!==$('#gv_output').value.trim()){gvStatus('脚本或输出列已修改，请重新解析。');return;}
   $('#gv_parse').textContent=res.error||Object.entries(res.outputs).map(([k,v])=>k+' ← '+v.join('、')).join('\n')+'\n筛选与连接字段　'+(res.conditions.join('、')||'无')+'\n'+res.conditions_sql.join('\n');
   if(!res.error&&Object.keys(res.outputs).length===1)$('#gv_output').value=Object.keys(res.outputs)[0];
   if(op==='caliber'&&!res.error){
    const name=$('#gv_output').value.trim().toLowerCase();
    const draft=Object.hasOwn(res.calibers||{},name)?res.calibers[name]:null;
    if(!draft){gvStatus('请先指定一个加工脚本中的输出列。');return;}
    if(!$('#gv_technical').value.trim())$('#gv_technical').value=draft.technical;
    if(!$('#gv_definition').value.trim())$('#gv_definition').value=draft.definition;
    gvStatus('已保留原有口径，仅填入空白项。请核对计算和筛选条件，补充业务解释。'+
     (!draft.technical||!draft.definition?'部分内容超长，请参照预览手工概括。':''));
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
   gvStatus('正在检查已发布规则…');res=await gvRequest(op);
  }else if(op==='monitor'){
   res=await gvRequest(op,{interval:Number($('#gv_interval').value)});
  }else if(op==='ack'){
   const panel=btn.closest('[data-alert-id]');
   res=await gvRequest(op,{id:panel.dataset.alertId,reviewer:panel.querySelector('[aria-label=处理人]').value.trim(),note:panel.querySelector('[aria-label=处理说明]').value.trim()});
  }else if(op==='cancel'){
   gvEndRevision();$('#gv_new').open=false;gvStatus('已退出修订。');return;
  }else if(target){
   if(op==='revise'){await gvRevise(target.dataset.id);return;}
   const who=op==='technical'?'技术复核人':'复核人';
   const reviewer=target.querySelector('[aria-label='+who+']').value.trim();
   if(!reviewer){gvStatus('请填写'+who);return;}
   const accepted_aliases=Array.from(target.querySelectorAll('[data-alias]:checked'),x=>x.dataset.alias);
   const technical=target.querySelector('[aria-label=核对技术口径]')?.value;
   const definition=op==='publish'?target.querySelector('[aria-label=核对业务口径]')?.value:undefined;
   res=await gvRequest(op,{id:target.dataset.id,reviewer,technical,definition,accepted_aliases});
  }else return;
  if(res.error){gvStatus(res.error);return;}
  gvStatus(({technical:'技术复核已完成，请由业务复核人确认发布。',monitor:'已保存检查计划。',ack:'已认领，修复后请重新检查。',draft:'已保存草稿并检查。展开下方记录，核对范围与异常情况后再确认发布。',scan:'检查完成，历史已保存。',publish:'已发布，对关联查询和动作立即生效。',retire:'已停用，保留历史。'})[op]);
  gvRows(await J('/api/governance'));
  if(op==='draft'||op==='technical'){
   gvEndRevision();
   const row=$('#gv_records details[data-id="'+res.item.id+'"]');
   if(row){row.open=true;row.scrollIntoView({block:'nearest'});}
  }
  if(op!=='draft')qualityLoad(false);
 }finally{btn.disabled=false;}
}
async function govLoad(){
 const box=$('#gov_workspace');
 if(!box)return;
 const d=await J('/api/governance');
 if(d.error){box.textContent=d.error;return;}
 if($('#gv_records')){gvRows(d);return;}
 box.innerHTML=`<div class="gv-head"><div><strong>字段标准与质量规则</strong>　<span class="gv-note" id="gv_total"></span></div>
 <div class="gv-tools"><label>服务端定时检查<select id="gv_interval" aria-label="服务端定时检查">${[0,5,15,60,1440].map(m=>gvOption(m,m===0?'关闭':m===1440?'每天':m===60?'每小时':'每 '+m+' 分钟')).join('')}</select></label><button class="ghost" data-op="monitor">保存计划</button><button class="ghost" data-op="scan">重新检查并记录</button></div></div>
 <div id="gv_schedule" class="gv-note"></div><div id="gv_alerts"></div>
 <div class="gv-form">${gvControl('table','来源表','','select')}${gvControl('column','来源字段','','select')}</div>
 <div class="gv-tools"><button data-op="profile">查看字段画像</button><button class="ghost" data-op="impact">查看影响范围</button>
 <label class="gv-note"><input type="checkbox" id="gv_model"> 请已配置的模型建议规则，仅发送行数、去重数与缺失统计</label></div>
 <div id="gv_profile" class="gv-result"></div><div id="gv_suggestions" class="gv-tools"></div><div id="gv_impact" class="gv-result"></div>
 <details id="gv_new"><summary>新建标准与规则</summary>
 <div id="gv_revision" class="gv-result"></div><button hidden class="ghost" id="gv_cancel" data-op="cancel">退出修订</button>
 <p class="gv-note">填写编码可登记关键数据元（CDE）。请同时填写业务域、类型、版本、业务定义和依据，指定可执行的约束。金额须有单位，发布需先技术复核，再由另一人确认业务口径。</p>
 <div class="gv-form">
 ${gvControl('name','业务名称 *','如 实际毛利')}${gvControl('owner','责任方 *','部门或负责人')}
 ${gvControl('domain','业务域','如 销售、生产')}${gvControl('cde_code','关键数据元编码','如 SALE.AMT，选填')}${gvControl('data_type','数据元类型','','select')}
 ${gvControl('asset_type','资产类型','','select')}${gvControl('kind','规则','','select')}
 ${gvControl('value','阈值或允许值','枚举值用逗号隔开')}${gvControl('unit','单位','如 元')}
 ${gvControl('scope_column','限定范围列','','select')}${gvControl('scope_value','适用取值','如 delivered')}
 ${gvControl('aliases','业务别名','逗号分隔')}${gvControl('source','依据','制度名称、章节或来源编号')}
 ${gvControl('version','版本','如 v1')}${gvControl('effective','生效日期','关键数据元填 YYYY-MM-DD，需到期后发布')}
 ${gvControl('definition','业务定义','说明统计对象与业务边界','textarea')}
 ${gvControl('technical','技术口径','记录计算方法与筛选条件','textarea')}
 ${gvControl('technical_reviewer','普通标准技术联系人','关键数据元在草稿中单独复核')}
 <label>受影响的动作（可多选）<select multiple id="gv_actions" size="3"></select></label></div>
 <details><summary>附加文档与加工血缘</summary>
 <div class="gv-form">${gvControl('document','业务文档节选','如 实际毛利（别名：实际毛利额）','textarea')}
 ${gvControl('sql','加工脚本（仅解析）','SELECT SUM(amount) AS total FROM orders','textarea')}
 ${gvControl('output','绑定的输出列','多列时指定输出别名')}</div>
 <button class="ghost" data-op="lineage">预览字段血缘</button> <button class="ghost" data-op="caliber">提取口径草稿</button>
 <p class="gv-note">仅解析脚本。多列时指定输出列。提取的草稿只填入空白的业务定义和技术口径，请复核业务含义。</p><div class="gv-result" id="gv_parse"></div></details>
 <p class="gv-note">先保存草稿查看检查结果。发布后，未通过检查的字段会限制相应的问数与已选动作，其他字段仍可使用。</p>
 <button data-op="draft">保存草稿并检查</button></details>
 <div id="gv_status" class="gv-result" role="status"></div>${gvrPanel()}<div id="gv_records" class="gv-reviews"></div>`;
 box.onclick=e=>{const b=e.target.closest('button[data-kind]');if(b){$('#gv_new').open=true;$('#gv_kind').value=b.dataset.kind;}else gvOperate(e);};
 $('#gv_data_type').innerHTML=gvOption('','请选择类型')+d.data_types.map(v=>gvOption(v)).join('');
 $('#gv_kind').innerHTML=Object.entries(d.kinds).map(([value,text])=>gvOption(value,text)).join('');
 $('#gv_kind').value='reference';
 $('#gv_asset_type').innerHTML=d.assets.map(v=>gvOption(v)).join('');
 gvRows(d);
 const [tables,ac]=await Promise.all([J('/api/tables'),J('/api/actions')]);
 $('#gv_actions').innerHTML=(ac.types||[]).filter(x=>x.enabled!==false).map(t=>gvOption(t.id,t.cn||t.id)).join('');
 $('#gv_table').innerHTML=gvOption('','请选择数据表')+(Array.isArray(tables)?tables:[]).map(t=>gvOption(t.name,t.name+(t.cn?' · '+t.cn:''))).join('');
 $('#gv_table').onchange=()=>{gvColumns();$('#gv_suggestions').textContent='';};
 $('#gv_column').onchange=()=>{for(const key of ['profile','suggestions','impact','status'])$('#gv_'+key).textContent='';};
}

async function qualityLoad(loadCards=true){const d=await J('/api/quality');
 if(d.error){$('#quality_fields').textContent='';$('#quality_kpis').textContent='';$('#quality_list').textContent=d.error;return;}
 if(loadCards)await govLoad();
 $('#quality_fields').textContent='已检查字段 '+(d.checked_fields??0)+' 个，其中异常 '+(d.failed_fields??0)+' 个。未检查和执行失败的字段单独列示。';
 const L=d.levels||{};
 $('#quality_kpis').innerHTML=[['已扫描表数',d.scanned??'-','#4A5FF3'],['未发现异常的表数',d.passed??'-','#16a34a'],['提醒级检查项',L.warn||0,'#d97706'],['错误级检查项',L.error||0,'#dc2626']].map(([l,n,c])=>`<div class="kpi"><div class="n" style="color:${c}">${n}</div><div class="l">${l}</div></div>`).join('');
 $('#quality_list').innerHTML='<table><tr><th>对象</th><th>规则</th><th>级别</th><th>详情</th></tr>'+
  (d.checks||[]).map(c=>`<tr><td>${esc(c.target)}</td><td>${esc(c.rule)}</td><td><span class="tag ${c.level==='error'?'warn':c.level==='warn'?'warn':'ok'}">${esc(({error:'错误',warn:'提醒',ok:'通过'})[c.level]||c.level)}</span></td><td>${esc(c.detail)}</td></tr>`).join('')+'</table>'+(!(d.checks||[]).length?'<div class="muted" style="padding:10px">本次没有可展示的检查记录</div>':'');}

function govMetric(d){
 if(!d.upstream_fields?.length&&!d.source_fields?.length&&!d.unresolved_inputs?.length)return '';
 return `<div class="step"><b>${tx('metric.g.fields')}</b>　${(d.source_fields||[]).map(esc).join(tx('metric.sep'))||tx('metric.g.from_metrics')}</div>`+
 (d.metric_paths||d.paths||[]).filter(p=>p.length>(d.metric_paths?2:1)).map(p=>'<div class="step">'+tx('metric.g.upstream')+'　'+p.map(esc).join(' ← ')+'</div>').join('')+
 (d.unresolved_inputs?.length?'<div class="step">'+tx('metric.g.unresolved')+'　'+d.unresolved_inputs.map(esc).join(tx('metric.sep'))+'</div>':'')+
 (d.suspension?'<div class="step" role="alert">'+esc(d.suspension)+'</div>':'')+
 (d.build_standards||[]).map(s=>'<div class="step"><b>'+tx('metric.g.basis')+'</b>　'+[s.name,s.cde_code,s.version,s.unit,s.technical,s.source].filter(Boolean).map(esc).join(' · ')+'</div>').join('')+
 (d.standard_changes||[]).map(c=>'<div class="step" role="alert">'+tx('metric.g.changed',{code:esc(c.cde_code),before:esc(c.before),after:esc(c.after||tx('metric.status.deprecated'))})+'</div>').join('')+
 (d.standards||[]).map(s=>`<div class="step"><b>${tx('metric.g.current')}　${esc(s.name)}</b>　${[s.domain,s.cde_code,s.owner,s.reviewer,s.version,s.unit,s.source,s.effective,s.technical,s.check?.state!=='unchecked'?(['passed','failed','error'].includes(s.check?.state)?tx('metric.g.check.'+s.check.state):gvStates[s.check?.state]):''].filter(Boolean).map(esc).join(' · ')}
 ${s.expression?'<br>'+tx('metric.g.expression')+'　'+esc(s.expression):''}${s.conditions_sql?.length?'<br>'+tx('metric.g.conditions')+'　'+s.conditions_sql.map(esc).join(' · '):''}${s.inputs?.length?'<br>'+tx('metric.g.inputs')+'　'+s.inputs.map(esc).join(tx('metric.sep')):''}</div>`).join('');
}
function govCheckSummary(result){
 if(!Array.isArray(result.quality_checks))return '';
 if(!result.quality_checks.length)return '<div class="muted">'+tx('qa.anc.no_quality')+'</div>';
 const passed=result.quality_checks.filter(c=>c.state==='passed').length;
 const text=passed===result.quality_checks.length?passed+' 条适用规则通过':result.quality_checks.length+' 条检查记录，确认通过 '+passed+' 条';
 return '<details><summary class="muted">字段质量 · '+text+'</summary>'+
 result.quality_checks.map(c=>'<div class="step">'+[c.name,c.version,c.path?.join(' ← ')||c.field,c.rows==null?'':c.rows+' 行',c.checked_at].filter(Boolean).map(esc).join(' · ')+'</div>').join('')+'</details>';
}
