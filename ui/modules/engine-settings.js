/* 引擎设置页:运行时、模型、接口密钥(DR-256 从主页面移出)。先测试再切换。 */
let EG=null;
async function egLoad(){EG=await J('/api/engine/config').catch(e=>({error:''+e}));
 if(EG.error){$('#eg_runtimes').innerHTML=`<div class="muted">${esc(EG.error)}</div>`;return;}
 showRuntime(EG);
 egDraw();}
function egDraw(){
 egRenderLLM();
 const LBL={'claude-code':['Claude Code',tx('engine.sub.claude')],
            'hermes':['Hermes',tx('engine.sub.hermes')],
            'openclaw':['OpenClaw',tx('engine.sub.openclaw')],
            'openai':[tx('engine.compat'),tx('engine.sub.openai')]};
 const _others=EG.runtimes.filter(r=>r!=='openai');
 const _curOk=EG.runtimes.includes(EG.driver);
 $('#eg_runtimes').innerHTML=`<h3 style="margin:0 0 8px">${tx('engine.runtimes')}
   <span class="muted" style="font-weight:400;font-size:12px">${tx('engine.current',{name:esc(EG.driver)})}${_curOk?'':tx('engine.unregistered')}${EG.effective_driver&&EG.effective_driver!==EG.driver?tx('engine.effective',{name:esc(EG.effective_driver)}):''} · ${tx('engine.immediate')}</span></h3>`
  +(_curOk?'':`<div class="muted" style="font-size:12px;color:#b45309;margin-bottom:8px">
     ${tx('engine.fallback1')}${esc(EG.driver)}${tx('engine.fallback2')}
     ${EG.llm&&EG.llm.ready?tx('engine.switch_hint'):tx('engine.setup_hint')}</div>`)
  +(_others.length?'':`<div class="muted" style="font-size:12px">${EG.runtimes.length?tx('engine.only_compat'):tx('engine.none')}
     ${tx('engine.more_later')}</div>`)
  +'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px">'
  +EG.runtimes.map(r=>{const[nm,sub]=LBL[r]||[r,''];const cur=r===EG.driver;const m=EG.models[r]||'';const opts=(EG.model_options[r]||[]);
   return `<div class="step" data-runtime="${esc(r)}" style="border:1px solid ${cur?'#4A5FF3':'#E5E9F2'};border-radius:8px;padding:10px 12px;${cur?'background:#F5F7FF':''}">
    <b>${esc(nm)}</b> ${cur?'<span class="tag ok">'+tx('engine.is_current')+'</span>':''}${r===EG.effective_driver&&!cur?'<span class="tag warn" title="'+tx('engine.actual_tip')+'">'+tx('engine.actual')+'</span>':''}
    <div class="muted" style="font-size:12px;margin:3px 0 8px">${esc(sub)}</div>
    <div style="margin-bottom:6px;display:flex;gap:6px;align-items:center;flex-wrap:wrap">${tx('engine.model')}
     ${opts.length?`<select aria-label="${tx('engine.options',{name:esc(nm)})}" onchange="if(this.value){$('#eg_m_${esc(r)}').value=this.value;}" style="width:132px">
       <option value="">${tx('engine.choose')}</option>${opts.map(o=>`<option value="${esc(o)}">${esc(o)}</option>`).join('')}</select>`:''}
     <input id="eg_m_${esc(r)}" aria-label="${tx('engine.model_of',{name:esc(nm)})}" value="${esc(m)}" placeholder="${tx('engine.default')}" style="width:150px"></div>
    ${r==='hermes'?`<div style="margin-bottom:6px">Provider <select id="eg_hp" aria-label="Hermes Provider" style="width:210px">${EG.hermes_providers.map(p=>`<option value="${esc(p)}" ${p===EG.hermes_provider?'selected':''}>${esc(p||tx('engine.hermes_default'))}</option>`).join('')}</select>
     <div class="muted" style="font-size:12px;margin-top:2px">${tx('engine.oauth')}</div></div>`:''}
    <div style="display:flex;gap:6px;margin-top:4px">
     ${cur?'':`<button class="ghost" onclick="egSwitch(${jsAttr(r)})">${tx('engine.make_current')}</button>`}
     <button class="ghost" onclick="egSaveModel(${jsAttr(r)})">${tx('engine.save_model')}</button>
     <button class="ghost" onclick="egTest(${jsAttr(r)},this)">${tx('engine.test')}</button></div>
    <div class="muted" id="eg_t_${esc(r)}" style="font-size:12px;margin-top:6px"></div></div>`;}).join('')+'</div>';
 // B4 按任务选模:SQL 计划 / 洞察叙述 / 根因诊断 各配独立模型(空=跟随当前引擎)
 const TN={bt_extract:[tx('engine.t.robot'),tx('engine.t.robot_tip')],plan:[tx('engine.t.plan'),tx('engine.t.plan_tip')],narrative:[tx('engine.t.narrative'),tx('engine.t.narrative_tip')],diagnose:[tx('engine.t.diagnose'),tx('engine.t.diagnose_tip')]};
 const allOpts=[...new Set([].concat(...Object.values(EG.model_options||{})))];
 $('#eg_tasks').innerHTML=`<h3 style="margin:0 0 8px">${tx('engine.tasks')} <span class="muted" style="font-weight:400;font-size:12px">${tx('engine.tasks_note')}</span></h3>`
  +'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px">'
  +Object.entries(TN).map(([t,[nm,tip]])=>`<div class="step" style="border:1px solid #E5E9F2;border-radius:8px;padding:10px 12px">
    <b>${esc(nm)}</b>${(EG.task_models||{})[t]?' <span class="tag ok">'+tx('engine.overridden')+'</span>':''}
    <div class="muted" style="font-size:12px;margin:3px 0 8px">${esc(tip)}</div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
     ${allOpts.length?`<select aria-label="${tx('engine.options',{name:esc(nm)})}" onchange="if(this.value){$('#eg_tm_${t}').value=this.value;}" style="width:150px">
       <option value="">${tx('engine.choose')}</option>${allOpts.map(o=>`<option value="${esc(o)}">${esc(o)}</option>`).join('')}</select>`:''}
     <input id="eg_tm_${t}" aria-label="${tx('engine.model_of',{name:esc(nm)})}" value="${esc((EG.task_models||{})[t]||'')}" placeholder="${tx('engine.follow')}" style="width:180px">
     <button class="ghost" onclick="egSaveTask(${jsAttr(t)})">${tx('engine.save')}</button></div></div>`).join('')
  +`</div>`;
 const KL={OPENAI_API_KEY:'OpenAI',ANTHROPIC_API_KEY:'Anthropic',ZHIPU_API_KEY:tx('engine.zhipu'),DEEPSEEK_API_KEY:'DeepSeek',MOONSHOT_API_KEY:'Moonshot/Kimi',DASHSCOPE_API_KEY:tx('engine.dashscope')};
 $('#eg_keys').innerHTML=`<h3 style="margin:0 0 8px">API Keys <span class="muted" style="font-weight:400;font-size:12px">${tx('engine.keys_note')}</span></h3>`
  +'<table><tr><th>Provider</th><th>'+tx('engine.col.now')+'</th><th>'+tx('engine.col.new')+'</th><th>'+tx('engine.col.ops')+'</th></tr>'
  +Object.entries(KL).map(([v,l])=>`<tr><td>${esc(l)} <span class="muted" style="font-size:12px">${esc(v)}</span></td>
    <td>${EG.keys[v]?`<code>${esc(EG.keys[v])}</code>`:'<span class="muted">'+tx('engine.not_set')+'</span>'}</td>
    ${EG.locked_keys?.includes(v)?'<td colspan="2" class="muted">'+tx('engine.by_deploy')+'</td>':`
    <td><input id="eg_k_${esc(v)}" type="password" placeholder="${tx('engine.paste')}" style="width:240px"></td>
    <td><button class="ghost" onclick="egSaveKey(${jsAttr(v)})">${tx('engine.save')}</button>${EG.keys[v]?` <button class="ghost" style="color:#b91c1c" onclick="egClearKey(${jsAttr(v)})">${tx('engine.clear')}</button>`:''}</td>`}</tr>`).join('')+'</table>';}
