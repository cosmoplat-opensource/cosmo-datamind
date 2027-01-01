/* DR-210 智能体工坊:选本体、勾选开放的工具和知识库、设定护栏,生成可试聊、可导出的业务智能体。
   依赖主应用提供的 J/$/esc/jsAttr/toast 与 i18n.js 的 tx。 */
// 工具名按界面语言显示;表里没有的工具用服务端给的名称
const asToolName=t=>{const v=tx('studio.tool.'+t.name);return v.startsWith('studio.tool.')?t.cn:v;};
let AS_STATE={agents:[],options:{graphs:[],docs:[],tools:[]},cur:null,harness:null},AS_HARNESS_REQ=0;
const AS_NAME_MAX=60,AS_COPY_SUFFIX='（副本）';
function asCopyName(name){
 const limit=AS_NAME_MAX-Array.from(AS_COPY_SUFFIX).length;
 return Array.from(String(name||'').trim()).slice(0,limit).join('')+AS_COPY_SUFFIX;}
function asKindLabel(kind){
 switch(kind){
  case 'read': return tx('studio.kind.read');
  case 'write': return tx('studio.kind.write');
  default: return kind;
 }}
function asStopLabel(stopped){
 switch(stopped){
  case 'engine_error': return tx('studio.stop.engine_error');
  case 'unstructured': return tx('studio.stop.unstructured');
  case 'max_steps': return tx('studio.stop.max_steps');
  default: return stopped;
 }}

async function asInit(){const d=await J('/api/studio/agents');
 if(d.error){$('#as_list').innerHTML=`<div class="muted c-error">${esc(tx('studio.list_failed',{error:d.error}))}</div>`;return;}
 AS_STATE.agents=d.agents||[];AS_STATE.options=d.options||AS_STATE.options;
 asRenderList();
 const keep=AS_STATE.cur&&AS_STATE.agents.find(a=>a.id===AS_STATE.cur.id);
 if(keep)asOpen(keep.id);else if(AS_STATE.agents.length)asOpen(AS_STATE.agents[0].id);else asNew();}

function asRenderList(){const items=AS_STATE.agents;
 $('#as_list').innerHTML=`<div class="row spread items-center mb-8"><b>${esc(tx('studio.my_agents',{n:items.length}))}</b><button onclick="asNew()">${esc(tx('studio.new'))}</button></div>`
  +(items.length?items.map(a=>`<div class="as-item${AS_STATE.cur&&AS_STATE.cur.id===a.id?' on':''}" role="button" tabindex="0" onclick="asOpen(${jsAttr(a.id)})" onkeydown="if(event.key==='Enter')asOpen(${jsAttr(a.id)})">
   <div>${esc(a.name)}</div><div class="muted">${esc(tx('studio.item_meta',{graph:asGraphName(a.graph),n:a.tools.length,actions:a.guardrails.actions==='propose'?tx('studio.actions_on'):tx('studio.actions_off')}))}</div></div>`).join('')
  :`<div class="muted">${esc(tx('studio.empty'))}</div>`);}

function asGraphName(k){const g=AS_STATE.options.graphs.find(x=>x.id===k);return g?g.name:k;}

function asShowUnsaved(){
 AS_HARNESS_REQ++;AS_STATE.harness=null;
 asRenderList();asRenderForm();
 $('#as_harness').innerHTML=`<div class="muted">${esc(tx('studio.harness_hint'))}</div>`;
 $('#as_try').style.display='none';
 $('#as_hits').innerHTML='';$('#as_run_out').innerHTML='';}

function asNew(){const g=AS_STATE.options.graphs[0];
 AS_STATE.cur={id:'',name:'',description:'',graph:g?g.id:'',tools:AS_STATE.options.tools.filter(t=>t.default).map(t=>t.name),
  knowledge:{docs:[],ontology:true},guardrails:{actions:'off',sql_check:true},instructions:''};
 asShowUnsaved();}

function asDuplicate(){const a=AS_STATE.cur;if(!a||!a.id)return;
 const src=$('#as_name')?asCollect():{
  name:a.name||'',description:a.description||'',graph:a.graph||'',
  tools:[...(a.tools||[])],
  knowledge:{docs:[...((a.knowledge&&a.knowledge.docs)||[])],ontology:!(a.knowledge&&a.knowledge.ontology===false)},
  guardrails:{actions:(a.guardrails&&a.guardrails.actions)||'off',sql_check:!(a.guardrails&&a.guardrails.sql_check===false)},
  instructions:a.instructions||'',
 };
 AS_STATE.cur={...src,id:'',name:asCopyName(src.name)};
 asShowUnsaved();}

function asOpen(id){const a=AS_STATE.agents.find(x=>x.id===id);if(!a)return;
 AS_HARNESS_REQ++;AS_STATE.cur=JSON.parse(JSON.stringify(a));AS_STATE.harness=null;
 asRenderList();asRenderForm();asHarness();$('#as_try').style.display='';$('#as_hits').innerHTML='';$('#as_run_out').innerHTML='';}

