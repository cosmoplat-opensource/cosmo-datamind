/* Build streams must end with a confirmed result; transport EOF is never success. */
function bcTerminal(message) { const e = new Error(message); e.terminal = true; return e; }

/* 构建作业由服务端持有(DR-101/103)。作业号记在本机,连接断开或刷新页面后凭它接着看。 */
const BC_JOB_KEY = 'bc_job';
let BC_JOB = '';
function bcJobRemember(job) { try { localStorage.setItem(BC_JOB_KEY, JSON.stringify(job)); } catch (_) {} }
function bcJobForget() { BC_JOB = ''; try { localStorage.setItem(BC_JOB_KEY, ''); } catch (_) {} }
function bcJobSaved() {
  try { const j = JSON.parse(localStorage.getItem(BC_JOB_KEY) || 'null'); return j && /^bj_[0-9a-f]{10}$/.test(j.id || '') ? j : null; }
  catch (_) { return null; }
}
function bcJobFetch(url, options) { return fetch(url, window.appRequestOptions ? appRequestOptions(url, options) : options); }
/* 从第 after 条事件起跟随服务端作业,直到给出 done(返回它)或以失败结束(抛出 terminal 错误)。
   网络错误不是 terminal:作业仍在服务端,调用方保留作业号以便之后接续。 */
