/* DR-210 智能体工坊:选本体、勾选开放的工具和知识库、设定护栏,生成可试聊、可导出的业务智能体。
   依赖主应用提供的 J/$/esc/jsAttr/toast。 */
let AS_STATE={agents:[],options:{graphs:[],docs:[],tools:[]},cur:null};
const AS_KIND={read:'只读',write:'形成业务记录'};
const AS_STOP={engine_error:'智能引擎返回错误',unstructured:'模型没有按约定格式回复，以下是原文',max_steps:'工具调用次数已达上限，未得出结论'};

async function asInit(){const d=await J('/api/studio/agents');
 if(d.error){$('#as_list').innerHTML=`<div class="muted" style="color:#b91c1c">智能体列表加载失败:${esc(d.error)}</div>`;return;}
 AS_STATE.agents=d.agents||[];AS_STATE.options=d.options||AS_STATE.options;
 asRenderList();
 const keep=AS_STATE.cur&&AS_STATE.agents.find(a=>a.id===AS_STATE.cur.id);
 if(keep)asOpen(keep.id);else if(AS_STATE.agents.length)asOpen(AS_STATE.agents[0].id);else asNew();}

function asRenderList(){const items=AS_STATE.agents;
 $('#as_list').innerHTML=`<div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px"><b>我的智能体(${items.length})</b><button onclick="asNew()">+ 新建</button></div>`
  +(items.length?items.map(a=>`<div class="as-item${AS_STATE.cur&&AS_STATE.cur.id===a.id?' on':''}" role="button" tabindex="0" onclick="asOpen(${jsAttr(a.id)})" onkeydown="if(event.key==='Enter')asOpen(${jsAttr(a.id)})">
   <div>${esc(a.name)}</div><div class="muted">${esc(asGraphName(a.graph))} · 工具 ${a.tools.length} 个 · ${a.guardrails.actions==='propose'?'可发起动作':'不发起动作'}</div></div>`).join('')
  :'<div class="muted">还没有智能体。选一个已建好的本体，新建第一个。</div>');}

function asGraphName(k){const g=AS_STATE.options.graphs.find(x=>x.id===k);return g?g.name:k;}

function asNew(){const g=AS_STATE.options.graphs[0];
 AS_STATE.cur={id:'',name:'',description:'',graph:g?g.id:'',tools:AS_STATE.options.tools.filter(t=>t.default).map(t=>t.name),
  knowledge:{docs:[],ontology:true},guardrails:{actions:'off',sql_check:true},instructions:''};
 asRenderList();asRenderForm();$('#as_harness').innerHTML='<div class="muted">保存后生成系统提示词、MCP 配置和导出包。</div>';$('#as_try').style.display='none';}

function asOpen(id){const a=AS_STATE.agents.find(x=>x.id===id);if(!a)return;AS_STATE.cur=JSON.parse(JSON.stringify(a));
 asRenderList();asRenderForm();asHarness();$('#as_try').style.display='';$('#as_hits').innerHTML='';$('#as_run_out').innerHTML='';}

function asRenderForm(){const a=AS_STATE.cur,o=AS_STATE.options;
 if(!o.graphs.length){$('#as_form').innerHTML='<div class="muted">当前没有可用的本体。先在「本体构建」里建好一个本体，再来搭智能体。</div>';return;}
 const tools=o.tools.map(t=>`<label class="as-check"><input type="checkbox" name="as_tool" value="${esc(t.name)}"${a.tools.includes(t.name)?' checked':''}${t.kind==='write'||['list_actions','get_action_status'].includes(t.name)?' data-action="1"':''}> ${esc(t.cn)} <code>${esc(t.name)}</code> <span class="muted">${esc(AS_KIND[t.kind]||t.kind)}</span></label>`).join('');
 const docs=o.docs.length?o.docs.map(n=>`<label class="as-check"><input type="checkbox" name="as_doc" value="${esc(n)}"${a.knowledge.docs.includes(n)?' checked':''}> ${esc(n)}</label>`).join('')
  :'<div class="muted">还没有上传文档。可在「本体构建」页上传制度、设计文档等资料。</div>';
 $('#as_form').innerHTML=`<div class="as-grid">
  <label for="as_name">名称(必填)</label><input id="as_name" maxlength="60" value="${esc(a.name)}" placeholder="例如:计划员助手">
  <label for="as_desc">说明</label><input id="as_desc" maxlength="300" value="${esc(a.description)}" placeholder="这个智能体帮谁、做什么">
  <label for="as_graph">本体</label><select id="as_graph">${o.graphs.map(g=>`<option value="${esc(g.id)}"${g.id===a.graph?' selected':''}>${esc(g.name)}</option>`).join('')}</select></div>
  <h4>开放的工具</h4><div class="as-checks">${tools}</div>
  <h4>知识库</h4><label class="as-check"><input type="checkbox" id="as_kont"${a.knowledge.ontology?' checked':''}> 本体概念(对象、属性、关系和指标)</label><div class="as-checks">${docs}</div>
  <h4>护栏</h4>
  <label class="as-check"><input type="radio" name="as_act" value="off"${a.guardrails.actions==='off'?' checked':''}> 不发起业务动作</label>
  <label class="as-check"><input type="radio" name="as_act" value="propose"${a.guardrails.actions==='propose'?' checked':''}> 可以发起动作(高风险动作进入人工审批，智能体不能批准)</label>
  <label class="as-check"><input type="checkbox" id="as_sql"${a.guardrails.sql_check?' checked':''}> 给出 SQL 前必须先通过执行前检查</label>
  <div class="muted">对外取数只用业务已确认的指标，这一条不能关闭。</div>
  <h4><label for="as_instr">补充要求</label></h4><textarea id="as_instr" rows="4" maxlength="4000" placeholder="例如:回答面向车间主任，结论放在第一句">${esc(a.instructions)}</textarea>
  <div class="row" style="gap:8px;margin-top:10px"><button onclick="asSave()">保存</button>${a.id?`<button class="ghost" onclick="asExport()">导出包</button><button class="ghost" onclick="asDelete()">删除</button>`:''}</div>`;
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
 if(d.error){toast('保存失败:'+d.error,false);return;}
 toast('已保存',true);AS_STATE.cur=d.agent;await asInit();}

