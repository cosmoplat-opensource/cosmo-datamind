'use strict';
// 评审、引擎设置、可视化、元数据覆盖、术语页面(DR-256):英文界面不留中文、切换语言保留输入、起始图不打断操作。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '../..');
const read = name => fs.readFileSync(path.join(root, 'ui/modules', name), 'utf8');
const CJK = /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]/;
const esc = x => String(x ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
function fixture(files, replies = {}, lang = 'en') {
  const els = new Map(), calls = [], notices = [];
  const $ = sel => { if (!els.has(sel)) els.set(sel, {innerHTML: '', textContent: '', value: '', style: {}, dataset: {}, options: [], selectedOptions: [], title: '', hidden: false,
    querySelector: () => null, querySelectorAll: () => [], replaceChildren() { this.innerHTML = ''; }, after(el) { this.next = el; }, focus() {}}); return els.get(sel); };
  const ctx = vm.createContext({console, $, esc, URL, jsAttr: x => esc(JSON.stringify(x)), location: {href: 'http://localhost/?lang=' + lang},
    localStorage: {getItem: () => null, setItem() {}}, setTimeout, toast: m => notices.push(m), cell: String, mk() {}, AX: {axisLabel: {}},
    echarts: {getInstanceByDom: () => null}, APP_DATA: {sources: []}, sourceLabel: s => s.name, appSourceId: () => 'demo', KNM: k => k, graphOptions: () => '',
    document: {activeElement: null, documentElement: {}, querySelectorAll: () => [], createElement: () => ({style: {}}), getElementById: id => $('#' + id)},
    addEventListener() {}, KIND: {}, KCOL: () => '', showRuntime() {}, pageNotice() {}, JL: async () => [{id: 'g', name: 'G', nodes: 2, edges: 1}], graphList: async () => [{id: 'g', name: 'G', nodes: 2, edges: 1}]});
  ctx.J = async (url, options) => { calls.push([url, options]); const key = Object.keys(replies).find(k => url.startsWith(k)); const r = replies[key]; return typeof r === 'function' ? r(url, options) : r || {}; };
  ctx.window = ctx;
  for (const f of ['i18n.js', ...files]) vm.runInContext(read(f), ctx);
  $('#oq_sem'); els.set('#oq_sem', undefined);
  return {ctx, $, calls, notices, run: code => vm.runInContext(code, ctx)};
}
const cases = {
  async empty_alert_page_offers_examples_that_only_fill_the_form() {
    const f = fixture(['metric-watch.js'], {});
    f.run("MW.items=[];MW.metrics=[{id:'m<1>',name:'Output',range:['a','b']}]"); f.ctx.mwDraw();
    const html = f.$('#mw_list').innerHTML; assert.match(html, /Output falls by more than 10% from last month/); assert.doesNotMatch(html, CJK); assert.doesNotMatch(html, /m<1>/);
    f.ctx.mwFill('m<1>'); assert.equal(f.$('#mw_value').value, 10); assert.equal(f.$('#mw_kind').value, 'drop'); assert.equal(f.calls.length, 0);
    f.run('MW.items=[];MW.metrics=[]'); f.ctx.mwDraw(); assert.doesNotMatch(f.$('#mw_list').innerHTML, /Try:/);
  },
  async object_record_opens_in_the_page_and_escapes_data() {
    const f = fixture(['graph-page.js'], {'/api/ont/object/g/o': {name: '<i>', kind: 'object', attrs: [{col: 'a', sources: ['db']}], evidence: {}}, '/api/ont/object/g/x': {error: 'gone'}});
    const opened = [], close = {}; f.ctx.document.body = {append() {}};
    f.ctx.document.createElement = () => { const el = {innerHTML: '', setAttribute() {}, addEventListener() {}, querySelector: () => close, showModal() { opened.push(el); }, close() {}}; return el; };
    await f.ctx.objDetail('g', 'x'); assert.equal(opened.length, 0); assert.deepEqual(f.notices, ['gone']);
    await f.ctx.objDetail('g', 'o'); const html = opened[0].innerHTML;
    assert.match(html, /&lt;i&gt;/); assert.doesNotMatch(html, CJK); assert.match(html, /Attributes \(1\)/); assert.equal(typeof close.onclick, 'function');
  },
  async answer_tools_offer_only_charts_that_fit_and_questions_not_asked_yet() {
    const f = fixture(['answer-tools.js'], {}); f.ctx.dqData = r => r.data;
    const r = (columns, rows, chart) => ({data: {columns, rows}, chart});
    const two = [{m: 'a', n: 1}, {m: 'b', n: 2}];
    assert.deepEqual([...f.ctx.atTypes(r(['m', 'n'], two))], ['line', 'bar', 'pie']);
    assert.deepEqual([...f.ctx.atTypes(r(['m', 'n'], [{m: 'a', n: -1}, {m: 'b', n: 2}]))], ['line', 'bar']);      // 负数不画饼图
    assert.deepEqual([...f.ctx.atTypes(r(['m', 'x_pct'], [{m: 'a', x_pct: 1}, {m: 'b', x_pct: 2}]))], ['line', 'bar']);
    assert.deepEqual([...f.ctx.atTypes(r(['m', 'v_元', 'x_pct'], [{m: 'a', v_元: 1, x_pct: 1}, {m: 'b', v_元: 1, x_pct: 1}]))], []);   // 双轴图不切换
    assert.deepEqual([...f.ctx.atTypes(r(['m', 'n'], [{m: 'a', n: 'x'}, {m: 'b', n: 'y'}]))], []);
    assert.deepEqual([...f.ctx.atTypes(r(['n'], [{n: 1}]))], []);
    const dims = [{id: 'time:month', label: '月份'}, {id: 'col:s', label: '状态'}, {id: 'obj:a', label: '仓库'}, {id: 'obj:a:k', label: '仓库的类型'}, {id: 'obj:b', label: 'dim_x'}];
    const metrics = [{name: '入库量', range: ['a', 'b'], dims}];
    assert.deepEqual([...f.ctx.atNextQuestions(metrics, ['入库量'], '按月统计 入库量', false)], ['入库量最高的前5个仓库', '按状态统计入库量']);
    assert.deepEqual([...f.ctx.atNextQuestions(metrics, ['别的'], '', false)], []);
  },
  async metric_alerts_show_the_threshold_and_the_current_value_separately() {
    const f = fixture(['metric-watch.js'], {});
    f.run("MW.items=[{id:'w1',name:'Sales',kind:'rise',value:10,current:1234.5,before:1000,change:23.45,month:'2026-06',state:'alert',series:[]},{id:'w2',name:'<b>',kind:'below',value:5,state:'unknown',reason:'no_data'}]");
    f.ctx.mwDraw(); const html = f.$('#mw_list').innerHTML;
    assert.match(html, /rises by more than 10%.*1,234\.5.*\+23\.[45]% from last month \(1,000\)/s); assert.match(html, /&lt;b&gt;/); assert.match(html, /no complete month/); assert.doesNotMatch(html, CJK);
    const why = f.ctx.mwWhyHTML({month: '2026-06', previous: '2026-05', additive: false, dimensions: [{label: 'Region', values: 9, moves: [{value: '', before: 1, now: 2, delta: 1}]}]});
    assert.doesNotMatch(why, CJK); assert.doesNotMatch(why, /Share of change/); assert.match(why, /8 more values/);
  },
  async pages_explain_missing_ontology_and_failed_reads() {
    const f = fixture([], {}), pages = {};
    const page = id => pages[id] ||= {children: [], classes: new Set(), classList: {toggle(c, on) { on ? pages[id].classes.add(c) : pages[id].classes.delete(c); }},
      append(x) { x.remove = () => { pages[id].children = []; }; x.classList = {contains: c => x.className.includes(c)}; this.children.push(x); }};
    f.ctx.$ = sel => page(sel); f.ctx.document.createElement = () => ({setAttribute(k, v) { this[k] = v; }});
    const core = read('app-core.js'); f.run(core.slice(core.indexOf('const PAGE_RETRY'), core.indexOf('// 数据格子统一格式化')));
    let reply = [], tried = 0; f.ctx.J = async () => reply; const retry = () => { tried++; };
    assert.equal(await f.ctx.graphList('review', retry), null);
    const box = pages['#p_review'].children[0]; assert.match(box.innerHTML, /no ontology yet.*goPage\(&quot;build&quot;\)/s); assert.equal(box.role, 'status'); assert.ok(pages['#p_review'].classes.has('noticed'));
    reply = {error: '<HTTP 500>'}; assert.equal(await f.ctx.graphList('review', retry), null);
    assert.match(box.innerHTML, /&lt;HTTP 500&gt;/); assert.equal(box.role, 'alert'); f.run("PAGE_RETRY['review']()"); assert.equal(tried, 1);
    reply = [{id: 'g'}]; assert.equal((await f.ctx.graphList('review', retry)).length, 1);
    assert.equal(pages['#p_review'].children.length, 0); assert.ok(!pages['#p_review'].classes.has('noticed'));
  },
  async example_questions_come_from_the_metrics_of_the_ontology() {
    const f = fixture(['ask-examples.js'], {}), dims = [{id: 'time:m', label: 'month'}, {id: 'obj:c', label: '仓库'}];
    const metrics = [{name: '入库量', range: ['a', 'b'], scopes: [], dims}, {name: '未定范围', scopes: [{name: 'x'}], dims}, {name: '仓库数', count: true, scopes: [], dims: []}];
    assert.deepEqual([...f.ctx.askExamples(metrics, false)], ['按月统计入库量', '入库量最高的前5个仓库', '仓库数']);
    assert.deepEqual([...f.ctx.askExamples([], false)], []);
    assert.deepEqual([...f.ctx.askExamples([{name: '金额', range: ['a', 'b'], scopes: [], dims: [{id: 'obj:c', label: 'dim_customer'}]}], false)], ['按月统计金额']);
    assert.equal(f.ctx.askExamples(metrics, true)[0], '入库量 by month');
  },
  async csv_export_quotes_values_and_neutralises_formulas() {
    const f = fixture(['sql-workbench.js'], {});
    for (const [v, want] of [[null, ''], [-3.5, '-3.5'], ['-3.5', '-3.5'], ['=1+1', "'=1+1"], ['@x', "'@x"], ['a,"b"', '"a,""b"""'], ['一\n二', '"一\n二"'], [0, '0']]) assert.equal(f.ctx.csvCell(v), want);
  },
  async metrics_can_be_searched_and_filtered_by_status() {
    const f = fixture(['metrics.js'], {});
    f.run("M_DATA={atomic:[{name:'plain',table:'t'},{name:'sales',table:'orders',measure:{agg:'sum',col:'a'}}],derived:[{name:'rate'}]}");
    f.$('#m_find').value = ''; f.ctx.metricTables(); let html = f.$('#m_tables').innerHTML;
    assert.ok(html.indexOf('sales') < html.indexOf('plain'));                       // 能计算的在前
    f.$('#m_find').value = 'ORDERS'; f.ctx.metricFilter(); html = f.$('#m_tables').innerHTML; assert.match(html, /sales/); assert.doesNotMatch(html, /plain|rate/);
    f.$('#m_find').value = ''; f.ctx.metricPick('candidate'); html = f.$('#m_tables').innerHTML; assert.match(html, /1 \/ 2/); assert.doesNotMatch(html, /plain/);
    f.ctx.metricPick('candidate'); assert.match(f.$('#m_tables').innerHTML, /plain/); assert.doesNotMatch(f.$('#m_kpi').innerHTML, CJK);
  },
  async sparql_page_never_fills_over_what_the_user_is_typing() {
    const make = () => { const f = fixture(['query-starters.js', 'sparql-page.js'], {'/api/sparql': {type: 'SELECT', vars: [], rows: []}}); f.$('#sq_example').value = 'classes'; f.$('#sq_q').value = ''; f.runs = () => f.calls.filter(c => c[0] === '/api/sparql').length; return f; };
    let f = make(); await f.ctx.sparqlInit(); assert.match(f.$('#sq_q').value, /owl:Class/); assert.equal(f.runs(), 1);
    f = make(); f.ctx.document.activeElement = f.$('#sq_q'); await f.ctx.sparqlInit(); assert.equal(f.$('#sq_q').value, ''); assert.equal(f.runs(), 0);
    f = make(); f.$('#sq_q').value = 'ASK {}'; await f.ctx.sparqlInit(); assert.equal(f.$('#sq_q').value, 'ASK {}'); assert.equal(f.runs(), 0);
  },
  async query_pages_are_english() {
    const f = fixture(['query-starters.js', 'sql-workbench.js', 'sparql-page.js', 'connections.js'], {
      '/api/build/sources': {sources: [{id: 'demo', name: 'D', kind: 'sqlite', ready: true, tables: 2, builtin: true}, {id: 'a', name: 'A', kind: 'api'}, {id: 'm', name: 'M', kind: 'mysql', live_status: 'failed'}]},
      '/api/conn/tables': {tables: [{name: 'orders', rows: 1200, cols: 3}]}, '/api/conn/preview': {columns: ['a'], rows: [{a: 1}]},
      '/api/query': {columns: ['a'], rows: [], truncated: false}, '/api/sparql': {type: 'SELECT', vars: ['s'], rows: [{s: 'x'}], total: 1}});
    Object.assign(f.ctx, {sourceName: s => s.name, a11yScan() {}, goPage() {}}); f.$('#sd_src').value = 'demo'; f.$('#sd_src').selectedOptions = [{textContent: 'D', dataset: {kind: 'mysql'}}]; f.$('#sd_find').value = '';
    await f.ctx.cnLoad(); await new Promise(r => setTimeout(r)); assert.match(f.$('#cn_list').innerHTML, /2 tables.*not fetched yet.*last attempt failed/s); assert.match(f.$('#cnb_list').innerHTML, /1,200/);
    await f.ctx.sdTables(); assert.match(f.$('#sd_tables').innerHTML, /orders/);
    f.ctx.sdPeek('db.orders'); assert.equal(f.$('#sd_q').value, 'SELECT * FROM `db`.`orders` LIMIT 50'); await new Promise(r => setTimeout(r)); assert.match(f.$('#sd_out').innerHTML, /returned no rows/);
    await f.ctx.sparqlRun(); assert.equal(f.$('#sq_info').textContent, 'SELECT · 1 rows');
    assert.doesNotMatch(['#cn_list', '#cn_browse', '#sd_tables', '#sd_out', '#sq_out'].map(id => f.$(id).innerHTML).join('') + f.$('#sd_info').textContent, CJK);
  },
  async review_page_is_english() {
    const rel = {s: 'a', t: 'b', sn: 'Order', tn: 'Customer', verb: 'placed by', status: 'candidate', pending: true, evidence: {child_key: 'k', parent_key: 'id', overlap: 90, child_distinct: 10, matched_distinct: 9, orphan_rate: .1,
      condition: {column: 'c', value: 'v'}, evidence_complete: false, sample_limited: {child: '10 rows'}, verified_on_sample: true, direction: 'reverse'}};
    const f = fixture(['review.js', 'review-page.js'], {
      '/api/ont/review': {graph: 'g', counts: {pending: 1, approved: 0, rejected: 0, total: 1, disputed: 1, objects: 1, obj_candidate: 1}, rows: [rel], undoable: 2, replay_failed: [{op: 'verb', target: 'x', error: 'e'}],
        set_aside: [{s: 'c', t: 'd', sn: 'C', tn: 'D', verb: 'x', decision: 'defer'}], objects: [{id: 'o', name: 'Order', kind: 'object', candidate: true, tables: ['t1', 't2']}],
        semantic: [{kind: 'derived', name: 'Margin', formula: 'a/b', target: 's', binding_status: 'stale'}]},
      '/api/chat/feedback': {useful: 1, items: [{id: 'f', ts: 'now', question: 'Q', verdict: 'needs_work', mode: 'ask', snapshot: [1], versions: [1], replays: [{outcome: 'changed', ts: 'now'}]}]}});
    await f.ctx.reviewInit();
    f.$('#rv_sel').value = 'g'; await f.ctx.rvLoad(); await new Promise(r => setTimeout(r));
    f.ctx.rvToggle('a->b');
    for (const id of ['#rv_body', '#rv_objs', '#rv_semantic', '#rv_fb', '#rv_kpis', '#rv_sel']) { assert.ok(f.$(id).innerHTML, id); assert.doesNotMatch(f.$(id).innerHTML, CJK, id); }
    assert.match(f.$('#rv_body').innerHTML, /10 child key values, 9 of them found/); assert.match(f.$('#rv_undo').title, /2 steps/);
    for (const op of ['confirm_relation', 'reject_relation', 'verb', 'remove_object', 'confirm_semantic', 'add_relation']) { f.ctx.rvmOpen(op, 'rel:a->b', 'x', {verb: 'v'}); assert.doesNotMatch(f.$('#rvm_title').textContent + f.$('#rvm_clabel').textContent, CJK); }
  },
  async engine_settings_are_english_and_keep_typed_values() {
    const f = fixture(['engine-settings.js'], {'/api/engine/config': {driver: 'hermes', effective_driver: 'openai', runtimes: ['openai', 'hermes'], hermes_providers: ['', 'x'], models: {}, model_options: {openai: ['m']}, task_models: {plan: 'm'},
      keys: {OPENAI_API_KEY: '***'}, locked_keys: ['ZHIPU_API_KEY'], llm: {ready: true, key_set: true, key: '***', env_locked: ['base', 'key']}, llm_presets: [{id: 'zhipu', name: '智谱 GLM', base: 'u'}, {id: 'local', name: '本地自建', base: 'v'}]}});
    await f.ctx.egLoad();
    for (const id of ['#eg_llm', '#eg_runtimes', '#eg_tasks', '#eg_keys']) { assert.ok(f.$(id).innerHTML, id); assert.doesNotMatch(f.$(id).innerHTML, CJK, id); }
    const box = f.$('#eg_l_model'); box.id = 'eg_l_model'; box.value = 'typed';
    f.ctx.document.querySelectorAll = sel => sel.startsWith('#p_enginecfg') ? [box] : [];
    const before = f.calls.length;
    f.ctx.I18N.set('zh'); const draw = f.ctx.egDraw; f.ctx.egDraw = () => { draw(); box.value = 'saved'; };
    f.ctx.egRefreshLang();
    assert.match(f.$('#eg_llm').innerHTML, /端点地址/); assert.equal(box.value, 'typed'); assert.equal(f.calls.length, before);   // 不重新读取配置
  },
  async coverage_lists_relations_without_a_mapping() {
    const d = {score: 80, objects: {total: 2, withDefinition: 2, withCounterExample: 1, withMaturity: 2, byBFO: {Process: 2}, byMaturity: {Provisional: 2}}, relations: {total: 2, grounded: 1, semanticReviewed: 0}, gaps: [], relation_gaps: [{source: 'A<b>', target: 'B', verb: 'uses'}]};
    const f = fixture(['ontology-coverage.js'], {'/api/ont/completeness': () => d});
    f.$('#oq_sel').value = 'g'; await f.ctx.ontQualityRender();
    assert.match(f.$('#oq_rel_gaps').innerHTML, /A&lt;b&gt; → B/); assert.match(f.$('#oq_gaps').innerHTML, /Every object type has a definition/);
    for (const id of ['#oq_kpis', '#oq_gaps', '#oq_rel_gaps']) assert.doesNotMatch(f.$(id).innerHTML, CJK, id);
    d.relation_gaps = []; await f.ctx.ontQualityRender(); assert.match(f.$('#oq_rel_gaps').innerHTML, /Every relationship has/);
  },
  async first_chart_is_drawn_without_interrupting_the_user() {
    const make = () => { const f = fixture(['charts.js'], {'/api/viz/run': {columns: ['m', 'n'], rows: [{m: 'a', n: 1}]}});
      f.runs = () => f.calls.filter(c => c[0] === '/api/viz/run').length; f.$('#vz_type').value = 'line';
      f.ctx.starterFill = async () => { const b = f.$('#vz_sql'); b.value = b.dataset.starter = 'SELECT 1'; }; return f; };
    let f = make(); await f.ctx.vzStart(); assert.equal(f.runs(), 1); assert.equal(f.$('#vz_info').textContent, '1 rows × 2 columns');
    f = make(); f.ctx.document.activeElement = f.$('#vz_sql'); await f.ctx.vzStart(); assert.equal(f.runs(), 0);          // 光标在框里
    f = make(); f.ctx.starterFill = async () => { f.$('#vz_sql').value = 'SELECT mine'; }; await f.ctx.vzStart(); assert.equal(f.runs(), 0);   // 写了自己的语句
    f = make(); const fill = f.ctx.starterFill; f.ctx.starterFill = async () => { await fill(); f.run('++VZ_REQUEST'); }; await f.ctx.vzStart(); assert.equal(f.runs(), 0);   // 已自己运行
  },
  async glossary_types_follow_the_language() {
    const f = fixture(['glossary.js'], {'/api/glossary': {terms: [{en: 'ORDERS', cn: 'Orders', type: '表名', ambiguous: true}, {en: 'x', cn: 'y', type: 'custom'}]}});
    await f.ctx.glossaryLoad();
    assert.match(f.$('#gl_list').innerHTML, />Table<\/span>/); assert.match(f.$('#gl_list').innerHTML, />custom<\/span>/); assert.doesNotMatch(f.$('#gl_list').innerHTML + f.$('#gl_info').textContent, CJK);
    f.$('#gl_type').value = '表名'; f.ctx.glRender(); assert.match(f.$('#gl_info').textContent, /1 shown/);
  },
};
Object.assign(cases, {
  async quality_page_is_english() {
    const card = {id: 'c1', state: 'draft', name: 'Amount', table: 't', column: 'a', kind: 'minimum', value: 0, domain: 'Sales', cde_code: 'S.A', data_type: '金额', asset_type: '物理表', owner: 'Ops', aliases: ['x', 'y'], actions: [],
      suggested_aliases: ['z'], technical: 'sum', definition: 'd', history: [{state: 'failed', rows: 9, invalid: 2, reasons: {below: 2}, checked_at: 'now'}], check: {state: 'failed', rows: 9, invalid: 2}};
    const kinds = {minimum: '最小值', reference: '仅登记定义'};
    const f = fixture(['governance.js', 'governance-views.js', 'governance-register.js'], {'/api/governance': {items: [card, {...card, id: 'c2', state: 'published', check: {state: 'passed', rows: 9, invalid: 0}}], kinds, assets: ['物理表'], data_types: ['金额'],
        monitor: {interval: 5, next_run: 1, last_run: 1}, alerts: [{id: 'a', state: 'open', name: 'Amount', field: 't.a', owner: 'Ops', opened_at: 'now', check: {state: 'failed', rows: 9, invalid: 2, reasons: {below: 2}}, impact: []}, {id: 'b', state: 'acknowledged', ack_by: 'x', check: {state: 'unchecked'}}, {id: 'd', state: 'resolved', name: 'n'}]},
      '/api/tables': [{name: 't', cn: 'T'}], '/api/actions': {types: [{id: 'act', cn: 'Act'}]},
      '/api/quality': {scanned: 3, passed: 2, checked_fields: 1, failed_fields: 1, levels: {warn: 1, error: 1}, checks: [
        {target: 't', rule: '分层对账(x)', detail: '汇总层', level: 'ok', code: 'reconcile', values: {name: 'x', period: '', summary: '1', base: '1', gap: '0%'}},
        {target: 't', rule: '空表检测', detail: '0 行', level: 'warn', code: 'empty', values: {name: 't'}},
        {target: 't.a', rule: 'Amount', detail: '最小值', level: 'error', code: 'field_failed', values: {name: 'Amount', kind: 'minimum', n: 2}},
        {target: 'u', rule: 'custom rule', detail: 'custom detail', level: 'warn'}]}});
    const names = ['#gv_records', '#gv_total', '#gv_schedule', '#gv_alerts', '#gv_kind', '#gv_asset_type', '#gv_data_type', '#gv_table', '#gvr_state', '#gvr_outcome', '#gvr_asset_type', '#gvr_result'];
    f.ctx.document.querySelector = f.$; f.$('#gv_interval'); f.ctx.document.querySelectorAll = () => [];
    // 首次进入时页面骨架还不存在,之后各控件按同一份数据填写
    const lookup = f.ctx.$; let built = false; f.ctx.$ = sel => sel === '#gv_records' && !built ? null : lookup(sel);
    const load = f.ctx.govLoad; f.ctx.gvRows = (orig => d => { built = true; return orig(d); })(f.ctx.gvRows);
    await load(); await f.ctx.qualityLoad(false);
    const text = id => (f.$(id).innerHTML + ' ' + f.$(id).textContent).replace(/value="[^"]*"/g, '').replace(/\u3000/g, ' ');
    for (const id of [...names, '#gov_workspace', '#quality_list', '#quality_kpis', '#quality_fields']) { assert.ok(text(id).trim(), id); assert.doesNotMatch(text(id), CJK, id); }
    assert.match(text('#quality_list'), /Summary against detail \(x\)/); assert.match(text('#quality_list'), /Minimum · 2 rows with problems/); assert.match(text('#quality_list'), /custom detail/);
    assert.match(f.$('#gv_data_type').innerHTML, /value="金额">Amount</);                   // 提交给接口的取值不变
    assert.match(text('#gv_records'), /2 of 9 rows with problems/); assert.match(text('#gv_alerts'), /below minimum 2/);
  },
});
const run = cases[process.argv[2]];
if (!run) throw new Error('unknown case ' + process.argv[2]);
Promise.resolve(run()).catch(e => { console.error(e); process.exit(1); });