async function egPost(body){const d=await J('/api/engine/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return null;}EG=d;return d;}
async function egSwitch(r){if(await egPost({driver:r})){toast(tx('engine.switched')+r,true);await egLoad();}}
// ── OpenAI 兼容端点：本仓自带驱动的完整配置(端点/Key/模型/超时/额度)──
function egRenderLLM(){
 const L=EG.llm||{}, P=EG.llm_presets||[];
 const lock=new Set(L.env_locked||[]);
 const lk=f=>lock.has(f)?' disabled title="'+tx('engine.env_title')+'"':'';
 $('#eg_llm').innerHTML=`<h3 style="margin:0 0 4px">${tx('engine.compat')}
   <span class="tag ${L.ready?'ok':'warn'}">${L.ready?tx('engine.ready'):tx('engine.not_ready')}</span></h3>
  <div class="muted" style="font-size:14px;margin-bottom:10px">
   ${tx('engine.compat_note1')}</div>${L.key_unused_reason?`<div class="eg-warn" role="alert">${esc(L.key_unused_reason)}</div>`:''}
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
   <span class="muted" style="font-size:14px">${tx('engine.presets')}</span>
   ${P.map(p=>`<button class="ghost eg-preset" onclick="egPreset(${jsAttr(p.base)})"${lk('base')}>${esc(({zhipu:tx('engine.p.zhipu'),dashscope:tx('engine.p.dashscope'),local:tx('engine.p.local')})[p.id]||p.name)}</button>`).join('')}</div>
  <div class="eg-fields">
   <label for="eg_l_base">${tx('engine.base')}</label>
   <div><input id="eg_l_base" value="${esc(L.base||'')}"${lk('base')}
     placeholder="https://…/v1" aria-describedby="eg_base_hint">
    <div id="eg_base_hint" class="muted">${tx('engine.base_hint')}</div></div>
   <label for="eg_l_key">API Key</label>
   <input id="eg_l_key" type="password"${lk('key')}
     placeholder="${L.key_set?tx('engine.key_saved',{k:esc(L.key||'')}):tx('engine.key_hint')}">
   <label for="eg_l_model">${tx('engine.model')}</label>
   <div>
    <div class="eg-options">
     <select id="eg_l_pick" aria-label="${tx('engine.available')}" onchange="egPickModel()"${lk('model')} style="display:none"></select>
     <input id="eg_l_model" value="${esc(L.model||'')}"${lk('model')}
       placeholder="${tx('engine.model_hint')}">
     <button class="ghost" onclick="egFetchModels(this)">${tx('engine.fetch')}</button>
    </div>
    <div class="muted">${tx('engine.no_list')}</div>
    <div class="muted" id="eg_l_ms" role="status"></div>
   </div>
   <label for="eg_l_timeout">${tx('engine.timeout')}</label>
   <div class="eg-options"><span><input id="eg_l_timeout" value="${esc(L.timeout||'')}"${lk('timeout')}
     placeholder="180" aria-label="${tx('engine.timeout_s')}">${tx('engine.seconds')}</span>
     <span class="muted">${tx('engine.timeout_note')}</span></div>
   <label for="eg_l_max">${tx('engine.max')}</label>
   <div class="eg-options"><span><input id="eg_l_max" value="${esc(L.max_tokens||'')}"${lk('max_tokens')}
     placeholder="16384" aria-label="${tx('engine.max_t')}"> tokens</span>
     <span class="muted">${tx('engine.max_note')}</span></div>
  </div>
  <div class="eg-actions">
   <button class="ghost" onclick="egLLMTest(this)">${tx('engine.test')}</button>
   <button onclick="egLLMSave(this)">${tx('engine.save_enable')}</button>
   ${L.ready?'<button class="ghost" style="color:#b91c1c" onclick="egLLMClear(this)">'+tx('engine.clear_cfg')+'</button>':''}</div>
  <div id="eg_l_out" role="status" class="muted" style="font-size:14px;margin-top:8px"></div>
  ${lock.size?`<div class="muted" style="font-size:14px;margin-top:6px">${tx('engine.locked',{x:esc([...lock].join(tx('metric.sep')))})}</div>`:''}`;}
function egPreset(base){const el=$('#eg_l_base'); if(el&&!el.disabled){el.value=base; el.focus();}}
function egLLMBody(){return {base:($('#eg_l_base')||{}).value||'', key:($('#eg_l_key')||{}).value||'',
  model:($('#eg_l_model')||{}).value||'', timeout:($('#eg_l_timeout')||{}).value||'',
  max_tokens:($('#eg_l_max')||{}).value||''};}
async function egFetchModels(btn){
 const o=$('#eg_l_ms'); btn.disabled=true; o.textContent=tx('engine.fetching');
 const b=egLLMBody();
 const r=await J('/api/engine/llm/models',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({base:b.base,key:b.key})}).catch(e=>({error:''+e}));
 btn.disabled=false;
 if(r.error||!r.models||!r.models.length){o.textContent=tx('engine.no_models')+(r.error||tx('engine.type_name'));return;}
 const cur=($('#eg_l_model')||{}).value||'';
 const sel=$('#eg_l_pick');
 sel.innerHTML='<option value="">'+tx('engine.pick')+'</option>'
   +r.models.map(m=>`<option value="${esc(m)}" ${m===cur?'selected':''}>${esc(m)}</option>`).join('')
   +(cur&&!r.models.includes(cur)?`<option value="${esc(cur)}" selected>${esc(cur)}${tx('engine.custom')}</option>`:'');
 sel.style.display='';                                  // 拉到了才显示下拉，免得空框误导
 o.textContent=tx('engine.got',{n:r.count});}
function egPickModel(){const sel=$('#eg_l_pick'), inp=$('#eg_l_model');
 if(sel&&inp&&sel.value){inp.value=sel.value;}}
async function egLLMTest(btn){
 const o=$('#eg_l_out'); btn.disabled=true; o.innerHTML='<span class="muted">'+tx('engine.testing')+'</span>';
 const r=await J('/api/engine/llm/test',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(egLLMBody())}).catch(e=>({ok:false,error:''+e}));
 btn.disabled=false;
 if(!r.ok){o.innerHTML=`<span style="color:#b91c1c">${tx('engine.failed')}${esc(r.error||r.warn||tx('engine.no_body'))}</span>`
   +(r.detail?`<div class="muted" style="margin-top:3px">${esc(r.detail)}</div>`:'');return;}
 const u=r.usage||{};
 o.innerHTML=`<span style="color:#16a34a">${tx('engine.ok_ms',{ms:r.ms,reply:esc(r.reply)})}`
  +(u.completion_tokens?tx('engine.used',{n:u.completion_tokens}):'')
  +(r.warn?`<div style="color:#b45309;margin-top:3px">${esc(r.warn)}</div>`:'')
  +((EG.llm&&EG.llm.ready)?'':'<div style="color:#b45309;margin-top:3px">'+tx('engine.enable_hint')+'</div>');}
