'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const moduleSource = name => fs.readFileSync(path.join(root, 'ui/modules', name), 'utf8');
const ui = require('./ui-page.cjs').pageSource();

class Element {
  constructor() {
    this.value = ''; this.innerHTML = ''; this.textContent = ''; this.disabled = false;
    this.style = {}; this.dataset = {}; this.children = []; this.options = [];
    this.attributes = {}; this.isConnected = true; this.placeholder = '';
    this.classList = {add() {}, remove() {}, contains() { return false; }};
    this.selectors = new Map();
  }
  querySelector(selector) {
    if (selector === '.bc-welcome') return this.innerHTML.includes('bc-welcome') ? {} : null;
    if (!this.selectors.has(selector)) this.selectors.set(selector, new Element());
    return this.selectors.get(selector);
  }
  querySelectorAll() { return []; }
  insertAdjacentHTML(_where, html) { this.innerHTML += html; }
  appendChild(el) { this.children.push(el); return el; }
  replaceChildren(...children) { this.children = children; this.options = children; }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key]; }
  removeAttribute(key) { delete this.attributes[key]; }
  focus() { this.focused = true; }
}
function fixture() {
  const elements = new Map();
  const $ = selector => { if (!elements.has(selector)) elements.set(selector, new Element()); return elements.get(selector); };
  const state = {rendered: [], messages: [], saved: new Map()};
  const context = {
    console, TextDecoder, TextEncoder, AbortController, ReadableStream, Response, setTimeout, clearTimeout,
    document: {querySelector: $, querySelectorAll: () => [], createElement: () => new Element(), createTextNode: text => ({textContent: text})},
    $, J: async () => ({}), fetch: async () => { throw Error('unexpected fetch'); },
    toast: (msg) => state.messages.push(msg), a11yScan() {}, loaded: {},
    esc: x => String(x ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    localStorage: {getItem: k => state.saved.get(k) ?? null, setItem: (k,v) => state.saved.set(k,v)},
  };
  context.window = context;
  context.jsAttr = x => context.esc(JSON.stringify(x));
  context.bcRefsPayload = () => ({version:1});
  context.bcRefsText = () => '测试参照';
  context.bcRefsApply = x => { state.references = x; };
  const ctx = vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/i18n.js'), 'utf8'), ctx);   // 界面文字词典(DR-207),缺省中文
  const streamPath = path.join(root, 'ui/modules/build-stream.js');
  if (fs.existsSync(streamPath)) vm.runInContext(fs.readFileSync(streamPath, 'utf8'), ctx);
  vm.runInContext(moduleSource('review-page.js'),ctx);
  for (const name of ['build-page.js', 'build-skills.js']) vm.runInContext(moduleSource(name), ctx);
  state.renderResult = ctx.bcRenderResult;
  state.loadBuilt = ctx.bcBuilt;
  ctx.bcRenderResult = (_log, done) => state.rendered.push(done);
  ctx.bcBuilt = () => {}; ctx.bcSyncHeight = () => {};
  $('#bc_q').value = '补充订单与客户关系'; $('#bc_name').value = '测试本体';
  $('#bc_iter_hist').style.display = 'none';
  const run = code => vm.runInContext(code, ctx);
  return {ctx, $, state, run};
}
function stream(text) {
  const bytes = new TextEncoder().encode(text);
  // Split every byte, including UTF-8 characters and CR/LF frame boundaries.
  let offset = 0;
  return new Response(new ReadableStream({pull(controller) {
    if (offset === bytes.length) controller.close(); else controller.enqueue(bytes.slice(offset, ++offset));
  }}), {headers:{'Content-Type':'text/event-stream'}});
}
function streamWithJob(text, jobId) {
  const bytes = new TextEncoder().encode(text); let sent = false;
  return new Response(new ReadableStream({pull(controller) { if (sent) controller.close(); else { sent = true; controller.enqueue(bytes); } }}),
    {headers:{'Content-Type':'text/event-stream', 'X-Build-Job':jobId}});
}
function json(body, status = 200) { return new Response(JSON.stringify(body), {status, headers:{'Content-Type':'application/json'}}); }
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return {promise, resolve}; }