async function bcFollowJob(id, onEvent, after = 0) {
  for (;;) {
    const r = await bcJobFetch(`/api/build/jobs/${id}?after=${after}&wait=20`, {});
    if (r.status === 404) throw bcTerminal(tx('build.st.gone'));
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    for (const ev of d.events || []) {
      if (ev.type === 'done') {
        if (typeof ev.graph_key !== 'string' || !ev.graph_key) throw bcTerminal(tx('build.st.no_key'));
        return ev;
      }
      if (ev.type === 'error') throw bcTerminal(ev.error || tx('build.st.failed'));
      onEvent(ev);
    }
    after = d.next;
    if (d.state !== 'running') throw bcTerminal(d.error || tx('build.st.unfinished'));
    onEvent({type:'tick', elapsed:d.elapsed || 0});
  }
}
async function bcCancelJob() {
  if (!BC_JOB) return;
  try {
    const r = await bcJobFetch(`/api/build/jobs/${BC_JOB}/cancel`, {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    toast(r.ok ? tx('build.st.cancel_ok') : tx('build.st.cancel_no'), r.ok);
  } catch (_) { toast(tx('build.st.cancel_err'), false); }
}
async function bcReadBuildStream(response, onEvent, idleMs = 120000) {
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    throw new Error(`HTTP ${response.status}${detail && detail.error ? ': ' + String(detail.error).slice(0, 500) : ''}`);
  }
  if (!response.body || !/text\/event-stream/i.test(response.headers.get('Content-Type') || '')) {
    throw new Error(tx('build.st.no_stream'));
  }
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = '', timer;
  const frame = text => {
    const data = text.split(/\r?\n/).filter(line => line.startsWith('data:'))
      .map(line => line.slice(5).replace(/^ /, '')).join('\n');
    if (!data) return null; // SSE comments/heartbeats contain no JSON payload.
    let event;
    try { event = JSON.parse(data); } catch (_) { throw new Error(tx('build.st.bad_event')); }
    if (!event || typeof event !== 'object') throw new Error(tx('build.st.bad_event'));
    if (event.type === 'error') throw bcTerminal(event.error || tx('build.st.failed')); // the build itself ended: do not retry or follow
    if (event.type === 'done') {
      if (typeof event.graph_key !== 'string' || !event.graph_key) throw new Error(tx('build.st.no_key'));
      return event;
    }
    onEvent(event);
    return null;
  };
  try {
    while (true) {
      const part = await Promise.race([reader.read(), new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(tx('build.st.idle'))), idleMs);
      })]);
      clearTimeout(timer);
      buffer += part.done ? decoder.decode() : decoder.decode(part.value, {stream:true});
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const text = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        if (text.length > 1048576) throw new Error(tx('build.st.too_big'));
        const done = frame(text);
        if (done) return done;
      }
      if (buffer.length > 1048576) throw new Error(tx('build.st.too_big'));
      if (part.done) throw new Error(tx('build.st.cut'));
    }
  } finally {
    clearTimeout(timer);
    // Stop reading after a terminal event or a malformed stream; do not retain a locked reader.
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
const BC_IC={true:'<span class="ic" style="color:#22c55e">✓</span>',false:'<span class="ic" style="color:#e0563f">✕</span>'};
let BC_BUSY=false;
/* opts(可选，供分轮构建调用):{q, tables, name}。给了 q 就不读、不清空输入框;
   成功返回 done 事件，失败或未执行返回 null——调用方据此决定是否继续下一轮。 */
let bcScopeVersion=0, bcScopeTimer=null;
function bcResetScope(){
 ++bcScopeVersion;
 clearTimeout(bcScopeTimer);
 $('#bc_tables').value='';
 $('#bc_actions').checked=false;
 $('#bc_scope').open=false;
 $('#bc_selection').textContent='';
 bcScopeShown='';
}
// 与服务端 build_inputs._LIMIT 同一套限定句式。此前用「只/范围」等单字触发,普通诉求每停顿一次就发一次核对请求。
const BC_LIMIT=/(?:仅|只)(?:能|允许|限于|限)?(?:使用|选用|选择|包含|保留|基于|从|用|对|建模|建|取|涉及|考虑)|(?:仅限|只限|范围限定|范围限制|范围限)(?:于|在|为)?|(?:限定|限于)(?:在|为)?(?:以下|下列|这些)?|(?:使用|基于|选择|选用|从|对)(?:以下|下列|这|下面)(?=(?:[0-9一二两三四五六七八九十]{1,4}张)?表)|\b(?:only\s+(?:use|include)|use\s+only|limited\s+to)\b/i;
let bcScopeShown='';   // 上一次已核对并显示结果的输入;内容没变就不重复请求
function bcScopeLimited(q){
 const m=BC_LIMIT.exec(q);
 // 限定词后面要有可能是表名的内容(标识符或中文名),刚打出「只用」两个字时不请求
 return !!m&&/[A-Za-z_\u4e00-\u9fff]/.test(q.slice(m.index+m[0].length));
}
function bcScopeChanged(){
 const input=bcScopeInput($('#bc_q').value.trim());
 if(input&&JSON.stringify(input)===bcScopeShown)return;
 const version=++bcScopeVersion;
 clearTimeout(bcScopeTimer);
 bcScopeShown='';
 $('#bc_selection').textContent='';
 if(input)bcScopeTimer=setTimeout(()=>bcScopePreview(version,input),300);
}
function bcScopeInput(q){
 const raw=$('#bc_tables').value.trim();
 if(!raw&&!bcScopeLimited(q))return null;
 return {q,source:BC.src,tables:raw.split(/[、,，\n]+/).map(t=>t.trim()).filter(Boolean)};
}
// 返回 null 表示这次核对已过期(输入或数据源变了);否则 {tables} 或 {error}。
async function bcScopePreview(version,input){
 const out=$('#bc_selection');
 const data=await J('/api/build/scope',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(input)})
   .catch(()=>({error:tx('build.st.scope_err')}));
 if(version!==bcScopeVersion||BC.src!==input.source)return null;
 const error=data?.error||(!Array.isArray(data?.tables)?tx('build.st.no_scope'):'');
 out.dataset.error=String(!!error);
 // 写了限定词却没认出任何表时,构建会按全部表进行:明说出来,不留一行空白让人以为已限定。
 out.textContent=error||(data.tables.length?tx('build.st.scope',{n:data.tables.length,t:data.tables.join(tx('build.sep'))})
   :Number.isInteger(data.available)?tx('build.st.all_n',{n:data.available}):tx('build.st.all'));
 bcScopeShown=error?'':JSON.stringify(input);
 return error?{error}:{tables:data.tables};
}
async function bcInquire(opts){
 opts=opts&&typeof opts==='object'&&!(opts instanceof Event)?opts:{};
 if(BC_BUSY)return null;
 if(BC.contextLoading){toast(tx('build.st.ctx_wait'));return null;}
 if(BC.contextError){toast(tx('build.st.ctx_bad'));return null;}
 const auto=!!opts.q;
 // 按计划逐轮构建期间，两轮之间 BC_BUSY 会短暂为 false；手动发送不能插进计划中间
 if(!auto&&window.bcPlanRunning&&bcPlanRunning()){toast(tx('build.st.plan_busy'));return null;}
 const q=(opts.q||$('#bc_q').value).trim();if(!q){toast(tx('build.st.need_q'));return null;}
 const cqs=$('#bc_cq').value.split(/\n+/).map(x=>x.trim()).filter(Boolean);
 const references=window.bcRefsPayload?bcRefsPayload():{version:1,industry:{id:$('#bc_ref_industry').value,mode:$('#bc_ref_industry_mode').value},ontology_standard:{id:$('#bc_ref_standard').value,mode:$('#bc_ref_standard_mode').value}};
 const request={q,source:BC.src,name:auto?(opts.name||''):$('#bc_name').value,skills:[...BC.skills],cqs,references,base_graph:BC.base||''};
 const workload=Array.isArray(opts.workload)?opts.workload:($('#bc_workload')?.value||'').split(/\n+/).map(x=>x.trim()).filter(Boolean);
 if(workload.length)request.workload=workload;
 if(Array.isArray(opts.tables)&&opts.tables.length)request.tables=opts.tables;
 const input=auto?null:bcScopeInput(q);
 if(input){
  const version=++bcScopeVersion;
  clearTimeout(bcScopeTimer);
  const scope=await bcScopePreview(version,input);
  if(!scope||BC_BUSY||version!==bcScopeVersion||q!==$('#bc_q').value.trim()||BC.base!==request.base_graph)return null;
  // 核对不通过时不发起构建,并把原因直接告诉用户(此前按回车后毫无反应)
  if(scope.error){toast(scope.error,false);return null;}
  if(scope.tables.length)request.tables=scope.tables;
 }
 if($('#bc_actions').checked)request.include_actions=true;
 BC_BUSY=true;$('#bc_send').disabled=true;$('#bc_send').textContent=tx('build.building');if(!auto)$('#bc_q').value='';
 if(!BC.welcomed||$('#bc_log').querySelector('.bc-welcome'))$('#bc_log').innerHTML='';
 const ui=bcTraceStart(q,BC.base?BC.baseName:'',window.bcRefsText?bcRefsText(references):'—');
 const {trace}=ui;
 const controller=new AbortController();let headerTimer=setTimeout(()=>controller.abort(),120000);
 try{
  const response=await bcJobFetch('/api/build/inquire',{method:'POST',headers:{'Content-Type':'application/json','Accept':'text/event-stream'},signal:controller.signal,body:JSON.stringify(request)});
  clearTimeout(headerTimer);headerTimer=null;
  const jobId=response.ok?(response.headers.get('X-Build-Job')||''):'';
  if(jobId){BC_JOB=jobId;bcJobRemember({id:jobId,q,base:BC.base?BC.baseName:'',src:BC.src,ts:Date.now()});ui.cancellable(true);}
  let done;
  try{done=await bcReadBuildStream(response,ui.on);}
  catch(e){
   // 连接断了但构建在服务端继续:改为按作业号接续,而不是报失败
   if(!jobId||e.terminal)throw e;
   const after=ui.seen();                             // 先记下已收到的服务端事件数,下面这条提示是本地的,不计入
   ui.on({type:'status',text:tx('build.st.again')});
   done=await bcFollowJob(jobId,ui.on,after);
  }
  if(!request.base_graph&&$('#bc_name').value===request.name)$('#bc_name').value='';
  if(!auto&&!$('#bc_q').value)bcResetScope();
  bcJobForget();
  return bcSettle(ui,q,done);
 }catch(e){
  const error=e&&e.name==='AbortError'?tx('build.st.timeout'):String(e&&e.message||e);
  const pending=BC_JOB&&!(e&&e.terminal);            // 作业仍可能在服务端执行:留着作业号,刷新页面可接续
  if(!pending)bcJobForget();
  ui.fail(error,pending?tx('build.st.pending'):tx('build.st.kept'));
  if(!auto&&!$('#bc_q').value.trim())$('#bc_q').value=q;
  bcBuilt();
  return null;
 }finally{
  clearTimeout(headerTimer);bcFinishTrace(ui);
 }
}
function bcFinishTrace(ui){
 ui.cancellable(false);
 BC_BUSY=false;
 $('#bc_send').disabled=false;
 ui.log.setAttribute('aria-busy','false');
 bcHintSync();
}
/* 构建过程的显示:一条用户诉求 + 步骤、状态、过程输出。bcInquire 与 bcResume 共用。 */
function bcTraceStart(q,baseName,refsText,resumed){
 const log=$('#bc_log');log.setAttribute('aria-busy','true');
 log.insertAdjacentHTML('beforeend',`<div class="bc-user">${esc(q)}</div>`);
 const trace=document.createElement('div');trace.className='bc-trace';
 trace.innerHTML=(baseName?`<div style="margin:0 0 7px;padding:5px 9px;border-left:3px solid var(--acc);background:#f2f7ff;border-radius:0 5px 5px 0;font-size:12px;color:#24406e">${tx('build.st.into',{s:esc(baseName)})}</div>`:'')
  +`<div style="margin:0 0 7px;font-size:12px;color:var(--sub)">${resumed?tx('build.st.resumed'):tx('build.st.refs',{s:esc(refsText||'—')})}</div>`
  +'<details class="bc-proc bc-stepbox" open><summary><span class="ar">▶</span>'+tx('build.st.steps')+' <span class="muted sn"></span></summary><div class="bc-steps"></div></details><div class="bc-status" role="status" aria-live="polite"><span class="bc-spin"></span> '+tx('build.st.start')+'</div>'
  +'<details class="bc-proc" style="display:none"><summary><span class="ar">▶</span>'+tx('build.st.log')+' <span class="muted pn">'+tx('build.st.lines0')+'</span></summary><div class="bc-proclog"></div></details>';
 log.appendChild(trace);log.scrollTop=1e9;
 const stepsEl=trace.querySelector('.bc-steps'),statusEl=trace.querySelector('.bc-status'),
       procEl=trace.querySelector('.bc-proc'),procLog=trace.querySelector('.bc-proclog'),procN=trace.querySelector('.pn'),
       stepBox=trace.querySelector('.bc-stepbox'),stepN=trace.querySelector('.sn');
 const steps=[];let status='',elapsed=0,nlog=0;
 const draw=()=>{stepsEl.innerHTML=steps.map(s=>`<div class="st">${BC_IC[!!s.ok]}<span class="tx">${esc(s.info||s.step)}</span><span class="tm">${esc(s.ts||'')}</span></div>`).join('');
  statusEl.style.display=status?'flex':'none';
  statusEl.innerHTML=status?`<span class="bc-spin"></span> ${esc(status)}${elapsed?`<span class="el">${tx('build.st.used',{n:esc(Math.round(elapsed))})}</span>`:''}`:'';
  log.scrollTop=1e9;};
 const pushLog=(ev)=>{nlog++;procEl.style.display='block';procN.textContent=tx('build.st.lines',{n:nlog});
  const raw=String(ev.text||'').startsWith('│');
  procLog.insertAdjacentHTML('beforeend',`<div class="${raw?'raw':''}"><span class="lt">${esc(ev.ts||'')}</span>${esc(ev.text||'')}</div>`);
  // Keep long sessions responsive while retaining the most recent process output.
  if(procLog.children.length>1000)procLog.firstElementChild.remove();
  if(procEl.open)procLog.scrollTop=1e9;};
 let seen=0,cancelEl=null;
 const on=ev=>{
  if(ev.type!=='tick')seen++;
  if(ev.type==='step'){steps.push(ev);status='';elapsed=0;draw();}
  else if(ev.type==='status'){status=ev.text;elapsed=0;draw();}
  else if(ev.type==='log')pushLog(ev);
  else if(ev.type==='tick'){elapsed=ev.elapsed||0;draw();}
 };
 return {trace,log,on,seen:()=>seen,
  cancellable(show){
   if(show&&!cancelEl){cancelEl=document.createElement('button');cancelEl.className='bc-cancel';cancelEl.textContent=tx('build.st.cancel');
    cancelEl.style.cssText='margin:6px 0 0;font-size:12px;padding:3px 10px;border:1px solid var(--line);border-radius:4px;background:#fff;color:var(--sub);cursor:pointer';
    cancelEl.onclick=bcCancelJob;trace.appendChild(cancelEl);}
   if(cancelEl)cancelEl.style.display=show?'':'none';},
  // 完成后收起过程,结果直接可见;失败时保持展开,便于看停在哪一步
  finish(){status='';draw();const bad=steps.filter(s=>!s.ok).length;
   stepN.textContent=tx(bad?'build.st.steps_bad':'build.st.steps_n',{n:steps.length,bad});stepBox.open=false;
   if(nlog)procN.textContent=tx('build.st.lines_kept',{n:nlog});},
  fail(error,hint){status='';draw();
   trace.insertAdjacentHTML('beforeend',`<div class="bc-failure" role="alert">${esc(error)}<div>${esc(hint)}</div></div>`);}};
}
function bcSettle(ui,q,done){
 ui.finish();
 bcRenderResult(ui.log,done);
 if(!BC_CONV)BC_CONV={id:'b'+Math.random().toString(36).slice(2,9),title:'',turns:[],ts:0};
 BC_CONV.turns.push({q,done});if(!BC_CONV.title)BC_CONV.title=q.slice(0,40);BC_CONV.ts=Date.now();bcSaveConv();
 BC.turns=BC_CONV.turns.length;$('#bc_conv_n').textContent=tx('build.turn',{n:BC.turns});
 loaded.graph=0;bcBuilt();ui.log.scrollTop=1e9;
 ui.trace.scrollIntoView?.({block:'start',behavior:'smooth'});
 return done;
}
/* 进入构建页时调用:本机记着一个没看完的作业就接着看——仍在运行则跟到结束,已结束则给出结果或失败原因。 */
async function bcResume(){
 const job=bcJobSaved();
 if(!job||BC_BUSY)return null;
 if(job.src&&window.BC&&BC.src&&job.src!==BC.src)return null;      // 另一个数据来源下发起的作业,不在这里接续
 BC_BUSY=true;BC_JOB=job.id;$('#bc_send').disabled=true;$('#bc_send').textContent=tx('build.building');
 if($('#bc_log').querySelector('.bc-welcome'))$('#bc_log').innerHTML='';
 const q=String(job.q||tx('build.st.last'));
 const ui=bcTraceStart(q,job.base||'','',true);ui.cancellable(true);
 try{
  const done=await bcFollowJob(job.id,ui.on,0);
  bcJobForget();
  return bcSettle(ui,q,done);
 }catch(e){
  const pending=!(e&&e.terminal);
  if(!pending)bcJobForget();
  ui.fail(String(e&&e.message||e),pending?tx('build.st.offline'):tx('build.st.look'));
  bcBuilt();
  return null;
 }finally{
  bcFinishTrace(ui);
 }
}