async function egUpdateLLM(btn,llm){
 btn.disabled=true;
 try{
   const result=await egPost({llm});
   if(result)await egLoad();
   return result;
 }finally{btn.disabled=false;}}
async function egLLMSave(btn){
 const settings=egLLMBody();
 if(!settings.key.trim())delete settings.key;
 for(const field of EG?.llm?.env_locked||[])delete settings[field];
 const r=await egUpdateLLM(btn,settings);
 if(!r)return;
 const ready=!!r.llm?.ready;
 toast(ready?(r.switched_from?tx('engine.saved_from',{x:r.switched_from}):tx('engine.saved'))
          :tx('engine.saved_partial'), ready);}
async function egLLMClear(btn){
 if(await egUpdateLLM(btn,{base:'',key:'',model:'',timeout:'',max_tokens:''}))
   toast(tx('engine.cleared'),true);}

async function egSaveModel(r){const m=($('#eg_m_'+r)&&$('#eg_m_'+r).value.trim())||'';
 const body=r==='claude-code'?{claude_model:m}:r==='hermes'?{hermes_model:m,hermes_provider:($('#eg_hp')&&$('#eg_hp').value)||''}:{};
 if(await egPost(body)){toast(tx('engine.model_saved'),true);egLoad();}}
async function egSaveKey(v){const el=$('#eg_k_'+v);const val=(el&&el.value.trim())||'';if(!val){toast(tx('engine.paste_first'),false);return;}
 if(await egPost({keys:{[v]:val}})){toast(tx('engine.key_ok'),true);egLoad();}}