function asRenderForm(){const a=AS_STATE.cur,o=AS_STATE.options;
 if(!o.graphs.length){$('#as_form').innerHTML=`<div class="muted">${esc(tx('studio.no_graphs'))}</div>`;return;}
 const tools=o.tools.map(t=>`<label class="as-check"><input type="checkbox" name="as_tool" value="${esc(t.name)}"${a.tools.includes(t.name)?' checked':''}${t.kind==='write'||['list_actions','get_action_status'].includes(t.name)?' data-action="1"':''}> ${esc(asToolName(t))} <code>${esc(t.name)}</code> <span class="muted">${esc(asKindLabel(t.kind))}</span></label>`).join('');
 const docs=o.docs.length?o.docs.map(n=>`<label class="as-check"><input type="checkbox" name="as_doc" value="${esc(n)}"${a.knowledge.docs.includes(n)?' checked':''}> ${esc(n)}</label>`).join('')
  :`<div class="muted">${esc(tx('studio.no_docs'))}</div>`;
 $('#as_form').innerHTML=`<div class="as-grid">
  <label for="as_name">${esc(tx('studio.field.name'))}</label><input id="as_name" maxlength="${AS_NAME_MAX}" value="${esc(a.name)}" placeholder="${esc(tx('studio.field.name_ph'))}">
  <label for="as_desc">${esc(tx('studio.field.desc'))}</label><input id="as_desc" maxlength="300" value="${esc(a.description)}" placeholder="${esc(tx('studio.field.desc_ph'))}">
  <label for="as_graph">${esc(tx('studio.field.graph'))}</label><select id="as_graph">${o.graphs.map(g=>`<option value="${esc(g.id)}"${g.id===a.graph?' selected':''}>${esc(g.name)}</option>`).join('')}</select></div>
  <h4>${esc(tx('studio.section.tools'))}</h4><div class="as-checks">${tools}</div>
  <h4>${esc(tx('studio.section.knowledge'))}</h4><label class="as-check"><input type="checkbox" id="as_kont"${a.knowledge.ontology?' checked':''}> ${esc(tx('studio.knowledge_ontology'))}</label><div class="as-checks">${docs}</div>
  <h4>${esc(tx('studio.section.guardrails'))}</h4>
  <label class="as-check"><input type="radio" name="as_act" value="off"${a.guardrails.actions==='off'?' checked':''}> ${esc(tx('studio.guard.actions_off'))}</label>
  <label class="as-check"><input type="radio" name="as_act" value="propose"${a.guardrails.actions==='propose'?' checked':''}> ${esc(tx('studio.guard.actions_propose'))}</label>
  <label class="as-check"><input type="checkbox" id="as_sql"${a.guardrails.sql_check?' checked':''}> ${esc(tx('studio.guard.sql_check'))}</label>
  <div class="muted">${esc(tx('studio.guard.certified_note'))}</div>
  <h4><label for="as_instr">${esc(tx('studio.section.instructions'))}</label></h4><textarea id="as_instr" rows="4" maxlength="4000" placeholder="${esc(tx('studio.field.instr_ph'))}">${esc(a.instructions)}</textarea>
  <div class="row gap-8 mt-10"><button onclick="asSave()">${esc(tx('studio.save'))}</button>${a.id?`<button class="ghost" onclick="asExport()">${esc(tx('studio.export'))}</button><button type="button" class="ghost" onclick="asDuplicate()">${esc(tx('studio.duplicate'))}</button><button class="ghost" onclick="asDelete()">${esc(tx('qa.delete'))}</button>`:''}</div>`;
 document.querySelectorAll('input[name=as_act]').forEach(r=>r.onchange=asActionToggle);asActionToggle();}

function asActionToggle(){const on=(document.querySelector('input[name=as_act]:checked')||{}).value==='propose';
 document.querySelectorAll('input[name=as_tool][data-action]').forEach(c=>{c.disabled=!on;if(on)c.checked=true;});}

function asCollect(){const a=AS_STATE.cur;
 return {id:a.id||undefined,name:$('#as_name').value,description:$('#as_desc').value,graph:$('#as_graph').value,
  tools:[...document.querySelectorAll('input[name=as_tool]:checked')].map(c=>c.value),
  knowledge:{docs:[...document.querySelectorAll('input[name=as_doc]:checked')].map(c=>c.value),ontology:$('#as_kont').checked},
  guardrails:{actions:(document.querySelector('input[name=as_act]:checked')||{}).value||'off',sql_check:$('#as_sql').checked},
  instructions:$('#as_instr').value};}

async function asSave(){const d=await J('/api/studio/agents',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(asCollect())});
 if(d.error){toast(tx('studio.save_failed',{error:d.error}),false);return;}
 toast(tx('studio.saved'),true);AS_STATE.cur=d.agent;await asInit();}

