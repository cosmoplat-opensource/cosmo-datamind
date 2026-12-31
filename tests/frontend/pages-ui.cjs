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
    showRuntime() {}, JL: async () => [{id: 'g', name: 'G', nodes: 2, edges: 1}]});
  ctx.J = async (url, options) => { calls.push([url, options]); const key = Object.keys(replies).find(k => url.startsWith(k)); const r = replies[key]; return typeof r === 'function' ? r(url, options) : r || {}; };
  ctx.window = ctx;
  for (const f of ['i18n.js', ...files]) vm.runInContext(read(f), ctx);
  $('#oq_sem'); els.set('#oq_sem', undefined);
  return {ctx, $, calls, notices, run: code => vm.runInContext(code, ctx)};
}
const cases = {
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
const run = cases[process.argv[2]];
if (!run) throw new Error('unknown case ' + process.argv[2]);
Promise.resolve(run()).catch(e => { console.error(e); process.exit(1); });