async function asDelete(){const a=AS_STATE.cur;if(!a||!a.id||!confirm('删除智能体「'+a.name+'」？已导出的配置将无法再连接它。'))return;
 const d=await J('/api/studio/agents/'+encodeURIComponent(a.id)+'/delete',{method:'POST'});
 if(d.error){toast('删除失败:'+d.error,false);return;}
 toast('已删除',true);AS_STATE.cur=null;await asInit();}

function asExport(){const a=AS_STATE.cur;if(a&&a.id)location.href='/api/studio/agents/'+encodeURIComponent(a.id)+'/export';}

async function asHarness(){const a=AS_STATE.cur;if(!a||!a.id)return;
 const d=await J('/api/studio/agents/'+encodeURIComponent(a.id)+'/harness');
 if(d.error){$('#as_harness').innerHTML=`<div class="muted" style="color:#b91c1c">生成失败:${esc(d.error)}</div>`;return;}
 $('#as_harness').innerHTML=`<h4>在 Claude Code 里使用</h4><pre class="as-pre">${esc(d.claude_command)}</pre>
  <div class="muted">需要 cosmo-datamind-mcp ${esc(d.mcp_min_version)} 及以上。MCP 服务只开放上面勾选的工具，本体固定为所选本体。其它客户端用导出包里的配置。</div>
  <details><summary>系统提示词</summary><pre class="as-pre">${esc(d.prompt)}</pre></details>
  <details><summary>MCP 配置(.mcp.json)</summary><pre class="as-pre">${esc(JSON.stringify(d.mcp_config,null,2))}</pre></details>`;}

async function asSearch(){const a=AS_STATE.cur,q=$('#as_q').value.trim();if(!a||!a.id||!q)return;
 const d=await J('/api/knowledge/search?agent='+encodeURIComponent(a.id)+'&q='+encodeURIComponent(q));
 if(d.error){$('#as_hits').innerHTML=`<div class="muted" style="color:#b91c1c">检索失败:${esc(d.error)}</div>`;return;}
 $('#as_hits').innerHTML=(d.hits||[]).length?d.hits.map((h,i)=>`<div class="step"><b>[${i+1}] ${esc(h.source)}${h.path?' · '+esc(h.path):''}</b><pre class="as-pre">${esc(h.text)}</pre></div>`).join('')
  :'<div class="muted">知识库里没有找到相关内容。</div>';}

async function asRun(){const a=AS_STATE.cur,q=$('#as_run_q').value.trim();if(!a||!a.id||!q)return;
 $('#as_run_out').innerHTML='<div class="muted">智能体正在调用工具…</div>';
 const d=await J('/api/studio/agents/'+encodeURIComponent(a.id)+'/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({q}),timeoutMs:600000});
 if(d.error){$('#as_run_out').innerHTML=`<div class="muted" style="color:#b91c1c">${esc(d.error)}</div>`;return;}
 const steps=(d.steps||[]).map((s,i)=>`<details><summary>${i+1}. ${esc(s.tool)}${s.error?' <span style="color:#b91c1c">(未成功)</span>':''}</summary><pre class="as-pre">${esc(JSON.stringify(s.args))}\n\n${esc(s.result)}</pre></details>`).join('');
 const note=d.stopped?`<div class="muted" style="color:#b45309">${esc(AS_STOP[d.stopped]||d.stopped)}${d.detail?':'+esc(d.detail):''}</div>`:'';
 $('#as_run_out').innerHTML=note+(d.answer?`<div class="step" style="white-space:pre-wrap">${esc(d.answer)}</div>`:'')
  +((d.sources||[]).length?`<div class="muted">依据:${d.sources.map(esc).join('；')}</div>`:'')
  +(steps?`<h4>工具调用(${d.steps.length})</h4>${steps}`:'');}

Object.assign(window,{asInit,asNew,asOpen,asSave,asDelete,asExport,asSearch,asRun,asActionToggle});