async function asDelete(){const a=AS_STATE.cur;if(!a||!a.id||!confirm(tx('studio.delete_confirm',{name:a.name})))return;
 const d=await J('/api/studio/agents/'+encodeURIComponent(a.id)+'/delete',{method:'POST'});
 if(d.error){toast(tx('studio.delete_failed',{error:d.error}),false);return;}
 toast(tx('studio.deleted'),true);AS_STATE.cur=null;AS_STATE.harness=null;await asInit();}

function asExport(){const a=AS_STATE.cur;if(a&&a.id)location.href='/api/studio/agents/'+encodeURIComponent(a.id)+'/export';}

function asRenderHarness(d){
 $('#as_harness').innerHTML=`<h4>${esc(tx('studio.claude_title'))}</h4><pre class="as-pre">${esc(d.claude_command)}</pre>
  <div class="muted">${esc(tx('studio.claude_note',{version:d.mcp_min_version}))}</div>
  <details><summary>${esc(tx('studio.system_prompt'))}</summary><pre class="as-pre">${esc(d.prompt)}</pre></details>
  <details><summary>${esc(tx('studio.mcp_config'))}</summary><pre class="as-pre">${esc(JSON.stringify(d.mcp_config,null,2))}</pre></details>`;}

async function asHarness(){const a=AS_STATE.cur;if(!a||!a.id)return;
 const req=++AS_HARNESS_REQ,id=a.id;
 const d=await J('/api/studio/agents/'+encodeURIComponent(id)+'/harness');
 if(req!==AS_HARNESS_REQ||!AS_STATE.cur||AS_STATE.cur.id!==id)return;
 if(d.error){AS_STATE.harness=null;$('#as_harness').innerHTML=`<div class="muted c-error">${esc(tx('studio.harness_failed',{error:d.error}))}</div>`;return;}
 AS_STATE.harness=d;asRenderHarness(d);}

function asRefreshLang(){
 if(!AS_STATE.cur)return;
 if($('#as_name'))AS_STATE.cur={...AS_STATE.cur,...asCollect(),id:AS_STATE.cur.id||''};
 asRenderList();asRenderForm();
 if(AS_STATE.harness)asRenderHarness(AS_STATE.harness);
 else if(!AS_STATE.cur.id)$('#as_harness').innerHTML=`<div class="muted">${esc(tx('studio.harness_hint'))}</div>`;}

async function asSearch(){const a=AS_STATE.cur,q=$('#as_q').value.trim();if(!a||!a.id)return;
 if(!q){$('#as_q').focus();toast(tx('studio.need_text'),false);return;}
 const d=await J('/api/knowledge/search?agent='+encodeURIComponent(a.id)+'&q='+encodeURIComponent(q));
 if(d.error){$('#as_hits').innerHTML=`<div class="muted c-error">${esc(tx('studio.search_failed',{error:d.error}))}</div>`;return;}
 $('#as_hits').innerHTML=(d.hits||[]).length?d.hits.map((h,i)=>`<div class="step"><b>[${i+1}] ${esc(h.source)}${h.path?' · '+esc(h.path):''}</b><pre class="as-pre">${esc(h.text)}</pre></div>`).join('')
  :`<div class="muted">${esc(tx('studio.search_empty'))}</div>`;}

async function asRun(){const a=AS_STATE.cur,q=$('#as_run_q').value.trim();if(!a||!a.id)return;if(!q){$('#as_run_q').focus();toast(tx('studio.need_text'),false);return;}
 $('#as_run_out').innerHTML=`<div class="muted">${esc(tx('studio.running'))}</div>`;
 const d=await J('/api/studio/agents/'+encodeURIComponent(a.id)+'/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({q}),timeoutMs:600000});
 if(d.error){$('#as_run_out').innerHTML=`<div class="muted c-error">${esc(d.error)}</div>`;return;}
 const steps=(d.steps||[]).map((s,i)=>`<details><summary>${i+1}. ${esc(s.tool)}${s.error?` <span class="c-error">${esc(tx('studio.step_failed'))}</span>`:''}</summary><pre class="as-pre">${esc(JSON.stringify(s.args))}\n\n${esc(s.result)}</pre></details>`).join('');
 const note=d.stopped?`<div class="muted c-caution">${esc(asStopLabel(d.stopped))}${d.detail?':'+esc(d.detail):''}</div>`:'';
 $('#as_run_out').innerHTML=note+(d.answer?`<div class="step keep-breaks">${esc(d.answer)}</div>`:'')
  +((d.sources||[]).length?`<div class="muted">${esc(tx('studio.sources',{sources:d.sources.join(tx('studio.list_sep'))}))}</div>`:'')
  +(steps?`<h4>${esc(tx('studio.tool_calls',{n:d.steps.length}))}</h4>${steps}`:'');}

Object.assign(window,{asInit,asNew,asDuplicate,asOpen,asSave,asDelete,asExport,asSearch,asRun,asActionToggle,asRefreshLang});
