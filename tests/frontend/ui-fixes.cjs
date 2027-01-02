'use strict';
// 界面修复的可执行行为测试:在 node:vm + 最小 DOM 替身里运行 ui/modules 下的真实代码。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const read = rel => fs.readFileSync(path.join(root, rel), 'utf8');
const flush = () => new Promise(r => setImmediate(r));   // 等未被 await 的异步链(如 qeLoad 里的 qePoll)跑完
const escHtml = x => String(x ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

class El {
  constructor(id) { this.id = id; this.innerHTML = ''; this.textContent = ''; this.value = ''; this.disabled = false; this.hidden = false;
    this.dataset = {}; this.style = {}; this.focused = 0; this.children = []; }
  querySelector() { return null; } querySelectorAll() { return []; } focus() { this.focused++; }
  setAttribute(k, v) { this[k] = v; } removeAttribute(k) { delete this[k]; } appendChild(c) { this.children.push(c); return c; }
}
// 公共夹具:$ 按选择器惰性建元素;J 按 URL 前缀取预置应答(函数则调用);定时器只登记不自动触发。
function fixture(files, extra = {}) {
  const els = new Map(), state = {toasts: [], fetched: [], timers: [], replies: {}};
  const $ = sel => { if (!els.has(sel)) els.set(sel, new El(sel)); return els.get(sel); };
  const J = async (url, opts) => {
    state.fetched.push(url);
    const key = Object.keys(state.replies).filter(k => url.startsWith(k)).sort((a, b) => b.length - a.length)[0];
    const r = key === undefined ? {} : state.replies[key];
    const v = typeof r === 'function' ? r(url, opts) : r;
    if (v instanceof Error) throw v;
    return v;
  };
  const ctx = vm.createContext({console, $, J, state, esc: escHtml, toast: (m, ok) => state.toasts.push([m, ok]),
    setTimeout: (fn, ms) => { state.timers.push({fn, ms}); return state.timers.length; }, clearTimeout: id => { if (state.timers[id - 1]) state.timers[id - 1].cleared = true; },
    appSourceId: () => 'demo', URLSearchParams, ...extra});
  ctx.window = ctx.window || ctx;
  for (const f of ['ui/modules/i18n.js', ...files]) vm.runInContext(read(f), ctx, {filename: f});   // 界面文字词典(DR-207),缺省中文
  const live = () => state.timers.filter(t => !t.cleared && !t.fired);
  const fire = async () => { const t = live()[0]; assert.ok(t, '没有待触发的定时器'); t.fired = true; await t.fn(); };
  return {ctx, $, state, live, fire, run: code => vm.runInContext(code, ctx)};
}

const HOME_PAGE = {document: {querySelectorAll: () => []}, dqAllConv: () => [], mStatus: m => m.status || 'heuristic', dqHistoryTime: () => '12-31', jsAttr: v => escHtml(JSON.stringify(v))};
const HOME_REPLIES = {'/api/ont/runtimes': {current_ready: true}, '/api/ont/review': {graph: 'g', counts: {pending: 3, obj_candidate: 0}},
  '/api/metrics': {atomic: [{status: 'candidate'}, {status: 'heuristic'}, {status: 'certified'}]}, '/api/actions': {pending: 2},
  '/api/quality': {levels: {error: 0}}, '/api/qa/health': {total: 0, feedback: {open: 0}}, '/api/overview': {error: '总览暂不可用'}};
const homeWith = async (replies, graphs = ['g']) => {
  const f = fixture(['ui/modules/home.js'], {...HOME_PAGE, APP_DATA: {context: {graphs, graph_names: {g: '订单 <本体>'}}}});
  Object.assign(f.state.replies, HOME_REPLIES, replies);
  await f.ctx.home(); await flush();
  return f;
};

const cases = {
  async home_lists_only_pending_work_and_links_to_the_page_that_handles_it() {
    const f = await homeWith({}), todo = f.$('#home_todo').innerHTML;
    assert.match(todo, /href="#review">3 条关系待评审/); assert.match(todo, /href="#metrics">1 个指标待核验/); assert.match(todo, /href="#actioncenter">2 个动作待审批/);
    assert.equal(todo.match(/<li>/g).length, 3);                          // 数量为 0 的不列
    assert.equal(f.$('#home_scope').textContent, '当前本体：订单 <本体>');     // 作为文本写入,不当 HTML
    assert.match(f.$('#kpis').innerHTML, /总览暂不可用/);
  },
  async home_says_which_part_failed_instead_of_reporting_nothing_to_do() {
    const f = await homeWith({'/api/ont/review': new Error('x'), '/api/metrics': {error: '坏了'}, '/api/actions': {pending: 0}});
    const todo = f.$('#home_todo').innerHTML;
    assert.match(todo, /本体评审、指标中心 读取失败/); assert.doesNotMatch(todo, /没有待处理的事项/);
    const calm = await homeWith({'/api/ont/review': {graph: 'g', counts: {pending: 0}}, '/api/metrics': {}, '/api/actions': {pending: 0}});
    assert.match(calm.$('#home_todo').innerHTML, /没有待处理的事项/);
  },
  async home_without_an_ontology_or_model_points_to_the_first_steps() {
    const f = await homeWith({'/api/ont/runtimes': {current_ready: false}}, []), todo = f.$('#home_todo').innerHTML;
    assert.match(todo, /href="#enginecfg"/); assert.match(todo, /href="#build"/); assert.doesNotMatch(todo, /待评审/);
  },
  async home_ignores_replies_that_arrive_after_a_newer_visit() {
    const f = fixture(['ui/modules/home.js'], {...HOME_PAGE, APP_DATA: {context: {graphs: ['g']}}});
    Object.assign(f.state.replies, HOME_REPLIES);
    let release; f.state.replies['/api/actions'] = () => new Promise(r => { release = r; });
    const first = f.ctx.home(); await flush();
    f.state.replies['/api/actions'] = {pending: 0};
    await f.ctx.home(); await flush();
    release({pending: 9}); await first; await flush();
    assert.doesNotMatch(f.$('#home_todo').innerHTML, /9 个动作/);
  },
  async agent_studio_duplicate_creates_independent_unsaved_draft() {
    const orig = {
      id: 'agent_orig01', name: '销售助手', description: '跟进线索', graph: 'g2',
      tools: ['search_concept', 'check_sql'],
      knowledge: {docs: ['policy.md'], ontology: false},
      guardrails: {actions: 'off', sql_check: false, certified_only: true},
      instructions: '先给结论', created: '2026-01-01 00:00:00', updated: '2026-01-02 00:00:00',
    };
    const opts = {
      graphs: [{id: 'g1', name: 'G1'}, {id: 'g2', name: 'G2'}],
      docs: ['policy.md', 'extra.md'],
      tools: [
        {name: 'search_concept', cn: '检索概念', kind: 'read', default: true},
        {name: 'check_sql', cn: '检查 SQL', kind: 'read', default: true},
        {name: 'invoke_action', cn: '发起动作', kind: 'write', default: false},
      ],
    };
    const requests = [];
    const plain = v => JSON.parse(JSON.stringify(v));
    let saveReply = null;
    let resolveOrigHarness = null;
    const savedCopy = {
      id: 'agent_copy02', name: '销售助手（副本）', description: '实时修改说明', graph: 'g2',
      tools: ['search_concept', 'check_sql'], knowledge: {docs: ['policy.md'], ontology: false},
      guardrails: {actions: 'off', sql_check: false, certified_only: true}, instructions: '实时修改要求',
    };
    const f = fixture(['ui/modules/agent-studio.js'], {
      jsAttr: s => JSON.stringify(String(s)),
      location: {href: ''},
      document: {
        querySelector: s => (s === 'input[name=as_act]:checked' ? {value: f.run('AS_STATE.cur.guardrails.actions')} : f.$(s)),
        querySelectorAll: s => {
          const cur = f.run('AS_STATE.cur');
          if (s === 'input[name=as_tool]:checked') return cur.tools.map(v => ({value: v}));
          if (s === 'input[name=as_doc]:checked') return cur.knowledge.docs.map(v => ({value: v}));
          return [];
        },
      },
    });
    const syncDom = () => {
      const cur = f.run('AS_STATE.cur');
      f.$('#as_name').value = cur.name;
      f.$('#as_desc').value = cur.description;
      f.$('#as_graph').value = cur.graph;
      f.$('#as_kont').checked = cur.knowledge.ontology;
      f.$('#as_sql').checked = cur.guardrails.sql_check;
      f.$('#as_instr').value = cur.instructions;
    };
    const assertDupButton = (html, exportLabel, dupLabel) => {
      const dupMatch = html.match(/<button\b[^>]*onclick="asDuplicate\(\)"[^>]*>([^<]+)<\/button>/);
      const expPos = html.indexOf(`>${exportLabel}</button>`);
      assert.ok(dupMatch && expPos >= 0, 'Duplicate and Export buttons should be rendered');
      assert.ok(dupMatch[0].includes('type="button"') && dupMatch[0].includes('class="ghost"'));
      assert.equal(dupMatch[1], dupLabel);
      assert.ok(dupMatch.index > expPos, 'Duplicate should sit beside Export package');
    };
    f.state.replies['/api/studio/agents/agent_orig01/harness'] = () => new Promise(r => { resolveOrigHarness = r; });
    f.state.replies['/api/studio/agents/agent_copy02/harness'] = {claude_command: 'claude mcp add copy', mcp_min_version: '1.0.0', prompt: 'P2', mcp_config: {}};
    f.state.replies['/api/studio/agents'] = (url, reqOpts) => {
      requests.push({url, method: (reqOpts && reqOpts.method) || 'GET', body: reqOpts && reqOpts.body ? JSON.parse(reqOpts.body) : null});
      if (reqOpts && reqOpts.method === 'POST') return saveReply || {ok: true, agent: savedCopy};
      return {agents: saveReply && saveReply.ok ? [savedCopy, orig] : [orig], options: opts};
    };

    // 1. Saved agent shows Duplicate beside Export in zh and en while harness request is still pending
    await f.ctx.asInit();
    assert.ok(resolveOrigHarness, 'original harness request should be in flight');
    assertDupButton(f.$('#as_form').innerHTML, '导出包', '复制');
    f.$('#as_hits').innerHTML = '<div>stale hit</div>';
    f.$('#as_run_out').innerHTML = '<div>stale run</div>';
    f.ctx.I18N.set('en');
    syncDom();
    f.ctx.asRefreshLang();
    assertDupButton(f.$('#as_form').innerHTML, 'Export package', 'Duplicate');

    // 2. Live DOM edits are captured into the unsaved duplicate draft; no POST is sent
    syncDom();
    f.$('#as_desc').value = '实时修改说明';
    f.$('#as_instr').value = '实时修改要求';
    const beforeCount = requests.length;
    f.ctx.asDuplicate();
    assert.equal(requests.length, beforeCount);

    // 3. Stale harness response resolving after Duplicate must not restore Claude Code commands or mutate AS_STATE.harness
    resolveOrigHarness({claude_command: 'claude mcp add orig', mcp_min_version: '1.0.0', prompt: 'P', mcp_config: {}});
    await flush();
    assert.equal(f.run('AS_STATE.harness'), null);
    assert.ok(!f.$('#as_harness').innerHTML.includes('claude mcp add orig'));
    assert.equal(f.$('#as_try').style.display, 'none');
    assert.equal(f.$('#as_hits').innerHTML, '');
    assert.equal(f.$('#as_run_out').innerHTML, '');
    assert.ok(!f.$('#as_form').innerHTML.includes('asDuplicate()'));
    assert.ok(!f.$('#as_form').innerHTML.includes('asExport()'));
    assert.ok(!f.$('#as_form').innerHTML.includes('asDelete()'));

    // 4. Draft preserves editable config (including false booleans and live edits) and excludes server metadata
    const draft = f.run('AS_STATE.cur');
    assert.equal(draft.id, '');
    assert.equal(draft.name, '销售助手（副本）');
    assert.equal(draft.description, '实时修改说明');
    assert.equal(draft.instructions, '实时修改要求');
    assert.equal(draft.graph, 'g2');
    assert.deepEqual(plain(draft.tools), ['search_concept', 'check_sql']);
    assert.deepEqual(plain(draft.knowledge), {docs: ['policy.md'], ontology: false});
    assert.deepEqual(plain(draft.guardrails), {actions: 'off', sql_check: false});
    assert.equal('created' in draft, false);
    assert.equal('updated' in draft, false);
    assert.equal('certified_only' in draft.guardrails, false);

    // 5. Mutating draft does not mutate original agent
    draft.tools.push('invoke_action');
    draft.knowledge.docs.push('extra.md');
    draft.guardrails.actions = 'propose';
    const stored = f.run('AS_STATE.agents[0]');
    assert.equal(stored.description, '跟进线索');
    assert.equal(stored.instructions, '先给结论');
    assert.deepEqual(plain(stored.tools), ['search_concept', 'check_sql']);
    assert.deepEqual(plain(stored.knowledge.docs), ['policy.md']);
    assert.equal(stored.guardrails.actions, 'off');

    // 6. Save (failed attempt + retry) omits id every time and posts all preserved fields
    draft.tools = ['search_concept', 'check_sql'];
    draft.knowledge.docs = ['policy.md'];
    draft.guardrails.actions = 'off';
    syncDom();
    saveReply = {error: 'busy'};
    await f.ctx.asSave();
    assert.equal(f.run('AS_STATE.cur.id'), '');
    assert.equal(f.run('AS_STATE.cur.name'), '销售助手（副本）');
    saveReply = {ok: true, agent: savedCopy};
    await f.ctx.asSave();
    await flush();
    const posts = requests.filter(r => r.method === 'POST');
    assert.equal(posts.length, 2);
    for (const p of posts) {
      assert.equal(p.url, '/api/studio/agents');
      assert.equal('id' in p.body, false);
      assert.equal(p.body.name, '销售助手（副本）');
      assert.equal(p.body.description, '实时修改说明');
      assert.equal(p.body.instructions, '实时修改要求');
      assert.equal(p.body.graph, 'g2');
      assert.deepEqual(p.body.tools, ['search_concept', 'check_sql']);
      assert.deepEqual(p.body.knowledge, {docs: ['policy.md'], ontology: false});
      assert.deepEqual(p.body.guardrails, {actions: 'off', sql_check: false});
    }
    assert.equal(f.run('AS_STATE.cur.id'), 'agent_copy02');
    assert.ok(f.$('#as_form').innerHTML.includes('asDuplicate()'));
    assert.ok(f.$('#as_harness').innerHTML.includes('claude mcp add copy'));
    assert.equal(f.$('#as_try').style.display, '');

    // 7. Long and Unicode name truncation stays within 60 code points without splitting surrogate pairs
    assert.equal(f.ctx.asCopyName('销售助手'), '销售助手（副本）');
    assert.equal(f.ctx.asCopyName('a'.repeat(56)), 'a'.repeat(56) + '（副本）');
    assert.equal(f.ctx.asCopyName('a'.repeat(60)), 'a'.repeat(56) + '（副本）');
    const emojiCopy = f.ctx.asCopyName('🤖'.repeat(60));
    assert.equal(emojiCopy, '🤖'.repeat(56) + '（副本）');
    assert.equal(Array.from(emojiCopy).length, 60);
    assert.doesNotMatch(emojiCopy, /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/);

    // 8. Export and New Agent remain intact
    f.ctx.asExport();
    assert.equal(f.ctx.location.href, '/api/studio/agents/agent_copy02/export');
    f.ctx.asNew();
    assert.equal(f.run('AS_STATE.cur.id'), '');
    assert.equal(f.run('AS_STATE.cur.name'), '');
    assert.equal(f.$('#as_try').style.display, 'none');
  },
  async action_log_csv_escapes_formula_prefixes() {
    let blob;
    const f = fixture(['ui/modules/action-log.js'], {
      Blob, AC_LOG: [{operator: '=1+1', approver: 'Alice', approve_comment: 'a,"b"', outcome: {writeback: 'not_written'}}],
      document: {createElement: () => ({click() {}})},
      URL: {createObjectURL(b) { blob = b; return 'blob:test'; }, revokeObjectURL() {}},
    });
    f.ctx.acLogCsv();
    assert.equal((await blob.text()).split('\n')[1], '"","","","not_written","\'=1+1","","Alice","a,""b""","",""');
    for (const prefix of '=+-@＝＋－＠') {
      const value = '\ufeff \t\r\n\u3000' + prefix + '1';
      assert.equal(f.ctx.acLogCsvCell(value), '"\'' + value + '"');
    }
    assert.equal(f.ctx.acLogCsvCell('  Alice@example.com'), '"  Alice@example.com"');
  },

  // ── 问数评测状态机 ──
  evaluation_reports_the_share_for_each_question_type() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const run = (correct, scope) => ({D: {runs: [{correct, scope_match: scope, sql: 'x', value: 1}]}});
    const html = f.ctx.qeByType([{type: 'rank', arms: run(true, true)}, {type: 'rank', arms: run(true, false)}, {type: 'total', arms: run(true, true)}, {arms: run(false, true)}], ['D']);
    assert.ok(html.indexOf('总量') < html.indexOf('排名') && html.indexOf('排名') < html.indexOf('其他'));
    assert.match(html, /排名 <small class="muted">2<\/small>.*?50%/s); assert.match(html, /总量.*?100%/s);
    assert.equal(f.ctx.qeByType([{type: 'rank', arms: {}}], ['D']), '');             // 只有一类时不单列
  },
  async viewing_the_unfinished_attempt_keeps_progress_polling() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    let done = 3;
    f.state.replies['/api/eval/results'] = {items: []};
    f.state.replies['/api/eval/status'] = () => ({running: true, incomplete: true, done: done++, total: 10, progress: '第 1 轮'});
    await f.ctx.qeLoad(); await flush();
    assert.equal(f.live().length, 1); assert.equal(f.$('#qe_run').disabled, true);
    await f.ctx.qeAttempt();                                   // 评测进行中查看未完成记录
    assert.equal(f.$('#qe_attempt').dataset.open, 'true'); assert.equal(f.$('#qe_attempt').textContent, '返回上次完整结果');
    await f.fire();                                            // 下一次轮询必须照常更新并续约
    assert.match(f.$('#qe_status').textContent, /运行中 · 4\/10/);
    assert.equal(f.live().length, 1);
    assert.equal(f.$('#qe_attempt').textContent, '返回上次完整结果');   // 轮询不把文字改回去
    f.state.replies['/api/eval/status'] = {running: false, incomplete: false, progress: '完成', started: '10:00'};
    await f.fire();                                            // 评测结束:按钮可用、视图回到完整结果
    assert.equal(f.$('#qe_run').disabled, false); assert.equal(f.live().length, 0);
    assert.equal(f.$('#qe_attempt').dataset.open, ''); assert.equal(f.$('#qe_attempt').hidden, true);
  },
  async starting_a_run_resets_the_attempt_toggle() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    f.state.replies['/api/eval/results'] = {items: []};
    f.state.replies['/api/eval/status'] = {running: false, incomplete: true, progress: '已中断'};
    await f.ctx.qeLoad(); await flush();
    await f.ctx.qeAttempt();
    assert.equal(f.$('#qe_attempt').dataset.open, 'true');
    f.state.replies['/api/eval/run'] = {ok: true};
    f.state.replies['/api/eval/status'] = {running: true, incomplete: true, done: 0, total: 5, progress: '开始'};
    await f.ctx.qeRun(); await flush();
    assert.equal(f.$('#qe_attempt').dataset.open, ''); assert.equal(f.$('#qe_attempt').textContent, '查看未完成的评测');
    const before = f.state.fetched.length;
    await f.ctx.qeAttempt();                                   // 此时点击应当是「查看」,而不是走「返回」分支重载页面
    assert.deepEqual(f.state.fetched.slice(before), ['/api/eval/results?attempt=incomplete']);
    assert.equal(f.$('#qe_attempt').textContent, '返回上次完整结果');
    await f.ctx.qeAttempt();                                   // 再点一次才是返回
    assert.equal(f.$('#qe_attempt').dataset.open, ''); assert.equal(f.$('#qe_attempt').textContent, '查看未完成的评测');
  },
  async a_stale_attempt_reply_is_dropped_after_the_page_reloads() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    let release;
    f.state.replies['/api/eval/status'] = {running: false, incomplete: true};
    f.state.replies['/api/eval/results?attempt=incomplete'] = () => new Promise(r => { release = r; });
    f.state.replies['/api/eval/results'] = {items: []};
    await f.ctx.qeLoad(); await flush();
    const pending = f.ctx.qeAttempt();
    await f.ctx.qeLoad(); await flush();
    release({items: []}); await pending;
    assert.equal(f.$('#qe_attempt').dataset.open, '');
  },
  async a_failed_status_read_retries_with_backoff_and_recovers() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    f.state.replies['/api/eval/results'] = {items: []};
    f.state.replies['/api/eval/status'] = () => new Error('offline');
    await f.ctx.qeLoad(); await flush();
    assert.match(f.$('#qe_status').textContent, /无法读取评测状态，4 秒后自动重试/);
    assert.equal(f.live()[0].ms, 4000);
    await f.fire(); assert.equal(f.live()[0].ms, 8000);
    await f.fire(); await f.fire(); await f.fire();
    assert.equal(f.live()[0].ms, 30000);                       // 封顶
    f.state.replies['/api/eval/status'] = {running: false, ready: true, progress: ''};
    await f.fire();
    assert.equal(f.$('#qe_run').disabled, false); assert.equal(f.live().length, 0);
    f.state.replies['/api/eval/status'] = {running: false, ready: false};
    await f.ctx.qePoll();                                       // 没有模型:默认切到本地规则,可以运行
    assert.equal(f.$('#qe_groups').value, 'L'); assert.equal(f.$('#qe_run').disabled, false);
    f.$('#qe_groups').dataset.chosen = '1'; f.$('#qe_groups').value = 'D'; await f.ctx.qePoll();
    assert.equal(f.$('#qe_groups').value, 'D'); assert.equal(f.$('#qe_run').disabled, true); assert.match(f.$('#qe_status').textContent, /没有可用模型/);
  },
  async a_rejected_run_reports_the_reason() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    f.state.replies['/api/eval/run'] = {error: '评测正在进行', code: 'busy'};
    await f.ctx.qeRun(); await flush();
    assert.deepEqual(f.state.toasts, [['评测正在进行', false]]); assert.equal(f.$('#qe_run').disabled, false);
  },

  async a_wrong_model_id_can_be_corrected_and_retried_and_a_busy_reply_follows_the_running_job() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    f.state.replies['/api/eval/run'] = {error: '请检查模型标识', code: 'evaluation_unavailable'};
    await f.ctx.qeRun(); await flush();
    assert.equal(f.$('#qe_run').disabled, false); assert.match(f.$('#qe_status').textContent, /模型标识/);
    f.state.replies['/api/eval/run'] = {error: '评测已在运行', job: {running: true}};
    f.state.replies['/api/eval/status'] = {running: true, done: 1, total: 6, progress: '第 1 轮'};
    await f.ctx.qeRun(); await flush();
    assert.equal(f.$('#qe_run').disabled, true); assert.match(f.$('#qe_status').textContent, /运行中 · 1\/6/);
    assert.equal(f.live().length, 1);
  },
  completed_results_with_a_few_unrun_attempts_are_scored_without_them() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const ok = {state: 'done', sql: 'SELECT 1', exec: true, correct: true};
    const lost = {state: 'not_run', err: '超时'};
    const item = (a) => ({q: 'q', arms: {A: {runs: a}, B: {runs: [ok, ok]}, C: {runs: [ok, ok]}}});
    f.ctx.qeRender({repeats: 2, items: [item([ok, lost]), item([ok, ok])], summary: {arms: {}}});
    const kpis = f.$('#qe_kpis').innerHTML;
    assert.doesNotMatch(kpis, /未计分/); assert.match(kpis, /100\.0%/); assert.match(kpis, /1 次未生成 SQL，不计分/);
    assert.match(f.$('#qe_body').innerHTML, /未执行 1\/2/);
    f.ctx.qeRender({repeats: 2, incomplete: true, items: [item([ok, lost])], summary: {arms: {}}});
    assert.match(f.$('#qe_kpis').innerHTML, /未计分/);
  },
  questions_without_data_are_scored_by_refusal() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const no = {sql: '', refused: true, err: '没有年龄', exec: false, correct: true};
    const made = {sql: 'SELECT 35', exec: true, value: 35, correct: false};
    const over = {sql: '', refused: true, err: '看不懂', exec: false, correct: false};
    const ok = {sql: 'SELECT 1', exec: true, correct: true, scope_match: true};
    const items = [{id: 'N', q: '平均年龄', refuse: true, why: '没有年龄', arms: {A: {runs: [no]}, B: {...made, runs: [made]}, C: {runs: [no]}}},
      {id: 'Q', q: '订单数', gold: 1, arms: {A: {runs: [ok]}, B: {runs: [ok]}, C: {...over, runs: [over]}}}];
    f.ctx.qeRender({items, summary: {healthy: true, arms: {A: {wrong_rate: 0, over_refusal: 0, refusal_hit: 1, unanswerable: 1}, B: {}, C: {}}}});
    const body = f.$('#qe_body').innerHTML, kpis = f.$('#qe_kpis').innerHTML;
    assert.match(body, /应拒答/); assert.match(body, /正确拒答/); assert.match(body, /缺少数据仍给出结果/); assert.match(body, />拒答</);
    assert.doesNotMatch(body, /未执行/);
    assert.match(kpis, />2\/2</); assert.match(kpis, /答错<\/dt><dd>0\.0%.*能答却拒答<\/dt><dd>0\.0%.*应拒答时拒答<\/dt><dd>100\.0%/);
  },
  a_starting_query_is_written_from_the_tables_at_hand() {
    const f = fixture(['ui/modules/query-starters.js']), days = c => ({columns: ['id', c], rows: [{id: 1, [c]: '2026-01-05'}, {id: 2, [c]: null}, {id: 3, [c]: '2026-02-01 08:00'}]});
    assert.match(f.ctx.starterSql([{name: 'a'}, {name: 'visits'}], {a: {columns: ['id'], rows: [{id: 1}]}, visits: days('seen at')}, 'sqlite'),
      /substr\("seen at",1,7\) AS month, count\(\*\) AS n\nFROM "visits"/);
    assert.equal(f.ctx.starterSql([{name: 'we"ird'}], {}, 'sqlite'), 'SELECT * FROM "we""ird" LIMIT 50');
    assert.equal(f.ctx.starterSql([{name: 'visits'}], {visits: days('d')}, 'mysql'), 'SELECT * FROM `visits` LIMIT 50');
    assert.equal(f.ctx.starterSql([], {}, 'sqlite'), '');
  },
  async a_starting_query_never_replaces_what_was_typed() {
    const box = new El('sd_q'), doc = {getElementById: () => box, activeElement: null}, f = fixture(['ui/modules/query-starters.js'], {document: doc});
    f.state.replies['/api/conn/tables'] = {tables: [{name: 'small', rows: 1}, {name: 'big', rows: 9}, {name: 'none', rows: 0}]};
    f.state.replies['/api/conn/preview'] = {columns: ['id'], rows: [{id: 1}]};
    await f.ctx.starterFill('sd_q', 'demo');
    assert.equal(box.value, 'SELECT * FROM "big" LIMIT 50');
    f.state.replies['/api/conn/tables'] = {tables: [{name: 'other', rows: 1}]};
    await f.ctx.starterFill('sd_q', 'conn_a');                                       // 没有改过,随数据源更新
    assert.equal(box.value, 'SELECT * FROM "other" LIMIT 50');
    const typing = f.ctx.starterFill('sd_q', 'demo');
    doc.activeElement = box; await typing; doc.activeElement = null;                 // 刚点进输入框
    assert.equal(box.value, 'SELECT * FROM "other" LIMIT 50');
    const pending = f.ctx.starterFill('sd_q', 'demo');
    box.value = 'SELECT 7';
    await pending; await f.ctx.starterFill('sd_q', 'demo');
    assert.equal(box.value, 'SELECT 7');
  },
  ontology_edits_are_described_in_words() {
    const f = fixture(['ui/modules/claw.js'], {jsAttr: v => escHtml(JSON.stringify(v))});
    assert.equal(f.ctx.clawOp({op: 'set_alias', target: 'obj:orders', params: {aliases: '订单,单据'}}), '设置别名 orders 订单,单据');
    assert.equal(f.ctx.clawOp({op: 'something_new', target: 'a->b'}), 'something_new a → b');
    f.run("CLAW_AUDIT={total:1,unsigned:1,no_reason:0,risky:[],recent:[{op:'remove_object',target:'obj:<x>',by:'(未署名)',source:'chat',ts:'t'}]};clawAuditDraw()");
    const html = f.$('#claw_audit').innerHTML;
    assert.match(html, /删除对象 &lt;x&gt;/); assert.match(html, /1 条没有写修改人/); assert.match(html, />对话</); assert.doesNotMatch(html, /[{]"/);
  },
  evaluation_can_show_only_the_questions_with_problems() {
    const f = fixture(['ui/modules/qa-evaluation.js']), ok = {sql: 'SELECT 1', exec: true, correct: true, scope_match: true};
    const items = [{id: 'Q1', q: '答对的题', gold: 1, arms: {D: ok}}, {id: 'Q2', q: '答错的题', gold: 1, arms: {D: {...ok, correct: false, value: 1234.5678}}},
      {id: 'N1', q: '编造的题', refuse: true, arms: {D: ok}}];
    f.ctx.qeRender({items, arms: {D: {}}, summary: {healthy: true, arms: {D: {}}}});
    assert.match(f.$('#qe_body').innerHTML, /答对的题/); assert.match(f.$('#qe_kpis').innerHTML, />实际问数</);
    f.ctx.qeOnly(true);
    const body = f.$('#qe_body').innerHTML;
    assert.doesNotMatch(body, /答对的题/); assert.match(body, /答错的题/); assert.match(body, /编造的题/); assert.match(body, /1,234\.57/);
  },
  async an_answer_is_added_to_the_question_set_with_its_query() {
    const f = fixture(['ui/modules/qa-evaluation.js']), sent = [];
    f.state.replies['/api/eval/set'] = (url, o) => { sent.push(JSON.parse(o.body)); return {ok: true}; };
    const card = d => ({closest: () => ({_d: d})});
    await f.ctx.qeFromAnswer(card({results: []}), '没有查询');
    assert.equal(sent.length, 0); assert.equal(f.state.toasts[0][1], false);
    await f.ctx.qeFromAnswer(card({results: [{sql: 'SELECT 1'}]}), '订单数');
    assert.deepEqual(sent, [{q: '订单数', gold_sql: 'SELECT 1'}]); assert.equal(f.state.toasts[1][1], true);
  },
  evaluation_pairs_list_the_questions_that_changed() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const ok = {sql: 'SELECT 1', exec: true, correct: true};
    const items = ['Q1', 'Q2', 'Q3', '<4>'].map(id => ({id, q: '题目', arms: {A: ok, B: ok, C: ok}}));
    const pair = {n: 4, diff: 0, lo: -0.5, hi: 0.5, fixed: ['Q1', 'Q2'], broke: ['Q3', '<4>']};
    f.ctx.qeRender({items, summary: {healthy: true, arms: {}, pairs: {'C-A': pair, 'B-A': {...pair, fixed: [], broke: []}}}});
    const body = f.$('#qe_body').innerHTML;
    assert.match(body, /C 对 A　\+0\.0 个百分点 \[-50\.0, \+50\.0\]（4 题） · 变好 2 题（Q1、Q2） · 变坏 2 题（Q3、&lt;4&gt;）/);
    assert.match(body, /B 对 A.*变好 0 题 · 变坏 0 题</);
    assert.match(body, /过半数/); assert.match(body, /<small class="muted">Q1<\/small> 题目/);
    assert.doesNotMatch(body + f.$('#qe_kpis').innerHTML, /不可引用/);
  },
  evaluation_results_unfit_to_quote_say_so_next_to_the_numbers() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const ok = {sql: 'SELECT 1', exec: true, correct: true};
    const items = ['Q1', 'Q2'].map(id => ({id, q: '题目', arms: {A: ok, B: ok, C: ok}}));
    const note = '本次结果不可引用：C 组有 15.0% 的运行未生成 SQL';
    f.ctx.qeRender({items, summary: {healthy: false, note, not_run_share: {A: 0, B: 0, C: 0.15}, arms: {}}});
    assert.equal(f.$('#qe_kpis').innerHTML.match(/本次结果不可引用/g).length, 3); assert.match(f.$('#qe_kpis').innerHTML, /2\/2/);
    assert.match(f.$('#qe_body').innerHTML, /<p role="status"><b>本次结果不可引用：C 组有 15\.0%/);
    assert.doesNotMatch(f.$('#qe_body').innerHTML, /个百分点/);
    f.ctx.qeRender({items, incomplete: true, health: {healthy: false, note}});
    assert.match(f.$('#qe_body').innerHTML, /本轮评测未完成.*C 组有 15\.0%/); assert.match(f.$('#qe_kpis').innerHTML, /未计分/);
  },
  evaluation_records_saved_before_the_health_check_still_open() {
    const f = fixture(['ui/modules/qa-evaluation.js']);
    const ok = {sql: 'SELECT 1', exec: true, correct: true};
    f.ctx.qeRender({ts: '2026-08-13', model: '(引擎缺省)', n: 1, items: [{id: 'Q1', q: '订单总数', gold: 62744.06213099999, arms: {A: ok, B: ok, C: ok}}],
      arms: {A: {}, B: {}, C: {}}});                                                 // 早期记录没有 summary、ledger 和 repeats
    assert.match(f.$('#qe_body').innerHTML, />62,744\.06</); assert.match(f.$('#qe_kpis').innerHTML, />1\/1</);
    const items = [1, 2].map(id => ({id, q: '题目', arms: {A: ok, B: ok, C: ok}}));
    f.ctx.qeRender({items, summary: {arms: {}, pairs: {'C-A': {n: 2, diff: 0.5, lo: 0, hi: 1}}}});
    const body = f.$('#qe_body').innerHTML;
    assert.match(body, /C 对 A　\+50\.0 个百分点 \[\+0\.0, \+100\.0\]（2 题）/);
    assert.doesNotMatch(body + f.$('#qe_kpis').innerHTML, /变好|变坏|不可引用/);
  },

  // ── 问数结果:缺数据兜底、步骤三态、复制、图表释放、完成后的滚动 ──
  results_without_data_are_stored_and_summarised_as_empty() {
    const f = fixture(['ui/modules/qa-result.js', 'ui/modules/qa-history.js']);
    const saved = f.ctx.dqStoredResult({title: '被拦截的查询', sql: 'SELECT 1'});
    assert.deepEqual(JSON.parse(JSON.stringify(saved.data)), {columns: [], rows: [], total_rows: 0});
    assert.equal(f.ctx.dqRowSummary(undefined), '0'); assert.equal(f.ctx.dqRowSummary({rows: null}), '0');
    const full = f.ctx.dqStoredResult({title: 't', data: {columns: ['a'], rows: [{a: 1}, {a: 2}], truncated: true, truncated_cells: 3},
      quality_checks: [{name: 'n', state: 'passed', secret: 'x'}]});
    assert.equal(full.data.total_rows, 2); assert.equal(full.quality_checks[0].secret, undefined);
    assert.equal(f.ctx.dqRowSummary(full.data), '仅返回前 2 行，结果未全部列出 · 查询结果中有 3 个单元格的内容被截短');
    assert.equal(f.ctx.dqRowSummary({rows: [{a: 1}], total_rows: 9}), '9 · 回放仅保留前 1 行');
    assert.deepEqual(JSON.parse(JSON.stringify(f.ctx.dqData({data: {columns: 'x', rows: [1]}}))), {columns: [], rows: [1]});
  },
  steps_without_an_applicable_check_are_neutral_not_failed() {
    const f = fixture(['ui/modules/qa-result.js']);
    const steps = [{step: 'gen_sql', ok: true, info: '[1/1] 月度销售'}, {step: 'data_check', ok: false, info: '[1] 字段质量 · 未检查'},
      {step: 'exec_sql', ok: false, info: '<b>语法错误</b>', ts: '10:01'}, {step: 'clean', ok: false, status: 'skipped'}];
    assert.deepEqual(steps.map(f.ctx.dqStepState), ['ok', 'skipped', 'failed', 'skipped']);
    assert.equal(f.ctx.dqStepState(null), 'failed');
    assert.equal(f.ctx.dqStepState({step: 'data_check', ok: false, info: '2 条规则未通过'}), 'failed');
    assert.equal(f.ctx.dqStepSummary(steps), '执行 4 步 · 成功 1 · 失败 1 · 不适用 2');
    assert.equal(f.ctx.dqStepSummary([steps[0]]), '执行 1 步 · 成功 1'); assert.equal(f.ctx.dqStepSummary(undefined), '执行 0 步 · 成功 0');
    assert.match(f.ctx.dqStepHTML(steps[1]), /class="ck na" title="不适用">–</);
    assert.match(f.ctx.dqStepHTML(steps[0]), /class="ck " title="成功">✓</);
    const failed = f.ctx.dqStepHTML(steps[2]);
    assert.match(failed, /class="ck no" title="失败">✗</); assert.match(failed, /\[10:01\]/); assert.ok(!failed.includes('<b>语法'));
    assert.ok(!f.ctx.dqStepHTML({step: 's', ok: true}).includes(' — '));
    // 追问口径是在等使用者选择,不算失败
    const asking = {step: 'clarify', ok: false, info: '请确认2025年统计口径', status: 'awaiting'};
    assert.equal(f.ctx.dqStepState(asking), 'awaiting');
    assert.equal(f.ctx.dqStepSummary([steps[0], asking]), '执行 2 步 · 成功 1 · 待确认 1');
    assert.match(f.ctx.dqStepHTML(asking), /class="ck na" title="待确认">\?</);
  },
  async metric_source_without_a_column_shows_the_table_only() {
    const f = fixture(['ui/modules/qa-anchor.js']);
    assert.equal(f.ctx.dqMetricSource({table: 't', col: 'c'}), 't.c');
    assert.equal(f.ctx.dqMetricSource({table: 't'}), 't'); assert.equal(f.ctx.dqMetricSource({}), '');
  },
  async copy_sql_preserves_original_text_for_each_result() {
    const statements = [
      "SELECT 'O''Brien' AS name\nWHERE amount < 100",
      'SELECT "price"\nFROM products\nWHERE price < 50',
    ];
    const written = [];

    const f = fixture(['ui/modules/qa-result.js'], {
      navigator: {
        clipboard: {
          writeText: async text => written.push(text),
        },
      },
    });

    const card = {
      _d: {
        results: statements.map(sql => ({sql})),
      },
    };

    const button = {
      closest: selector => {
        assert.equal(selector, '.dq-card');
        return card;
      },
    };

    for (let i = 0; i < statements.length; i++) {
      const html = f.ctx.dqCopySqlButton(i);

      assert.match(html, /<button\b[^>]*type="button"/);
      assert.ok(html.includes(`onclick="dqCopySql(this,${i})"`));
      assert.ok(html.includes(f.ctx.tx('qa.card.copy_sql')));
      assert.equal(await f.ctx.dqCopySql(button, i), true);
    }

    assert.deepEqual(written, statements);
    assert.ok(require('./ui-page.cjs').pageSource().includes('${dqCopySqlButton(i)}'));
  },
  async copy_uses_the_clipboard_api_and_falls_back_on_plain_http() {
    const mk = (navigator, exec) => {
      const made = [], doc = {body: {appendChild: el => made.push(el)}, execCommand: exec,
        createElement: () => ({style: {}, setAttribute() {}, select() { this.selected = true; }, remove() { this.removed = true; }})};
      return {f: fixture(['ui/modules/qa-result.js'], {navigator, document: doc}), made};
    };
    const written = [];
    let a = mk({clipboard: {writeText: async t => written.push(t)}}, () => { throw new Error('不应走到回退'); });
    assert.equal(await a.f.ctx.copyText('结论 A', '洞察'), true);
    assert.deepEqual(written, ['结论 A']); assert.deepEqual(a.f.state.toasts, [['已复制洞察', true]]);
    a = mk({}, cmd => cmd === 'copy');                         // http://内网IP:没有 navigator.clipboard
    assert.equal(await a.f.ctx.copyText('结论 B'), true);
    assert.equal(a.made[0].value, '结论 B'); assert.ok(a.made[0].selected && a.made[0].removed);
    assert.deepEqual(a.f.state.toasts, [['已复制', true]]);
    a = mk({clipboard: {writeText: async () => { throw new Error('denied'); }}}, () => false);
    assert.equal(await a.f.ctx.copyText('x'), false); assert.equal(a.f.state.toasts[0][1], false);
    a = mk({}, () => { throw new Error('unsupported'); });
    assert.equal(await a.f.ctx.copyText('x'), false); assert.ok(a.made[0].removed);
    a = mk({}, () => true);
    assert.equal(await a.f.ctx.copyText(''), false); assert.equal(a.made.length, 0);   // 空内容不谎报成功
  },
  charts_are_disposed_before_their_container_is_cleared() {
    const disposed = [], inst = new Map();
    const node = name => { const n = {name}; inst.set(n, {dispose: () => disposed.push(name)}); return n; };
    const a = node('a'), b = node('b'), plain = {name: 'plain'};
    const rootEl = {querySelectorAll: sel => { assert.equal(sel, '[_echarts_instance_]'); return [a, plain, b]; }};
    const f = fixture(['ui/modules/qa-result.js'], {echarts: {getInstanceByDom: n => inst.get(n)}});
    assert.equal(f.ctx.disposeCharts(rootEl), 2); assert.deepEqual(disposed, ['a', 'b']);
    assert.equal(f.ctx.disposeCharts(null), 0);
    assert.equal(fixture(['ui/modules/qa-result.js']).ctx.disposeCharts(rootEl), 0);   // 图表库未加载时不报错
  },
  a_finished_answer_scrolls_to_its_question_not_to_the_last_chart() {
    const f = fixture(['ui/modules/qa-result.js']);
    const box = top => ({getBoundingClientRect: () => ({top}), classList: {contains: c => c === 'dq-usermsg'}, scrollIntoView() { this.into = true; }});
    const stream = {scrollTop: 900, scrollHeight: 3000, clientHeight: 500, getBoundingClientRect: () => ({top: 100})};
    const question = box(-240), card = {...box(-200), classList: {contains: () => false}, previousElementSibling: question};
    f.ctx.dqScrollToAnswer(stream, card);
    assert.equal(stream.scrollTop, 900 - 240 - 100 - 8); assert.ok(!question.into);
    const lone = {...box(300), classList: {contains: () => false}, previousElementSibling: null};
    const page = {scrollTop: 0, scrollHeight: 400, clientHeight: 400, getBoundingClientRect: () => ({top: 100})};
    f.ctx.dqScrollToAnswer(page, lone);                         // 窄屏:对话区不滚动,交给页面
    assert.ok(lone.into);
    f.ctx.dqScrollToAnswer(null, lone); f.ctx.dqScrollToAnswer(page, null);
  },

  // ── 本体构建:建模范围的预先核对 ──
  async scope_precheck_only_fires_for_a_limiting_phrase_and_not_twice_for_the_same_text() {
    const f = fixture(['ui/modules/build-stream.js'], {BC: {src: 'demo'}});
    const type = q => { f.$('#bc_q').value = q; f.ctx.bcScopeChanged(); };
    for (const q of ['只看销售范围内的问题', '梳理订单范围', '只', '请仅使用', '分析这些表现'])
      { type(q); assert.equal(f.live().length, 0, q); }
    assert.equal(f.state.fetched.length, 0);
    f.state.replies['/api/build/scope'] = {tables: ['emp', 'dept'], available: 3};
    type('请仅使用 emp、dept 两张表');
    assert.equal(f.live().length, 1); assert.equal(f.live()[0].ms, 300);
    await f.fire();
    assert.equal(f.$('#bc_selection').textContent, '本轮 2 张表 · emp、dept'); assert.equal(f.$('#bc_selection').dataset.error, 'false');
    type('请仅使用 emp、dept 两张表');                          // 内容没变:不清空、不重发
    assert.equal(f.live().length, 0); assert.equal(f.state.fetched.length, 1);
    assert.equal(f.$('#bc_selection').textContent, '本轮 2 张表 · emp、dept');
    type('请仅使用 emp、dept 两张表，识别关系');
    assert.equal(f.$('#bc_selection').textContent, ''); assert.equal(f.live().length, 1);
    type('识别关系'); assert.equal(f.live().length, 0);          // 不再限定:撤销待发的核对
    f.$('#bc_tables').value = 'emp, dept\npost';                  // 表单里填了表名时总是核对
    type('识别关系');
    assert.deepEqual(JSON.parse(JSON.stringify(f.ctx.bcScopeInput('识别关系').tables)), ['emp', 'dept', 'post']);
    assert.equal(f.live().length, 1);
    for (const q of ['only use emp', 'limited to emp and dept', '范围限定为 emp', '基于以下3张表：emp']) assert.ok(f.ctx.bcScopeLimited(q), q);
    f.ctx.bcResetScope(); assert.equal(f.live().length, 0);
  },
  async an_unrecognised_scope_says_the_whole_database_will_be_built() {
    const f = fixture(['ui/modules/build-stream.js'], {BC: {src: 'demo'}});
    const input = {q: '只用销售相关的数据', source: 'demo', tables: []};
    f.state.replies['/api/build/scope'] = {tables: [], available: 108};
    assert.deepEqual(JSON.parse(JSON.stringify(await f.ctx.bcScopePreview(f.run('bcScopeVersion'), input))), {tables: []});
    assert.equal(f.$('#bc_selection').textContent, '未识别到表名，将按全部 108 张表构建');
    f.state.replies['/api/build/scope'] = {tables: []};
    await f.ctx.bcScopePreview(f.run('bcScopeVersion'), input);
    assert.equal(f.$('#bc_selection').textContent, '未识别到表名，将按全部表构建');
    f.state.replies['/api/build/scope'] = {error: '当前数据源未找到以下表，请核对名称：post', field: 'tables'};
    assert.deepEqual(JSON.parse(JSON.stringify(await f.ctx.bcScopePreview(f.run('bcScopeVersion'), input))), {error: '当前数据源未找到以下表，请核对名称：post'});
    assert.equal(f.$('#bc_selection').dataset.error, 'true');
    f.state.replies['/api/build/scope'] = {};
    assert.match((await f.ctx.bcScopePreview(f.run('bcScopeVersion'), input)).error, /未取得数据源的表清单/);
    f.state.replies['/api/build/scope'] = () => new Error('offline');
    assert.match((await f.ctx.bcScopePreview(f.run('bcScopeVersion'), input)).error, /暂时无法核对/);
    assert.equal(await f.ctx.bcScopePreview(f.run('bcScopeVersion') - 1, input), null);          // 过期的核对不落到页面
    assert.equal(await f.ctx.bcScopePreview(f.run('bcScopeVersion'), {...input, source: 'other'}), null);
  },
  async a_failed_scope_check_on_send_tells_the_user_and_does_not_build() {
    const f = fixture(['ui/modules/build-stream.js'], {BC: {src: 'demo', skills: new Set(), base: ''},
      fetch: async () => { throw new Error('不应发起构建'); }});
    f.$('#bc_q').value = '请仅使用 emp、post 两张表';
    f.state.replies['/api/build/scope'] = {error: '当前数据源未找到以下表，请核对名称：post'};
    assert.equal(await f.ctx.bcInquire(), null);
    assert.deepEqual(f.state.toasts, [['当前数据源未找到以下表，请核对名称：post', false]]);
    assert.equal(f.$('#bc_q').value, '请仅使用 emp、post 两张表');   // 诉求留在输入框里,改完可再发
    assert.equal(f.run('BC_BUSY'), false);
  },

  // ── 本体图谱的初始视图 ──
  readable_view_keeps_the_hub_and_its_neighbours_whole_and_inside_the_graph() {
    const f = fixture(['ui/modules/graph-render.js']);
    const node = (id, x, y, w = 150) => ({id, x, y, size: [w, 42]});
    const hub = node('hub', 1000, 1000), near = [node('a', 600, 900), node('b', 600, 1000), node('c', 600, 1100), node('far', 1000, 3000)];
    const all = [hub, ...near, node('edge', 3000, 5000), node('origin', 0, 0)];
    const wide = f.ctx.gReadableView(hub, near, all, 1164, 682);
    assert.equal(wide.zoom, 0.85); assert.equal(wide.count, 3);                 // 远处的邻居放不下,不为它缩小
    const half = {w: 1164 / 2 / wide.zoom, h: 682 / 2 / wide.zoom}, inset = 24 / wide.zoom;
    for (const m of [hub, ...near.slice(0, 3)]) {                               // 核心对象组整个落在留白以内
      assert.ok(m.x - 75 >= wide.cx - half.w + inset - 1 && m.x + 75 <= wide.cx + half.w - inset + 1, m.id);
      assert.ok(m.y - 21 >= wide.cy - half.h + inset - 1 && m.y + 21 <= wide.cy + half.h - inset + 1, m.id);
    }
    assert.equal(wide.cut, 0);
    const phone = f.ctx.gReadableView(hub, near, all, 352, 540);                 // 窄屏:0.85 与 0.62 都容不下一个邻居
    assert.ok(phone.zoom < 0.62 && phone.zoom >= 0.5, String(phone.zoom)); assert.ok(phone.count >= 1);
    const tiny = f.ctx.gReadableView(hub, near, all, 200, 200);                  // 再窄也不低于下限:只保核心对象
    assert.equal(tiny.zoom, 0.85); assert.equal(tiny.count, 0);
    const alone = f.ctx.gReadableView(hub, [], [hub], 800, 600);
    assert.deepEqual([alone.zoom, alone.cx, alone.cy, alone.count], [0.85, 1000, 1000, 0]);
    const corner = f.ctx.gReadableView(all[6], [], all, 800, 600);               // 角上的对象:视口收回图内,不显示半屏空白
    assert.ok(corner.cx >= 800 / 2 / 0.85 - 75 - 24 / 0.85 - 81 && corner.cy > 0);
    assert.deepEqual(JSON.parse(JSON.stringify(f.ctx.gNodeBox({x: 10, y: 10}))), {minX: -56, maxX: 76, minY: -11, maxY: 31});
  },
  async graph_view_fits_when_legible_and_a_resize_never_overrides_the_user() {
    const observers = [], calls = [];
    class Graph {
      constructor() { this.handlers = {}; this.zoom = 1; this.fitZoom = 0.7; this.w = 1164; this.h = 682; }
      on(ev, fn) { this.handlers[ev] = fn; } emit(ev) { if (this.handlers[ev]) this.handlers[ev]({}); }
      data(d) { this.nodes = d.nodes.map((n, i) => ({...n, x: 200 + 400 * (i % 3), y: 100 + 90 * i})); } render() {}
      fitView() { calls.push('fit'); this.zoom = this.fitZoom; this.emit('viewportchange'); } getZoom() { return this.zoom; }
      zoomTo(z) { calls.push('zoom ' + z); this.zoom = z; this.emit('viewportchange'); } fitCenter() { calls.push('center'); }
      translate() { calls.push('translate'); this.emit('viewportchange'); } getCanvasByPoint(x, y) { return {x: x * this.zoom, y: y * this.zoom}; }
      getWidth() { return this.w; } getHeight() { return this.h; } changeSize(w, h) { this.w = w; this.h = h; calls.push('size'); }
      getNodes() { return this.nodes.map(n => ({getModel: () => n})); } getEdges() { return []; } get() { return false; }
      findById() { return null; } focusItem() {}
    }
    const f = fixture(['ui/modules/graph-render.js'], {GKIND: {object: {fill: '#fff', stroke: '#00f', text: '#00f'}}, GEST: {gap: {c: '#999', w: 1}},
      document: {createElement: () => ({getContext: () => null})}, G6: {Arrow: {triangle: () => ''}, Graph},
      ResizeObserver: class { constructor(fn) { observers.push(fn); } observe() {} disconnect() {} }});
    const box = f.$('#cv'); Object.assign(box, {offsetWidth: 1164, offsetHeight: 682, clientWidth: 1164, clientHeight: 682, isConnected: true});
    const data = {nodes: ['a', 'b', 'c', 'd'].map(id => ({id, name: id, kind: 'object'})), edges: [{s: 'a', t: 'b', verb: '属于'}, {s: 'c', t: 'b', verb: '属于'}]};
    const graph = f.ctx.g6render('cv', data, 'dagre');
    graph.handlers.afterlayout();
    assert.equal(graph.getZoom(), 0.7); assert.equal(graph.__userView, false);       // 0.7 仍看得清:显示整图,不强行放大
    assert.equal(graph.__focusId, 'b');
    graph.fitZoom = 0.3; graph.handlers.afterlayout();                               // 整图太小:改为可读视图
    assert.equal(graph.getZoom(), 0.85); assert.ok(calls.includes('translate'));
    graph.fitZoom = 2; graph.handlers.afterlayout(); assert.equal(graph.getZoom(), 1);  // 小图不放大到超过原尺寸
    const resize = (w, h) => { box.clientWidth = w; box.clientHeight = h; observers[0](); };
    graph.fitZoom = 0.3; resize(1000, 600);                                          // 用户没动过:随尺寸重新适配
    assert.equal(graph.getZoom(), 0.85); assert.equal(graph.__userView, false);
    graph.zoomTo(1.4);                                                               // 用户自己缩放
    assert.equal(graph.__userView, true);
    calls.length = 0; resize(900, 500);
    assert.deepEqual(calls, ['size']); assert.equal(graph.getZoom(), 1.4);           // 只改画布尺寸,不重置视图
    calls.length = 0; await f.fire(); assert.deepEqual(calls, []);                   // 渲染后补的那次适配同样让位
    graph.__setView('all'); assert.equal(graph.getZoom(), 0.3); assert.equal(graph.__userView, false);
    graph.fitZoom = 0.7; graph.__setView('readable');                                // 按钮「可读」:整图不到可读缩放就聚焦局部
    assert.equal(graph.getZoom(), 0.85); assert.equal(graph.__view, 'readable');
    resize(0, 0); assert.equal(graph.w, 900);                                        // 隐藏状态下不适配
    graph.fitView = () => { throw new Error('destroyed'); }; graph.__setView('all'); // 图已销毁时不抛错
  },

  // ── 评审台:行内操作的主次与勾选后的焦点 ──
  review_rows_demote_delete_and_keep_focus_on_the_toggled_checkbox() {
    const boxes = [];
    const body = new El('#rv_body');
    body.querySelectorAll = sel => {
      assert.equal(sel, 'input[data-rv-pick]');
      return [...body.innerHTML.matchAll(/data-rv-pick="([^"]*)"/g)].map(m => {
        const key = m[1].replace(/&gt;/g, '>').replace(/&amp;/g, '&');
        const box = {dataset: {rvPick: key}, focus() { boxes.push(key); }}; return box; });
    };
    const f = fixture(['ui/modules/review.js'], {RVM: null, rvmOpen() {}});
    f.ctx.jsAttr = x => escHtml(JSON.stringify(x));
    const $ = f.ctx.$; f.ctx.$ = sel => sel === '#rv_body' ? body : $(sel);
    const row = (s, t) => ({s, t, sn: s, tn: t, verb: '引用', status: 'candidate', pending: true, human_review: '', overlap: 25, semantic: '', evidence: {}});
    f.ctx.rvRender({graph: 'g', counts: {pending: 2}, rows: [row('订单', '客户'), row('工单', '订单&产品')], set_aside: []});
    const html = body.innerHTML;
    // 改动词和删除在展开的依据下面,行内只留依据和裁决(DR-256)
    assert.ok(!html.includes('rvDelRel(') && !html.includes('rvVerb('));
    f.ctx.rvToggle('订单->客户');
    const opened = body.innerHTML;
    f.ctx.rvToggle('订单->客户');
    for (const label of ['查看依据', '通过', '否决']) assert.match(html, new RegExp('<button class="ghost"[^>]*>' + label + '</button>'));
    assert.match(opened, /<button class="ghost rv-del" onclick="rvDelRel\([^)]*\)">删除关系<\/button>/);   // 仍是原生按钮、原处理函数
    assert.match(opened, /<button class="ghost rv-quiet" onclick="rvVerb\(/);
    assert.ok(!/style="color:#b91c1c"/.test(html));
    assert.deepEqual(boxes, []);                                 // 普通重绘不抢焦点
    f.ctx.rvPick('工单->订单&产品', true);
    assert.deepEqual(boxes, ['工单->订单&产品']);
    assert.match(body.innerHTML, /已选 1 条/);
    f.ctx.rvPick('订单->客户', true); f.ctx.rvPick('订单->客户', false);
    assert.deepEqual(boxes.slice(1), ['订单->客户', '订单->客户']);
    f.ctx.rvSetFilter('status', 'verified');                     // 行被筛掉后没有可聚焦的勾选框,也不报错
    f.ctx.rvPick('订单->客户', true); assert.equal(boxes.length, 3);
    f.ctx.rvSetFilter('status', ''); assert.equal(boxes.length, 3);
  },

  // ── 机器人任务页:运行期间的刷新不清空用户正在填写的内容 ──
  async a_running_task_refresh_keeps_unsaved_answers_and_backs_off_on_failure() {
    const ctx = vm.createContext({console, URL, URLSearchParams, Response, AbortController, setTimeout, clearTimeout, crypto: require('node:crypto').webcrypto});
    ctx.window = ctx;
    vm.runInContext(read('ui/modules/robotics-task.js'), ctx, {filename: 'robotics-task.js'});
    const session = extra => ({ontology_id: 'ont_a', version_id: 'ver_a', mode: 'real', session_id: 'task_a', revision: 1, status: 'running', messages: [],
      gaps: [{id: 'gap_exposure', kind: 'parameter', field: 'exposureTime', label: '曝光时间'}], candidate: null, tree: null, ...extra});
    const reply = body => new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
    const emitted = [], calls = [];
    let handler = async () => reply(session());
    const c = ctx.RoboticsTask.createController({fetch: async (url, o = {}) => { calls.push({url: String(url), o}); return handler(); },
      requestId: () => 'r', onChange: (st, meta) => emitted.push(meta && meta.refresh ? 'refresh' : st.busy ? 'busy' : 'idle')});
    assert.equal(await c.refresh(), null);                       // 还没有会话:不读
    await c.restore('task_a');
    c.setAnswer('gap_exposure', {value: '155'}); c.setNote('risk', '待核查');
    emitted.length = 0; calls.length = 0;
    let r = await c.refresh();                                   // 版本与状态都没变:不重绘、不动任何状态
    assert.deepEqual(JSON.parse(JSON.stringify(r)), {changed: false, failures: 0}); assert.deepEqual(emitted, []);
    assert.equal(calls[0].url, '/api/robotics/tasks/task_a'); assert.ok(!calls[0].o.method);
    handler = async () => { throw new Error('offline'); };
    r = await c.refresh(); assert.equal(r.failures, 1);
    r = await c.refresh(); assert.equal(r.failures, 2);
    assert.deepEqual(emitted, []);                               // 读取失败:保留上一份会话,不显示成加载失败
    let state = c.snapshot();
    assert.equal(state.session.revision, 1); assert.equal(state.error, null);
    assert.deepEqual(JSON.parse(JSON.stringify(state.answers)), {gap_exposure: {value: '155'}});
    handler = async () => reply(session({session_id: 'other'}));
    r = await c.refresh();                                       // 身份不符同样按失败处理,不替换会话,且不再重试
    assert.equal(r.failures, 3); assert.equal(r.fatal, true);
    const status = (code, body) => async () => new Response(JSON.stringify(body), {status: code, headers: {'Content-Type': 'application/json'}});
    handler = status(404, {error: {code: 'not_found', message: '不存在'}});
    r = await c.refresh(); assert.equal(r.fatal, true); assert.match(r.message, /已不存在/);    // 任务已删除:停止轮询
    handler = status(503, {error: {code: 'busy', message: '忙'}});
    r = await c.refresh(); assert.ok(!r.fatal);                  // 服务端暂时故障仍自动重试
    handler = async () => reply(session({revision: 2, status: 'needs_information'}));
    r = await c.refresh();                                       // 有变化:换会话并通知(带 refresh 标记),填写内容仍在
    assert.deepEqual(JSON.parse(JSON.stringify(r)), {changed: true, failures: 0}); assert.deepEqual(emitted, ['refresh']);
    state = c.snapshot();
    assert.equal(state.session.revision, 2);
    assert.deepEqual(JSON.parse(JSON.stringify(state.answers)), {gap_exposure: {value: '155'}});
    assert.deepEqual(JSON.parse(JSON.stringify(state.noteDrafts)), {risk: '待核查'});
    handler = async () => reply(session({revision: 2, status: 'generated'}));
    assert.equal((await c.refresh()).changed, true);             // 只有状态变化也算变化
    const waits = []; handler = () => new Promise(res => waits.push(res));
    const tick = () => new Promise(res => setImmediate(res));
    const slow = c.refresh(); await tick();
    const saving = c.saveNotes(); await tick();                  // 刷新途中用户提交:迟到的刷新结果作废
    waits[0](reply(session({revision: 9})));
    assert.deepEqual(JSON.parse(JSON.stringify(await slow)), {stale: true});
    assert.equal(await c.refresh(), null);                       // 提交进行中不刷新
    waits[1](reply(session({revision: 3, status: 'generated'}))); await saving;
    assert.equal(c.snapshot().session.revision, 3);
    const late = c.refresh(); await tick(); c.dispose(); waits[2](reply(session({revision: 5})));
    assert.deepEqual(JSON.parse(JSON.stringify(await late)), {stale: true});
    assert.deepEqual([0, 1, 2, 3, 5, 9].map(ctx.RoboticsTask.refreshDelay), [1000, 2000, 4000, 5000, 5000, 5000]);
  },
};

module.exports = {fixture, El, escHtml, read, root};
if (require.main === module) {
  const name = process.argv[2];
  if (!cases[name]) { console.error('unknown case: ' + name); process.exit(2); }
  Promise.resolve(cases[name]()).catch(e => { console.error(e); process.exit(1); });
}
