/* Filter, export, compare and trace the reviewed records for the selected source. */
const gvrLabels={missing:'缺失',type:'类型不符',below:'低于下限',above:'高于上限',date:'无效日期',enum:'超出允许值',duplicate:'重复'};
const gvrKeys=['q','domain','asset_type','owner','state','outcome'];
let gvrGeneration=0,gvrSnapshot='';
function gvrReasons(check){
 const parts=Object.entries(check?.reasons||{}).map(([key,count])=>gvrLabels[key]+' '+count);
 return parts.join(' · ')||check?.reason||'';
}
function gvrCheck(check,reference=false){
 if(!check)return '未检查';
 if(check.state==='unchecked')return reference?'仅登记定义':'适用范围内无记录';
 const desc=check.rows!=null?'共 '+check.rows+' 行，异常 '+check.invalid+' 行':'';
 return [gvStates[check.state],desc,gvrReasons(check)].filter(Boolean).join(' · ');
}
function gvrPanel(){
 return `<details id="gv_register" class="gvr-panel"><summary>治理台账与导出</summary>
 <div class="gvr-fields">
  <label>名称、编码、别名或字段<input id="gvr_q" type="search" maxlength="120" placeholder="输入关键词"></label>
  ${[['domain','业务域'],['asset_type','资产类型'],['owner','责任方'],['state','发布状态'],['outcome','检查结果']].map(([key,label])=>
   `<label>${label}<select id="gvr_${key}"></select></label>`).join('')}
 </div>
 <div class="gv-tools"><button id="gvr_filter">筛选</button><button class="ghost" id="gvr_reset">重置</button>
 <button class="ghost" id="gvr_export">导出筛选结果 CSV</button></div>
 <p id="gvr_result" role="status"></p><div class="gv-note">每个版本单列一行。导出内容包含责任方、规则与复核信息，请按资料使用范围保管。</div>
 </details>
 <details id="gvr_impact" class="gvr-panel"><summary>批量变更影响分析</summary>
 <label>待变更字段（每行一个，最多 50 个）<textarea id="gvr_fields" rows="3" placeholder="表名.字段名"></textarea></label>
 <div class="gv-tools"><button id="gvr_analyze">查看下游依赖</button><span class="gv-note">按已发布记录和当前本体检查，不修改表结构。</span></div>
 <div id="gvr_paths" aria-live="polite"></div></details>`;
}
function gvrSelect(id,choices){
 $('#gvr_'+id).innerHTML=gvOption('','全部')+Object.entries(choices).map(([key,label])=>gvOption(key,label)).join('');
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
 gvrSelect('asset_type',Object.fromEntries((d.assets||[]).map(k=>[k,k])));
 gvrSelect('state',{draft:'待复核',published:'已发布',retired:'已停用'});
 gvrSelect('outcome',{failed:'异常',error:'执行失败',unchecked:'未检查',passed:'通过',reference:'仅登记定义'});
 const reset=()=>{
  for(const key of gvrKeys)$('#gvr_'+key).value='';
  for(const row of document.querySelectorAll('#gv_records > details'))row.hidden=false;
  $('#gvr_result').textContent='共 '+items.length+' 条记录';
  $('#gvr_export').disabled=!items.length;
 };
 reset();
 let ticket=0;
 const clear=()=>{++ticket;$('#gvr_result').textContent='筛选条件已更改，请重新筛选。';};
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
   msg.textContent='台账已更新，请刷新数据后重试。';return;
  }
  for(const row of document.querySelectorAll('#gv_records > details'))row.hidden=!ids.has(row.dataset.id);
  const counts=Object.entries(res.summary).map(([k,n])=>(k==='reference'?'仅登记定义':gvStates[k])+' '+n);
  msg.textContent=['筛选出 '+res.count+' / '+res.total+' 条记录',...counts].join('　');
  if(download&&res.count){
   const url=URL.createObjectURL(new Blob([res.csv],{type:'text/csv;charset=utf-8'}));
   const a=document.createElement('a');a.href=url;a.download='字段治理台账.csv';a.click();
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
  if(!names.length||names.length>50){output.textContent='请填写 1 至 50 个字段。';return;}
  const r=await gvRequest('impact',{fields:names});
  if(generation!==gvrGeneration||request!==analysis)return;
  if(r.error){output.textContent=r.error;return;}
  output.innerHTML=`<p>已登记依赖的字段 ${r.affected_fields.length} 个　下游记录 ${r.dependents.length} 项　关联动作 ${r.actions.length} 项</p>`+
   (r.unknown.length?'<p class="gv-warn">未查到已登记依赖　'+r.unknown.map(esc).join('、')+'</p>':'')+gvrPaths(r.dependents);
 };
}
function gvrPaths(impacts){
 return impacts.map(row=>`<section class="gvr-path"><strong>${esc(row.name)}</strong>　${[row.type,row.domain,row.owner,gvStates[row.state]||row.state].filter(Boolean).map(esc).join(' · ')}
 ${row.paths.map(p=>'<div>'+p.map(esc).join(' → ')+'</div>').join('')}
 ${row.actions?.length?'关联动作　'+row.actions.map(esc).join('、'):''}</section>`).join('');
}
function gvrValue(v){
 return v==null||v===''||(Array.isArray(v)&&!v.length)?'未填写':esc(Array.isArray(v)?v.join('、'):v);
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
  if(data.snapshot!==gvrSnapshot||records.some(c=>!c)){gvStatus('版本记录已更新，请刷新后重试。');return;}
  const [current,previous]=records;
  const diff=(name,before,after)=>`<div class="gvr-diff"><b>${esc(name)}</b><span>${gvrValue(before)}</span><span>${gvrValue(after)}</span></div>`;
  box.innerHTML=(data.stale?'<p class="gv-warn">原版本已停用，请从当前生效版本重新修订。</p>':'')+
    (previous?`<h4>版本对比</h4>${diff('项目',previous.version||'原版本',current.version||'当前版本')}
      ${data.changes.map(v=>diff(v.label,v.before,v.after)).join('')}
      ${diff('各版本最近一次检查',gvrCheck(previous.check,previous.kind==='reference'),gvrCheck(current.check,current.kind==='reference'))}
      <div class="gv-note">两次检查的时间和数据范围可能不同，请核对各版本的检查记录。</div>`:'')+
    '<h4>版本记录</h4>'+records.map(v=>`<section class="gvr-path"><b>${esc(v.version||v.name)}　${esc(gvStates[v.state])}</b>
      ${[v.owner,v.technical_at?'技术复核 '+v.technical_reviewer:'',v.reviewer?'业务复核 '+v.reviewer:'',v.published_at,v.retired_at?'停用 '+v.retired_at:''].filter(Boolean).map(esc).join(' · ')}</section>`).join('')+
    (data.conflicts.length?'<h4>同名术语</h4>'+data.conflicts.map(c=>`<div class="gvr-path"><b>${esc(c.term)}</b>　${c.pending?'待确认别名':'已登记名称或别名'} · 另见 ${[c.domain,c.name,c.field,c.scope_column?c.scope_column+' = '+c.scope_value:''].filter(Boolean).map(esc).join(' · ')}</div>`).join(''):'')+
    (data.actions_added.length?'<p>新增动作　'+data.actions_added.map(esc).join('、')+'</p>':'')+
    (data.actions_removed.length?'<p>解除关联　'+data.actions_removed.map(esc).join('、')+'</p>':'')+
    '<h4>关联字段影响范围</h4>'+(gvrPaths(data.impact)||'当前未查到其他已登记依赖。');
  box.hidden=false;
  button.setAttribute('aria-expanded','true');
 }finally{button.disabled=false;}
}