async function egClearKey(v){if(await egPost({keys:{[v]:''}})){toast(tx('engine.key_cleared'),true);egLoad();}}
async function egSaveTask(t){const v=($('#eg_tm_'+t)&&$('#eg_tm_'+t).value.trim())||'';
 if(await egPost({task_models:{[t]:v}})){toast(v?tx('engine.task_saved',{v}):tx('engine.task_reset'),true);egLoad();}}
async function egTest(r,btn){const out=$('#eg_t_'+r);out.textContent=tx('engine.testing_long');btn.disabled=true;
 const d=await J('/api/engine/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({driver:r})}).catch(e=>({ok:false,reply:''+e}));
 btn.disabled=false;
 out.innerHTML=d.ok?`<span style="color:#16a34a">${tx('engine.t_ok',{s:d.seconds})}${esc((d.reply||'').slice(0,40))}</span>`
  :`<span style="color:#b91c1c">${tx('engine.t_bad')}${d.seconds||''}s · ${esc((d.reply||d.error||'').slice(0,120))}</span>`;}
// 切换语言:用已有配置重画,没保存的输入保留
function egRefreshLang(){
 const typed=[...document.querySelectorAll('#p_enginecfg input')].map(x=>[x.id,x.value]);
 if(!EG||EG.error)return egLoad();
 egDraw();
 for(const [id,value] of typed){const box=document.getElementById(id);if(box)box.value=value;}
}