const cases = {
  async semantic_review_escapes_evidence_and_separates_formula_check() {
    const f=fixture(); const html=f.ctx.rvSemanticHTML([{name:'<script>x</script>',kind:'derived',formula:'x * 2',
      target:'semantic:derived:abc',status:'asserted',review_by:'Reviewer',evidence:{formula_verified:false}}]);
    assert.ok(!html.includes('<script>'));
    assert.match(html,/人工确认/); assert.match(html,/公式未执行核验/); assert.match(html,/Reviewer/);
    assert.match(html,/confirm_semantic/); assert.match(html,/&lt;script&gt;/);
  },
  async workload_stays_separate_from_acceptance() {
    const f=fixture(); let body;
    f.$('#bc_workload').value='产量是多少\n\n能耗趋势';
    f.$('#bc_cq').value='哪些工单关联订单';
    f.ctx.fetch=async (_url,opts)=>{body=JSON.parse(opts.body); return stream('data: {"type":"done","graph_key":"built_test"}\n\n');};
    await f.ctx.bcInquire();
    assert.deepEqual(body.workload,['产量是多少','能耗趋势']);
    assert.deepEqual(body.cqs,['哪些工单关联订单']);
    assert.equal(f.$('#bc_send').disabled,false);
    assert.equal(f.$('#bc_log').getAttribute('aria-busy'),'false');
  },
  async upload_failure_is_not_success() {
    const f=fixture(); f.ctx.FormData=class {append(){}};
    f.$('#bc_files').files=[{name:'orders.csv'}]; f.ctx.bcSources=()=>{};
    f.ctx.J=async()=>({saved:[],tables:[{table:'orders.csv',error:'CSV 列名重复'}]});
    await f.ctx.bcUpload();
    assert.match(f.state.messages.at(-1),/失败.*CSV 列名重复/);
    assert.ok(!f.state.messages.at(-1).includes('已上传'));
  },
  async dropped_stream_is_followed_from_the_server_job() {
    const f = fixture(), urls = [];
    f.ctx.fetch = async url => { urls.push(String(url));
      if (String(url) === '/api/build/inquire') return streamWithJob('data: {"type":"step","step":"intake","ok":true,"info":"接收诉求"}\n\n', 'bj_0123456789');
      return json({state:'done', next:3, elapsed:5, events:[{type:'step',step:'critic',ok:true,info:'验收'},{type:'done',graph_key:'built_test',name:'订单'}]}); };
    await f.ctx.bcInquire();
    assert.equal(f.state.rendered.length, 1, 'the build finished on the server; a dropped stream must not be reported as a failure');
    assert.match(urls[1], /\/api\/build\/jobs\/bj_0123456789\?after=1&wait=/);
    assert.ok(!f.$('#bc_log').children[0].innerHTML.includes('bc-failure'));
    assert.equal(f.state.saved.get('bc_job') || '', '');
  },
  async reload_resumes_a_running_build() {
    const f = fixture(), urls = [];
    f.state.saved.set('bc_job', JSON.stringify({id:'bj_0123456789', q:'构建订单本体', src:'demo', ts:1}));
    f.ctx.fetch = async url => { urls.push(String(url));
      return json(urls.length === 1 ? {state:'running', next:1, elapsed:3, events:[{type:'step',step:'intake',ok:true,info:'接收诉求'}]}
                                    : {state:'done', next:2, elapsed:9, events:[{type:'done',graph_key:'built_test',name:'订单'}]}); };
    await f.ctx.bcResume();
    assert.equal(f.state.rendered.length, 1);
    assert.match(urls[0], /bj_0123456789\?after=0/); assert.match(urls[1], /after=1/);
    assert.match(f.$('#bc_log').innerHTML, /构建订单本体/);
    assert.equal(f.state.saved.get('bc_job') || '', ''); assert.equal(f.run('BC_BUSY'), false);
  },
  async reload_reports_an_interrupted_build() {
    const f = fixture();
    f.state.saved.set('bc_job', JSON.stringify({id:'bj_0123456789', q:'构建订单本体', src:'demo', ts:1}));
    f.ctx.fetch = async () => json({state:'interrupted', error:'服务重启,构建中断', next:2, elapsed:4,
      events:[{type:'step',step:'intake',ok:true}, {type:'error',error:'服务重启,构建中断',interrupted:true}]});
    await f.ctx.bcResume();
    assert.equal(f.state.rendered.length, 0);
    assert.match(f.$('#bc_log').children[0].innerHTML, /服务重启/);
    assert.equal(f.$('#bc_log').getAttribute('aria-busy'),'false');
    assert.equal(f.state.saved.get('bc_job') || '', ''); assert.equal(f.$('#bc_send').disabled, false);
  },
  async reload_with_nothing_pending_does_nothing() {
    const f = fixture(); await f.ctx.bcResume();
    assert.equal(f.$('#bc_log').children.length, 0); assert.equal(f.run('BC_BUSY'), false);
  },
  async cancel_asks_the_server_to_stop() {
    const f = fixture(); let call; f.run("BC_JOB='bj_0123456789'");
    f.ctx.fetch = async (url, opts) => { call = {url:String(url), method:opts.method}; return json({cancel_requested:true}, 202); };
    await f.ctx.bcCancelJob();
    assert.equal(call.url, '/api/build/jobs/bj_0123456789/cancel'); assert.equal(call.method, 'POST');
    assert.match(f.state.messages.at(-1), /取消/);
  },
  async truncated_stream() {
    const f = fixture(); f.ctx.fetch = async () => stream('data: {"type":"status","text":"处理中"}\n\n');
    await f.ctx.bcInquire();
    assert.equal(f.state.rendered.length, 0);
    assert.match(f.$('#bc_log').children[0].innerHTML, /未收到完成|中断|未完成/);
    assert.equal(f.$('#bc_q').value, '补充订单与客户关系', 'failed request must preserve the user draft');
    assert.equal(f.run('BC_BUSY'), false); assert.equal(f.$('#bc_send').disabled, false);
  },
  async http_error() {
    const f = fixture(); f.ctx.fetch = async () => new Response(JSON.stringify({error:'构建名额已满'}), {status:429, headers:{'Content-Type':'application/json'}});
    await f.ctx.bcInquire();
    assert.match(f.$('#bc_log').children[0].innerHTML, /429.*构建名额已满|构建名额已满.*429/);
    assert.equal(f.$('#bc_q').value, '补充订单与客户关系');
  },
  async terminal_error() {
    const f = fixture(); f.ctx.fetch = async () => stream('data: {"type":"error","error":"缺少可读表"}\n\n');
    await f.ctx.bcInquire();
    assert.match(f.$('#bc_log').children[0].innerHTML, /缺少可读表/);
    assert.equal(f.$('#bc_q').value, '补充订单与客户关系');
  },
  async success_and_duplicate_submit() {
    const f = fixture(), wait = deferred(); let calls = 0;
    f.ctx.fetch = async () => { calls++; await wait.promise; return stream('data: {"type":"done","graph_key":"built_test","name":"订单"}\n\n'); };
    const first = f.ctx.bcInquire(); await f.ctx.bcInquire();
    assert.equal(calls, 1); assert.equal(f.$('#bc_send').disabled, true);
    f.$('#bc_q').value = '下一轮诉求'; wait.resolve(); await first;
    assert.equal(f.state.rendered.length, 1); assert.equal(f.$('#bc_q').value, '下一轮诉求');
    assert.equal(f.$('#bc_send').disabled, false);
  },
  async crlf_stream() {
    const f = fixture(); f.ctx.fetch = async () => stream(': 心跳\r\ndata: {"type":"status","text":"构建中"}\r\n\r\ndata:{"type":"done",\r\ndata: "graph_key":"built_test","name":"订单"}\r\n\r\n');
    await f.ctx.bcInquire(); assert.equal(f.state.rendered.length, 1);
    assert.equal(f.state.rendered[0].name, '订单');
  },
  async result_html_escaping() {
    const f = fixture(), attack = '<img src=x onerror=alert(1)>';
    const html = f.ctx.bcResultHTML({name:attack, elapsed:attack, stats:{objects:attack}, graph_key:'test'});
    assert.ok(!html.includes(attack), 'API/local history fields must never create HTML nodes');
    assert.ok(html.includes('&lt;img'));
  },
  async iteration_race() {
    const f = fixture(), a = deferred(), b = deferred();
    f.ctx.J = url => url.endsWith('/a') ? a.promise : b.promise;
    const first = f.ctx.bcIterate('a','旧基础本体'), second = f.ctx.bcIterate('b','新基础本体');
    b.resolve({references:{id:'b'}, rounds:[]}); await second;
    a.resolve({references:{id:'a'}, rounds:[]}); await first;
    assert.equal(f.run('BC.base'), 'b'); assert.equal(f.state.references.id, 'b');
    assert.match(f.$('#bc_log').innerHTML, /新基础本体/); assert.ok(!f.$('#bc_log').innerHTML.includes('旧基础本体'));
  },
  async clear_iteration_race() {
    const f = fixture(), wait = deferred(); f.ctx.J = () => wait.promise;
    const pending = f.ctx.bcIterate('a','旧基础本体'); f.ctx.bcIterClear();
    wait.resolve({references:{id:'a'},rounds:[]}); await pending;
    assert.equal(f.run('BC.base'), ''); assert.ok(!f.$('#bc_log').innerHTML.includes('旧基础本体'));
  },
  async busy_iteration_guard() {
    const f = fixture(); f.run("BC.base='a'; BC.baseName='订单'; BC_BUSY=true;");
    f.ctx.bcIterClear(); assert.equal(f.run('BC.base'), 'a');
  },
  async corrupt_history() {
    const f = fixture(); f.state.saved.set('bc_convs','{"bad":"shape"}');
    assert.ok(Array.isArray(f.ctx.bcAllConv())); f.ctx.bcRenderHist();
  },
  async late_reference_catalog() {
    const f = fixture(), wait = deferred();
    f.$('#bc_ref_industry_mode').options = [{value:'reference'}, {value:'constraint'}];
    f.$('#bc_ref_standard_mode').options = [{value:'reference'}, {value:'constraint'}];
    f.ctx.fetch = () => wait.promise;
    vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/build-references.js'),'utf8'), f.ctx);
    f.$('#bc_ref_industry').value = 'chemical'; f.ctx.bcRefsSync();
    wait.resolve(new Response(JSON.stringify({industries:[{id:'none',name:'无'},{id:'chemical',name:'化工'}],ontology_standards:[{id:'bfo_iof',name:'BFO'}]}),{headers:{'Content-Type':'application/json'}}));
    await f.ctx.bcRefsInit(); assert.equal(f.$('#bc_ref_industry').value, 'chemical', 'late catalog response must preserve current user choices');
  },
  async duplicate_preview_ids() {
    const f = fixture(), done = {graph_key:'built_order', name:'订单', stats:{}};
    f.state.renderResult(f.$('#bc_log'),done); f.state.renderResult(f.$('#bc_log'),done);
    const ids = [...f.$('#bc_log').innerHTML.matchAll(/ id="([^"]+)"/g)].map(m=>m[1]);
    assert.equal(new Set(ids).size, ids.length, 'each iteration needs an independent graph container');
  },
  async history_clears_old_base() {
    const f = fixture(); f.run("BC.base='unrelated';BC.baseName='其他本体';");
    f.state.saved.set('bc_convs', JSON.stringify([{id:'history',turns:[{q:'旧问题',done:{graph_key:'built_old'}}]}]));
    f.ctx.bcOpen('history'); assert.equal(f.run('BC.base'), '', 'history must not reuse another conversation’s merge target');
  },
  async failed_context_blocks_build() {
    const f = fixture(); f.ctx.J = async()=>({error:'历史读取失败'}); let calls = 0;
    f.ctx.fetch = async()=>{calls++;return stream('data: {"type":"done","graph_key":"built_bad"}\n\n');};
    await f.ctx.bcIterate('missing','缺失的基础本体'); await f.ctx.bcInquire();
    assert.equal(calls,0, 'failed context must not silently use the previous references');
    f.ctx.bcIterClear(); assert.equal(f.$('#bc_send').disabled,false);
  },
  async stream_guards() {
    const f = fixture();
    await assert.rejects(f.ctx.bcReadBuildStream(stream('data: {bad}\n\n'),()=>{}), /格式无效/);
    await assert.rejects(f.ctx.bcReadBuildStream(stream('data: {"type":"done"}\n\n'),()=>{}), /图谱标识/);
    await assert.rejects(f.ctx.bcReadBuildStream(new Response('{}',{headers:{'Content-Type':'application/json'}}),()=>{}), /事件流/);
    const huge = new Response('data: '+ 'a'.repeat(1048580), {headers:{'Content-Type':'text/event-stream'}});
    await assert.rejects(f.ctx.bcReadBuildStream(huge,()=>{}), /过大/);
    let cancelled = false;
    const stalled = new Response(new ReadableStream({cancel(){cancelled=true;}}),{headers:{'Content-Type':'text/event-stream'}});
    await assert.rejects(f.ctx.bcReadBuildStream(stalled,()=>{},5), /长时间无响应/);
    assert.equal(cancelled,true);
    const completed = new Response(new ReadableStream({start(c){c.enqueue(new TextEncoder().encode('data: {"type":"done","graph_key":"test"}\n\n'));}}),{headers:{'Content-Type':'text/event-stream'}});
    assert.equal((await f.ctx.bcReadBuildStream(completed,()=>{},5)).graph_key,'test');
  },
  async failure_preserves_new_draft() {
    const f=fixture(), wait=deferred(); f.ctx.fetch=()=>wait.promise;
    const running=f.ctx.bcInquire(); f.$('#bc_q').value='下一轮诉求'; wait.resolve(stream('data: {"type":"error","error":"构建失败"}\n\n'));
    await running; assert.equal(f.$('#bc_q').value,'下一轮诉求');
  },
  async built_load_failure() {
    const f=fixture();f.ctx.J=async()=>({error:'服务暂不可用'});await f.state.loadBuilt();
    assert.match(f.$('#bc_built').innerHTML,/服务暂不可用/);assert.match(f.$('#bc_built').innerHTML,/重新加载/);
  },
  async sources_load_failure() {
    const f=fixture();f.ctx.J=async()=>({error:'服务暂不可用'});await f.ctx.bcSources();
    assert.match(f.$('#bc_sources').innerHTML,/服务暂不可用/);assert.match(f.$('#bc_sources').innerHTML,/重新加载/);
  },
  async skills_load_failure() {
    const f=fixture();f.ctx.J=async()=>({error:'服务暂不可用'});await f.ctx.bcSkills();
    assert.match(f.$('#bc_skills').innerHTML,/服务暂不可用/);assert.match(f.$('#bc_skills').innerHTML,/重新加载/);
  },
  async failed_delete_preserves_base() {
    const f=fixture();f.run("BC.base='built_order';BC_DEL_ARM.built_order=1;");f.ctx.J=async()=>({error:'无权限删除'});
    await f.ctx.bcDelBuilt('built_order',new Element());
    assert.equal(f.run('BC.base'),'built_order');assert.ok(f.state.messages.includes('无权限删除'));
  },
  async engine_config_update() {
    const f=fixture(), button=new Element(), calls=[];
    f.run(moduleSource('engine-settings.js'));
    let refreshes=0;
    f.ctx.egLoad=async()=>{refreshes++;};
    f.ctx.J=async(url,options)=>{
      assert.equal(url,'/api/engine/config');
      assert.equal(options.method,'POST');
      assert.equal(button.disabled,true);
      calls.push(JSON.parse(options.body).llm);
      if(calls.length===2)throw new Error('配置未保存');
      return {llm:{ready:calls.length===1}};
    };
    f.$('#eg_l_model').value='local';
    await f.ctx.egLLMSave(button);
    assert.equal(button.disabled,false);
    assert.equal(calls[0].model,'local');
    assert.equal(Object.hasOwn(calls[0],'key'),false);
    assert.equal(f.run('EG.llm.ready'),true);
    await f.ctx.egLLMClear(button);
    assert.equal(button.disabled,false);
    assert.equal(refreshes,1);
    assert.equal(f.run('EG.llm.ready'),true);
    assert.match(f.state.messages.at(-1),/配置未保存/);
    await f.ctx.egLLMClear(button);
    assert.equal(button.disabled,false);
    assert.deepEqual(calls[2],{base:'',key:'',model:'',timeout:'',max_tokens:''});
    assert.equal(f.run('EG.llm.ready'),false);
    assert.equal(refreshes,2);
    f.run("EG.llm.env_locked=['model','base']");
    f.$('#eg_l_key').value='explicit-local-test';
    await f.ctx.egLLMSave(button);
    assert.equal(calls[3].key,'explicit-local-test');
    assert.equal(Object.hasOwn(calls[3],'model'),false);
    assert.equal(Object.hasOwn(calls[3],'base'),false);
  },
  async sampling_reports_incomplete_tables() {
    for (const [extra, expected, stays] of [
      [{incomplete_tables: 2, foreign_keys_unread: ['订单库']}, /2 张没有取全.*基于部分数据.*未能读取「订单库」的外键声明/, true],
      [{incomplete_tables: 0, foreign_keys_unread: []}, /^完成：3 张表 · 9 行$/, false],
    ]) {
      const f=fixture();
      const selected=[];                    // 切换数据源会整页刷新:有提示时不能自动切换,否则提示一闪而过
      f.ctx.setTimeout=fn=>fn(); f.ctx.bcSources=async()=>{}; f.ctx.bcSelectSrc=id=>selected.push(id);
      f.ctx.fetch=async()=>new Response(`data: ${JSON.stringify({type:'done',conn:{id:'c',name:'抽样库'},tables:3,rows:9,failed:[],...extra})}\n\n`);
      vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/build-prep.js'),'utf8'),f.ctx);
      const modal=f.$('#bc_sample_modal'); modal.style.display='flex';
      modal.querySelectorAll=()=>[{value:'conn_e'}];
      await f.ctx.bcSampleGo();
      assert.match(modal.querySelector('.bs-msg').textContent,expected);
      assert.equal(modal.style.display,stays?'flex':'none');
      assert.deepEqual(selected,stays?[]:['c']);
      const use=modal.querySelector('.bs-use');
      assert.equal(use.style.display,stays?'':'none');
      if(!stays)continue;
      f.ctx.bcSampleUse();
      assert.deepEqual(selected,['c']); assert.equal(modal.style.display,'none');
    }
  },
  async build_page_follows_the_language_and_keeps_typed_text() {
    const f=fixture();
    f.ctx.J=async url=>url.endsWith('/sources')?{sources:[{id:'demo',name:'库',ready:true,tables:3}],kinds:[]}:url.endsWith('/built')?{built:[]}:[];
    f.ctx.bcSkills=()=>{};
    f.run("BC._query='从当前数据库识别对象';BC.def={build_query:BC._query}");
    f.$('#bc_q').value='从当前数据库识别对象';
    f.run("I18N.set('en')"); await f.ctx.bcRefreshLang();
    assert.match(f.$('#bc_q').value,/^Find objects/);                 // 没改过的默认诉求换成英文
    f.$('#bc_q').value='我的诉求'; f.$('#bc_cq').value='我的问题';
    f.run("I18N.set('zh')"); await f.ctx.bcRefreshLang();
    assert.equal(f.$('#bc_q').value,'我的诉求'); assert.equal(f.$('#bc_cq').value,'我的问题');
    assert.equal(f.run('BC.def.build_query'),'从当前数据库识别对象');
  },
  async skill_summary_follows_the_language() {
    const f=fixture(), pick=s=>f.run(`skDesc(${JSON.stringify(s)})`);
    assert.equal(pick({desc:'中文',desc_en:'English'}),'中文');
    f.run("I18N.set('en')");
    assert.equal(pick({desc:'中文',desc_en:'English'}),'English'); assert.equal(pick({desc:'中文'}),'中文'); assert.equal(pick({}),'');
  },
  async comparison_accepts_both_comma_styles() {
    const f=fixture(); let body;
    f.ctx.J=async(url,opts)=>{if(opts)body=JSON.parse(opts.body);return {empty:true};};
    f.$('#skc_a').value='one，two'; f.$('#skc_b').value='three, four';
    await f.ctx.skcRun();
    assert.deepEqual(body.skills_a,['one','two']); assert.deepEqual(body.skills_b,['three','four']);
  },
  async round_plan_uses_english_punctuation() {
    const f=fixture();
    vm.runInContext(moduleSource('build-prep.js').replace('const LV =','window.listTextForTest = s => listText(s); const LV ='),f.ctx);
    assert.equal(f.ctx.listTextForTest('fact、org 等'),'fact、org 等');
    f.run("I18N.set('en')");
    assert.equal(f.ctx.listTextForTest('fact、org 等'),'fact, org …'); assert.equal(f.ctx.listTextForTest(null),'');
  },
  async steps_are_folded_when_the_build_finishes() {
    const f=fixture(), parts=new Map(), trace=new Element();
    trace.querySelector=k=>{if(!parts.has(k))parts.set(k,new Element());return parts.get(k);};
    f.ctx.document.createElement=()=>trace;
    parts.set('.bc-stepbox',Object.assign(new Element(),{open:true}));
    let ui=f.ctx.bcTraceStart('诉求','','',false);
    ui.on({type:'step',ok:true,info:'一'}); ui.on({type:'step',ok:false,info:'二'});
    ui.finish();
    assert.equal(parts.get('.bc-stepbox').open,false); assert.match(parts.get('.sn').textContent,/共 2 步，其中 1 步未完成/);
    parts.get('.bc-stepbox').open=true;
    ui=f.ctx.bcTraceStart('诉求','','',false); ui.fail('出错','重试');
    assert.equal(parts.get('.bc-stepbox').open,true);                 // 失败时保持展开
  },
  async engine_empty_registry() {
    const f=fixture();f.ctx.showRuntime=()=>{};f.ctx.pageNotice=()=>{};
    f.ctx.J=async()=>({driver:'hermes',runtimes:[],model_options:{},task_models:{},keys:{},llm:{ready:false}});
    vm.runInContext(moduleSource('engine-settings.js'),f.ctx);
    await f.ctx.egLoad();
    assert.match(f.$('#eg_runtimes').innerHTML,/还没有接入模型.*内置模板/);
    assert.ok(!f.$('#eg_runtimes').innerHTML.includes('仅 OpenAI 兼容端点一种运行时'));
    assert.ok(!f.$('#eg_runtimes').innerHTML.includes('hermes'));          // 没配过的运行时名不显示
  },
  async engine_shows_effective_driver_and_unused_key_reason() {
    const f=fixture();
    f.ctx.J=async()=>({driver:'hermes',effective_driver:'openai',runtimes:['openai'],models:{},model_options:{},task_models:{},keys:{},
      llm:{ready:true,key_unused_reason:'已保存的 API Key 属于端点 <a.example>',env_locked:[]},llm_presets:[]});
    f.ctx.showRuntime=()=>{};f.ctx.pageNotice=()=>{};
    vm.runInContext(moduleSource('engine-settings.js'),f.ctx);
    await f.ctx.egLoad();
    const runtimes=f.$('#eg_runtimes').innerHTML, llm=f.$('#eg_llm').innerHTML;
    assert.match(runtimes,/当前:hermes — 未注册 · 实际调用:openai/);
    assert.match(runtimes,/实际调用<\/span>/);
    assert.match(llm,/role="alert">已保存的 API Key 属于端点 &lt;a\.example&gt;/);
    // 没有原因、实际引擎与当前一致时不多显示
    f.ctx.J=async()=>({driver:'openai',effective_driver:'openai',runtimes:['openai'],models:{},model_options:{},task_models:{},keys:{},
      llm:{ready:true,key_unused_reason:'',env_locked:[]},llm_presets:[]});
    await f.ctx.egLoad();
    assert.ok(!f.$('#eg_runtimes').innerHTML.includes('实际调用'));
    assert.ok(!f.$('#eg_llm').innerHTML.includes('role="alert"'));
  },
};
if (!cases[process.argv[2]]) throw new Error('unknown case');
cases[process.argv[2]]().then(() => console.log(`PASS ${process.argv[2]}`)).catch(error => { console.error(error); process.exitCode = 1; });
