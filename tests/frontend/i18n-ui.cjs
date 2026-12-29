'use strict';
// 界面语言切换(ui/modules/i18n.js,DR-207)的可执行行为测试:在 node:vm + 最小 DOM 替身里运行真实代码。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'ui/modules/i18n.js'), 'utf8');

class El {
  constructor(attrs = {}) { this.attrs = {...attrs}; this.textContent = ''; this.classes = new Set(); this.classList = {toggle: (c, on) => (on ? this.classes.add(c) : this.classes.delete(c))}; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
}
// 只认 [attr] 形式的选择器,够 I18N.apply 用
function page(els) {
  const documentElement = {lang: 'zh'};
  return {documentElement, title: '', querySelectorAll: sel => els.filter(e => e.getAttribute(sel.slice(1, -1)) !== null)};
}
// 每次调用相当于一次新的页面加载:同一个 store 模拟跨加载保留的 localStorage
function load({href = 'http://localhost/#home', store = new Map(), language = 'zh-CN', webdriver = false, els = []} = {}) {
  const events = [], replaced = [];
  const ctx = {
    URL, location: {href}, navigator: {language, webdriver},
    localStorage: {getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v))},
    history: {state: null, replaceState: (s, t, url) => { replaced.push(url); ctx.location.href = url; }},
    document: page(els), CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    dispatchEvent: e => events.push(e),
  };
  ctx.window = ctx;
  vm.runInContext(source, vm.createContext(ctx));
  return {I18N: ctx.I18N, tx: ctx.tx, ctx, store, events, replaced};
}

const cases = {
  action_center_filters_and_prompts_in_both_languages() {
    const index = fs.readFileSync(path.join(root, 'ui/index.html'), 'utf8');
    const log = fs.readFileSync(path.join(root, 'ui/modules/action-log.js'), 'utf8');
    for (const [lang, label, status, message] of [
      ['zh', '状态筛选', '待审批', '当前筛选无记录'],
      ['en', 'Filter by status', 'Awaiting approval', 'No records match the current filters.'],
    ]) {
      const {ctx, I18N} = load();
      I18N.set(lang);
      const view = {}, filter = {value: 'pending'}, notices = [];
      Object.assign(ctx, {
        $: id => ({'#ac_log': view, '#acf_status': filter})[id],
        esc: String, toast: (...args) => notices.push(args),
        AC_LOG: [
          {status: 'pending', action_cn: '库存复核', operator: '王五'},
          {status: 'denied', action_cn: '发货', operator: '赵六'},
        ],
      });
      vm.runInContext(log, ctx);
      vm.runInContext(index.slice(index.indexOf('function acStatusText('), index.indexOf('function goReview(')), ctx);
      vm.runInContext(index.slice(index.indexOf('function acLogRender('), index.indexOf('async function acOpen(')), ctx);
      ctx.acLogRender();
      assert.ok(view.innerHTML.includes(`aria-label="${label}"`));
      assert.ok(view.innerHTML.includes(`value="pending" selected>${status}</option>`));
      assert.ok(view.innerHTML.includes('库存复核') && view.innerHTML.includes('王五'));
      assert.ok(!view.innerHTML.includes('发货'));
      filter.value = 'failed';
      ctx.acLogCsv();
      assert.deepEqual(notices, [[message, false]]);
    }
  },
  async metric_center_uses_the_current_language_and_preserves_data() {
    const CJK = /[\u3001-\u303f\u4e00-\u9fff\uff00-\uffef]/;
    const {ctx, I18N} = load({href: 'http://localhost/?lang=en'});
    const nodes = {}, node = () => ({innerHTML: '', textContent: '', value: '', style: {}, dataset: {}, scrollIntoView() {}, focus() {}});
    for (const id of ['#m_body', '#m_kpi', '#m_sel', '#m_lineage', '#m_tables']) nodes[id] = node();
    const calls = [], notices = [];
    const metric = {id: 'm1', name: '销售收入', layer: 'atomic', status: 'verified', table: 'fact_sales', value_col: 'amount', unit: '元', desc: '',
      measure: {agg: 'sum', col: 'amount'}, filters: [{col: 'status', op: '=', value: '已付'}], time: {col: 'order_date', grain: ['month']},
      evidence: {executed: true, match: true, value: 150, checked_at: '2026-12-01', reference: {source: 'a.sql'}}};
    Object.assign(ctx, {
      $: id => nodes[id], esc: s => String(s == null ? '' : s), jsAttr: s => JSON.stringify(s),
      toast: (...args) => notices.push(args), graphOptions: () => '', JL: async () => [{id: 'demo', name: 'demo'}],
      J: async url => { calls.push(url);
        if (url.includes('/lineage')) return {version: 'v1', metric, source_table: 'fact_sales', source_col: 'amount', source_fields: ['fact_sales.amount'], unresolved_inputs: ['x'], standard_changes: [{cde_code: 'C1', before: 'v1'}], standards: [{name: 'S', check: {state: 'passed'}, expression: 'e', inputs: ['i']}], referenced_by: [{object: '订单', kind: 'entity'}]};
        if (url.includes('/contract')) return {version: 'v1', is_contract: true, caliber: url.includes('lang=en') ? 'SUM(amount) by order_date' : 'SUM(amount) 按 order_date', compiled_sql: 'SELECT 1', allowed_dimensions: {columns: ['region'], objects: [{object: '客户', role: '买方', table: 'dim_customer', fan_out_risk: true}]}};
        if (url.includes('/adjudicate')) return {contracts: 3, verified: 2};
        return {atomic: [metric], derived: [{name: '毛利率', status: 'candidate', table: 'fact_sales'}], composite: []}; },
    });
    vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/metrics.js'), 'utf8'), ctx);
    const governance = fs.readFileSync(path.join(root, 'ui/modules/governance.js'), 'utf8');       // 依据部分由数据治理脚本生成
    vm.runInContext(governance.match(/function govMetric\(d\)\{[\s\S]*?\n\}/)[0], ctx);
    const text = () => nodes['#m_kpi'].innerHTML + nodes['#m_tables'].innerHTML + nodes['#m_lineage'].innerHTML;
    const data = /销售收入|毛利率|已付|订单|客户|买方|元/g;            // 指标名、取值和对象名来自数据,两种语言都原样显示
    assert.equal(await ctx.metrics(), true);
    await ctx.lineage('m1');
    for (const s of ['Atomic metrics(1)', '<th>Rule</th>', 'Verified', 'Not verified', 'Not declared', 'by order_date/month', '销售收入', '已付',
                     'Matches the reference', 'Available dimensions', 'parent side, rows may be repeated', 'Used by ontology objects (1)', 'Columns used', 'from version v1 to Disabled', 'Confirm</button>', '订单'])
      assert.ok(text().includes(s), s);
    assert.doesNotMatch(text().replace(data, ''), CJK);
    // 切换语言只用已有数据重画,已填写的确认人和意见保留
    nodes['#ml_who'] = {...node(), value: '王五'}; nodes['#ml_reason'] = {...node(), value: 'ok'};
    nodes['#m_lineage'].style.display = 'block';
    const before = calls.length;
    I18N.set('zh');
    const redrawn = ctx.metricsRefreshLang();
    assert.ok(text().includes('数据来源'));                       // 已有数据立即重画
    await redrawn;
    assert.deepEqual(calls.slice(before).map(u => u.split('?')[0] + u.slice(-8)), ['/api/metric/contract&lang=zh']);
    assert.ok(text().includes('SUM(amount) 按 order_date<'));
    assert.equal(nodes['#ml_who'].value + nodes['#ml_reason'].value, '王五ok');
    for (const s of ['原子指标(1)', '<th>状态</th><th>计算规则</th>', '已核验', '未声明', '按 order_date/month', '与参照一致', '有扇出风险', '被本体对象引用(1)', '业务确认</button>'])
      assert.ok(text().includes(s), s);
    await ctx.metricReadjudicate();
    nodes['#ml_who'].value = '';
    await ctx.metricStatus('m1', 'certified');
    assert.deepEqual(notices.map(n => n[0]), ['重跑核验中…', '核验完成 · 规则 3 条 · 已核验 2 条', '业务确认须填写确认人(姓名或工号)']);
    // 读取过程中切换语言:重新读取,不用旧图谱的数据重画
    const loading = ctx.metrics();
    I18N.set('en');
    assert.equal(await ctx.metricsRefreshLang(), true);
    assert.equal(await loading, false);
    assert.ok(text().includes('Atomic metrics(1)'));
  },
  result_csv_holds_the_rows_on_the_page_in_both_languages() {
    const {ctx, I18N} = load();
    const saved = [], links = [];
    Object.assign(ctx, {
      $: () => null, esc: String, dqColumn: s => s, toast() {}, Blob: class { constructor(parts) { saved.push(parts.join('')); } },
    });
    ctx.URL = Object.assign(class extends URL {}, {createObjectURL: () => 'blob:1', revokeObjectURL() {}});
    ctx.document.createElement = () => { const a = {click() { links.push(a.download); }}; return a; };
    for (const f of ['action-log.js', 'qa-result.js']) vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules', f), 'utf8'), ctx);
    const data = {columns: ['产品', '金额'], rows: [{产品: '=SUM(1)', 金额: -5}, {产品: '-1+2', 金额: '-12.50'}, {产品: '说"好",换行\n', 金额: null}, {产品: '@a', 金额: 0}]};
    const button = {closest: () => ({_d: {results: [{title: '月度: 销售/毛利', data}]}})};
    ctx.dqDownloadCsv(button, 0);
    assert.equal(saved[0], '\ufeff"产品","金额"\r\n"\'=SUM(1)","-5"\r\n"\'-1+2","-12.50"\r\n"说""好"",换行\n",""\r\n"\'@a","0"');
    assert.match(links[0], /^月度_销售_毛利_\d{4}-\d\d-\d\d\.csv$/);
    assert.equal(ctx.dqCsvButton({columns: ['a'], rows: []}, 0), '');       // 没有数据时不显示
    assert.equal(ctx.dqCsvButton({columns: [], rows: []}, 0), '');
    for (const [lang, label, part, cells] of [['zh', '下载 CSV', '仅含前 4 行', '有 2 个单元格的内容被截短'], ['en', 'Download CSV', 'First 4 rows only', '2 cells are shortened']]) {
      I18N.set(lang);
      const full = ctx.dqCsvButton(data, 1);
      assert.ok(full.includes(`dqDownloadCsv(this,1)">${label}</button>`) && !full.includes('muted'));
      for (const limited of [{truncated: true}, {total_rows: 9}])           // 服务端截断,或历史记录只保留了前面几行
        assert.ok(ctx.dqCsvButton({...data, ...limited}, 0).includes(part));
      assert.ok(ctx.dqCsvButton({...data, truncated_cells: 2}, 0).includes(cells));
    }
  },
  main_database_is_named_after_its_file_in_both_languages() {
    const {ctx, I18N} = load();
    ctx.esc = String;
    vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/database-scope.js'), 'utf8'), ctx);
    const own = {id: 'demo', name: '主库（shop.db）', file: 'shop.db'}, sample = {id: 'demo', name: '示例主库'};
    assert.equal(ctx.sourceLabel(own, [own]), '主库（shop.db）');
    I18N.set('en');
    assert.equal(ctx.sourceLabel(own, [own]), 'Main database (shop.db)');
    assert.equal(ctx.sourceLabel(sample, [sample]), '示例主库');                // 示例库的名称由服务端决定
  },
  async catalog_uses_the_current_language_and_preserves_selection() {
    const index = fs.readFileSync(path.join(root, 'ui/index.html'), 'utf8');
    const pCatalog = index.slice(index.indexOf('id="p_catalog"'), index.indexOf('id="p_conn"'));
    assert.ok(pCatalog.includes('<h2 data-i18n="catalog.title">数据目录</h2>'));
    assert.ok(pCatalog.includes('data-i18n-placeholder="catalog.search"'));
    assert.ok(pCatalog.includes('data-i18n="catalog.select_table">选择数据表查看字段和数据预览</h3>'));

    const {ctx, I18N, tx} = load({href: 'http://localhost/?lang=en'});
    assert.deepEqual([tx('catalog.title'), tx('catalog.search'), tx('catalog.select_table')],
                     ['Data catalog', 'Search table names / descriptions…',
                      'Select a table to view its columns and data preview']);
    const nodes = Object.fromEntries(['#cat_tags', '#cat_q', '#tbl_list', '#tbl_cols', '#tbl_prev']
      .map(id => [id, {innerHTML: '', value: '', style: {}}]));
    const calls = [];
    const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    Object.assign(ctx, {
      $: s => nodes[s],
      esc,
      cell: s => `<td>${esc(s)}</td>`,
      KCOL: () => '#4A5FF3',
      JL: async url => { calls.push(url); return [
        {name: 'fact_sales', cn: '销售订单', rows: 12, cols: 2},
        {name: 'dim_customer', cn: '客户', rows: 3, cols: 1},
        {name: 'metadata_log', cn: '', rows: 1, cols: 1},
      ]; },
      J: async url => { calls.push(url); return url.endsWith('/info')
        ? {rows: 12, cols: 2, objects: [{kind: 'entity', name: '订单对象'}], metrics: [{name: '销售收入'}]}
        : {columns: [{col: 'order_id', cn: '订单编号', type: 'INTEGER', pk: true},
                     {col: 'amount', cn: '金额', type: 'REAL', pk: false}],
           preview: {columns: ['order_id', 'amount'], rows: [{order_id: 1, amount: 9.5}]}}; },
    });
    let tags = [];
    ctx.document.querySelectorAll = sel => {
      if (sel !== '#cat_tags .tag') return [];
      tags = [...nodes['#cat_tags'].innerHTML.matchAll(/<span ([^>]*)>/g)].map(([, attrs]) => {
        const tag = {
          dataset: {d: /data-d="([^"]+)"/.exec(attrs)[1]},
          className: /class="([^"]*)"/.exec(attrs)[1],
          onclick: /onclick="([^"]+)"/.exec(attrs)[1],
        };
        tag.click = () => { ctx.__tag = tag; vm.runInContext(`(function(){${tag.onclick}}).call(__tag)`, ctx); };
        return tag;
      });
      return tags;
    };
    vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/catalog.js'), 'utf8'), ctx);

    await ctx.catalog();
    assert.doesNotMatch(nodes['#cat_tags'].innerHTML, /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]/);
    for (const s of ['All', 'Dimension (dim)', 'Fact (fact)', 'Summary (DWS)', 'Aggregate (agg)', 'Metadata'])
      assert.ok(nodes['#cat_tags'].innerHTML.includes(s), s);
    for (const s of ['3/3 tables', '<th>Table</th><th>Rows</th><th>Columns</th>', 'fact_sales', '销售订单'])
      assert.ok(nodes['#tbl_list'].innerHTML.includes(s), s);

    nodes['#cat_q'].value = 'sales';
    ctx.catalog_tags();
    tags.find(t => t.dataset.d === 'fact').click();
    assert.equal(vm.runInContext('CAT_DOM', ctx), 'fact');
    assert.ok(nodes['#tbl_list'].innerHTML.includes('1/3 tables'));
    assert.ok(nodes['#tbl_list'].innerHTML.includes('fact_sales') && nodes['#tbl_list'].innerHTML.includes('销售订单'));
    assert.ok(!nodes['#tbl_list'].innerHTML.includes('dim_customer'));
    await ctx.tbl('fact_sales');
    const detail = () => nodes['#tbl_cols'].innerHTML + nodes['#tbl_prev'].innerHTML;
    for (const s of ['Basic information', '12 rows × 2 columns', 'Linked objects', 'Supporting metrics',
                     '订单对象', '销售收入', 'fact_sales · Columns</h3>',
                     '<th>Column</th><th>Description</th><th>Type</th><th>PK</th>',
                     'order_id', '订单编号', 'Data preview'])
      assert.ok(detail().includes(s), s);
    for (const s of ['基本信息', '所属对象', '支撑指标', '数据预览', '字段</h3>'])
      assert.ok(!detail().includes(s), s);

    // 加载途中切换语言:仍显示加载中,不误报“返回内容不完整”
    const loading = ctx.tbl('fact_sales');
    ctx.catRefreshLang();
    assert.ok(nodes['#tbl_cols'].innerHTML.includes(tx('common.loading')));
    assert.ok(!nodes['#tbl_cols'].innerHTML.includes(tx('catalog.incomplete')));
    await loading;

    const callsBefore = calls.length;
    I18N.set('zh');
    ctx.catRefreshLang();
    assert.equal(calls.length, callsBefore);
    assert.equal(nodes['#cat_q'].value, 'sales');
    assert.equal(vm.runInContext('CAT_DOM', ctx), 'fact');
    ctx.catalog_tags();
    assert.equal(tags.find(t => t.dataset.d === 'fact').className, 'tag ok');
    assert.equal(tags.find(t => t.dataset.d === 'all').className, 'tag ');
    for (const s of ['全部', '维度dim', '事实fact', '汇总DWS', '聚合agg', '元数据'])
      assert.ok(nodes['#cat_tags'].innerHTML.includes(s), s);
    for (const s of ['1/3 张', '<th>表</th><th>行</th><th>列</th>', 'fact_sales', '销售订单'])
      assert.ok(nodes['#tbl_list'].innerHTML.includes(s), s);
    for (const s of ['基本信息', '12 行 × 2 列', '所属对象', '支撑指标', '订单对象', '销售收入',
                     'fact_sales · 字段', '<th>列</th><th>中文</th><th>类型</th><th>PK</th>',
                     'order_id', '订单编号', '数据预览'])
      assert.ok(detail().includes(s), s);

    I18N.set('en');
    ctx.catRefreshLang();
    assert.equal(nodes['#cat_q'].value, 'sales');
    assert.equal(vm.runInContext('CAT_DOM', ctx), 'fact');
    assert.ok(nodes['#tbl_list'].innerHTML.includes('1/3 tables'));
    assert.ok(detail().includes('Data preview') && detail().includes('订单编号'));

    ctx.J = async () => ({error: 'BAD'});
    await ctx.tbl('broken');
    assert.equal(nodes['#tbl_cols'].innerHTML, '<div class="muted" style="color:#b91c1c">Failed to load table info: BAD</div>');
    I18N.set('zh');
    ctx.catRefreshLang();
    assert.equal(nodes['#tbl_cols'].innerHTML, '<div class="muted" style="color:#b91c1c">表信息加载失败:BAD</div>');
  },
  async agent_studio_uses_the_current_language_and_preserves_data() {
    const {ctx, I18N} = load({href: 'http://localhost/?lang=en'});
    const nodes = Object.fromEntries(
      ['#as_list', '#as_form', '#as_harness', '#as_try', '#as_hits', '#as_run_out', '#as_q', '#as_run_q',
       '#as_name', '#as_desc', '#as_graph', '#as_instr', '#as_kont', '#as_sql']
        .map(id => [id, {innerHTML: '', style: {display: ''}, value: '', checked: true}])
    );
    const toasts = [], confirms = [], calls = [];
    let confirmAnswer = false;
    const responses = {};
    const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    Object.assign(ctx, {
      $: s => nodes[s] || null,
      esc,
      jsAttr: s => JSON.stringify(String(s)),
      toast: (msg, ok) => toasts.push({msg, ok}),
      confirm: msg => { confirms.push(msg); return confirmAnswer; },
      J: async url => { calls.push(url); return responses[url] || {}; },
    });
    ctx.document.querySelector = s => (s === 'input[name=as_act]:checked' ? {value: 'propose'} : (nodes[s] || null));
    ctx.document.querySelectorAll = () => [];
    vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/agent-studio.js'), 'utf8'), ctx);

    // Error state on init
    responses['/api/studio/agents'] = {error: '后端故障'};
    await ctx.asInit();
    assert.equal(nodes['#as_list'].innerHTML, '<div class="muted" style="color:#b91c1c">Failed to load agent list: 后端故障</div>');
    I18N.set('zh');
    await ctx.asInit();
    assert.equal(nodes['#as_list'].innerHTML, '<div class="muted" style="color:#b91c1c">智能体列表加载失败:后端故障</div>');

    // Empty graphs / agents in en and zh
    I18N.set('en');
    responses['/api/studio/agents'] = {agents: [], options: {graphs: [], docs: [], tools: []}};
    await ctx.asInit();
    assert.ok(nodes['#as_list'].innerHTML.includes('My agents (0)'));
    assert.ok(nodes['#as_list'].innerHTML.includes('No agents yet.'));
    assert.ok(nodes['#as_form'].innerHTML.includes('No ontologies available.'));
    assert.ok(nodes['#as_harness'].innerHTML.includes('Save to generate the system prompt'));
    assert.doesNotMatch(nodes['#as_list'].innerHTML + nodes['#as_form'].innerHTML + nodes['#as_harness'].innerHTML,
                        /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]|studio\.|\{\w+\}/);

    // Populated agent + backend values preserved verbatim (including unknown tool kind)
    const agent = {id: 'agent_abc123', name: '排产助手', description: 'DESC_VAL', graph: 'g1',
                   tools: ['t_read'], knowledge: {docs: ['制度.md'], ontology: true},
                   guardrails: {actions: 'propose', sql_check: true}, instructions: 'INSTR_VAL'};
    responses['/api/studio/agents'] = {
      agents: [agent],
      options: {
        graphs: [{id: 'g1', name: '产线本体'}],
        docs: ['制度.md'],
        tools: [
          {name: 't_read', cn: '中文工具名', kind: 'read', default: true},
          {name: 't_custom', cn: '自定义工具', kind: 'custom_kind', default: false},
        ],
      },
    };
    responses['/api/studio/agents/agent_abc123/harness'] = {
      claude_command: 'claude mcp add demo', mcp_min_version: '0.2.0', prompt: 'SYS_PROMPT', mcp_config: {ok: true},
    };
    await ctx.asInit();
    await new Promise(r => setImmediate(r));
    for (const s of ['My agents (1)', '+ New', '排产助手', '产线本体 · 1 tools · Can propose actions',
                     '中文工具名', 'Read-only', 'custom_kind', 'Allowed tools', 'Knowledge base', 'Guardrails',
                     'Additional instructions', 'Save', 'Export package', 'Delete'])
      assert.ok(nodes['#as_form'].innerHTML.includes(s) || nodes['#as_list'].innerHTML.includes(s), s);
    for (const s of ['Use in Claude Code', 'cosmo-datamind-mcp 0.2.0 or later', 'System prompt', 'MCP config (.mcp.json)'])
      assert.ok(nodes['#as_harness'].innerHTML.includes(s), s);
    assert.doesNotMatch(nodes['#as_harness'].innerHTML, /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]|studio\.|\{\w+\}/);

    // Live language switch preserves unsaved input and re-renders cached harness without refetching
    nodes['#as_name'].value = '草稿名称';
    const harnessCalls = calls.filter(u => u.endsWith('/harness')).length;
    I18N.set('zh');
    ctx.asRefreshLang();
    assert.equal(calls.filter(u => u.endsWith('/harness')).length, harnessCalls);
    assert.ok(nodes['#as_form'].innerHTML.includes('value="草稿名称"'));
    assert.ok(nodes['#as_list'].innerHTML.includes('我的智能体(1)'));
    assert.ok(nodes['#as_harness'].innerHTML.includes('在 Claude Code 里使用'));
    assert.ok(nodes['#as_harness'].innerHTML.includes('MCP 配置(.mcp.json)'));

    // Save / delete dialogs and toasts
    I18N.set('en');
    responses['/api/studio/agents'] = {error: 'BAD'};
    await ctx.asSave();
    assert.equal(toasts.at(-1).msg, 'Save failed: BAD');
    confirmAnswer = false;
    await ctx.asDelete();
    assert.equal(confirms.at(-1), 'Delete agent "草稿名称"? Exported configs will no longer connect to it.');
    I18N.set('zh');
    await ctx.asDelete();
    assert.equal(confirms.at(-1), '删除智能体「草稿名称」？已导出的配置将无法再连接它。');

    // Search & run output (stopped codes, unknown stopped fallback, sources separator)
    nodes['#as_q'].value = 'q';
    I18N.set('en');
    responses['/api/knowledge/search?agent=agent_abc123&q=q'] = {hits: []};
    await ctx.asSearch();
    assert.ok(nodes['#as_hits'].innerHTML.includes('No matching content found in the knowledge base.'));
    nodes['#as_run_q'].value = 'why';
    responses['/api/studio/agents/agent_abc123/run'] = {
      stopped: 'max_steps', detail: 'LIMIT', answer: 'ANS', sources: ['S1', 'S2'],
      steps: [{tool: 't_read', error: true, args: {}, result: 'ERR'}],
    };
    await ctx.asRun();
    for (const s of ['Maximum tool calls reached without a conclusion:LIMIT', 'Sources: S1; S2', 'Tool calls (1)', '(failed)'])
      assert.ok(nodes['#as_run_out'].innerHTML.includes(s), s);
    responses['/api/studio/agents/agent_abc123/run'] = {stopped: 'unknown_stop', sources: ['S1', 'S2'], steps: []};
    I18N.set('zh');
    await ctx.asRun();
    assert.ok(nodes['#as_run_out'].innerHTML.includes('unknown_stop'));
    assert.ok(nodes['#as_run_out'].innerHTML.includes('依据:S1；S2'));
  },
  evidence_card_uses_the_current_language_and_preserves_data() {
    const {ctx, I18N} = load({href: 'http://localhost/?lang=en'});
    Object.assign(ctx.document, {createElement: () => ({}), head: {appendChild() {}}});
    vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/evidence-card.js'), 'utf8'), ctx);
    const card = {type: 'judge', basis: [
      {kind: 'rule', id: 'r', count: 0, trace: [{field: 'n', op: '>', expect: 2, actual: 0}]},
      {kind: 'sql', text: 'SELECT 1', result_id: 'R1'},
      {kind: 'constraint', evidence: 'file:1'},
      {kind: 'action', mode: 'simulate', record_id: 'A1'},
      {kind: 'action', real_writeback: true},
      {kind: 'lighting', text: 'feed', needs: 'input'},
      {kind: 'metric', name: 'ratio'},
      {kind: 'relation', overlap: 0},
      {kind: 'caveat', text: 'note'},
    ], links: [{href: '#home', label: 'Home'}]};
    const render = () => ctx.renderEvidenceCard(card, 'dq');
    const en = render();
    assert.doesNotMatch(en, /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]|qa\.evc\.|\{\w+\}/);
    for (const s of ['Evidence card · judge', 'Rule', 'Matches: 0', 'Example:', 'actual 0', 'Result R1',
                     'Evidence: file:1', 'Record <code>A1', 'Read-only simulation', 'Written to the business system',
                     'Not connected: feed', 'Requires <b>input', 'Status: Unspecified', 'Overlap 0%', 'Related actions'])
      assert.ok(en.includes(s), s);
    I18N.set('zh');
    const zh = render();
    for (const s of ['依据卡 · judge', '规则', '命中 0', '例:n &gt; 2(实际 0)', '表格、文字说明与本卡引用的是同一个结果',
                     '结果 R1', '依据 file:1', '记录 <code>A1', '只读试算 · 未写回业务系统', '已写回业务系统',
                     '尚未接入:feed · 需要 <b>input', '状态 未标注', '重叠 0%', '相关操作'])
      assert.ok(zh.includes(s), s);
    I18N.set('en');
    assert.equal(render(), en);
    const data = ctx.renderEvidenceCard({type: 'lookup', type_cn: '后端字段', basis: [
      {kind: 'nav.chat', text: '中文值'}, {kind: 'metric', status: '<tag>&'}, {kind: 'rule', count: 'qa.card.live'},
    ]});
    for (const s of ['后端字段', 'nav.chat', '中文值', 'Status: &lt;tag&gt;&amp;', 'Matches: qa.card.live'])
      assert.ok(data.includes(s), s);
  },
  defaults_follow_the_browser_language() {
    assert.equal(load({language: 'en-US'}).I18N.lang, 'en');
    assert.equal(load({language: 'en'}).I18N.lang, 'en');
    assert.equal(load({language: 'zh-CN'}).I18N.lang, 'zh');
    assert.equal(load({language: 'de-DE'}).I18N.lang, 'zh');
  },
  automated_browsers_keep_the_chinese_default() {
    assert.equal(load({language: 'en-US', webdriver: true}).I18N.lang, 'zh');
    assert.equal(load({language: 'en-US', webdriver: true, href: 'http://localhost/?lang=en'}).I18N.lang, 'en');
  },
  the_choice_persists_across_page_loads() {
    const first = load({language: 'zh-CN'});
    assert.equal(first.I18N.toggle(), 'en');
    assert.equal(first.store.get(first.I18N.STORAGE_KEY), 'en');
    assert.equal(first.events.length, 1);
    assert.equal(first.events[0].type, 'datamind:langchange');
    assert.equal(first.events[0].detail.lang, 'en');
    assert.deepEqual(first.replaced, []);                     // 地址里没有 ?lang= 时不改地址
    assert.equal(load({language: 'zh-CN', store: first.store}).I18N.lang, 'en');
    const second = load({language: 'en-US', store: first.store});
    second.I18N.set('zh');
    assert.equal(load({language: 'en-US', store: second.store}).I18N.lang, 'zh');
  },
  url_parameter_overrides_saved_and_browser_language() {
    const store = new Map([['datamind_lang', 'zh']]);
    assert.equal(load({href: 'http://localhost/?lang=en#chat', store}).I18N.lang, 'en');
    assert.equal(load({href: 'http://localhost/?lang=zh', language: 'en-US'}).I18N.lang, 'zh');
    assert.equal(load({href: 'http://localhost/?lang=EN-us'}).I18N.lang, 'en');
    assert.equal(load({href: 'http://localhost/?lang=fr', language: 'en-US'}).I18N.lang, 'en');   // 不认识的值不生效
    const page = load({href: 'http://localhost/?lang=en&source=demo#chat'});
    page.I18N.toggle();                                        // 切换时同步改写地址,刷新后不回到旧语言
    assert.equal(page.replaced.at(-1), 'http://localhost/?lang=zh&source=demo#chat');
    assert.equal(page.store.get('datamind_lang'), 'zh');
  },
  apply_translates_marked_text_and_attributes() {
    const label = new El({'data-i18n': 'nav.chat'});
    const input = new El({'data-i18n-placeholder': 'qa.input_placeholder', 'data-i18n-aria-label': 'qa.input_label'});
    const icon = new El({'data-i18n-title': 'qa.new_chat'});
    const zh = new El({'data-lang-option': 'zh'}), en = new El({'data-lang-option': 'en'});
    const p = load({href: 'http://localhost/?lang=en', els: [label, input, icon, zh, en]});
    p.I18N.apply();
    assert.equal(label.textContent, 'Ask data');
    assert.equal(input.getAttribute('placeholder'), p.tx('qa.input_placeholder'));
    assert.equal(input.getAttribute('aria-label'), 'Data question');
    assert.equal(icon.getAttribute('title'), 'New chat');
    assert.equal(p.ctx.document.documentElement.lang, 'en');
    assert.equal(en.getAttribute('aria-pressed'), 'true');
    assert.equal(zh.getAttribute('aria-pressed'), 'false');
    p.I18N.set('zh');
    assert.equal(label.textContent, '深度问数');
    assert.equal(p.ctx.document.documentElement.lang, 'zh');
    assert.ok(zh.classes.has('on') && !en.classes.has('on'));
  },
  placeholders_are_filled_and_missing_keys_are_visible() {
    const {tx, I18N} = load({href: 'http://localhost/?lang=en'});
    assert.equal(tx('qa.source', {label: tx('qa.source_tables', {n: 3})}), 'Source: 3 tables');
    assert.equal(tx('qa.step.summary', {total: 4}), '4 steps · {ok} succeeded');   // 缺的变量原样留着,不显示 undefined
    assert.equal(tx('no.such.key'), 'no.such.key');
    assert.deepEqual([...I18N.keys('en')].sort(), [...I18N.keys('zh')].sort());
  },
  without_a_browser_the_module_loads_in_chinese() {
    const ctx = {};
    ctx.window = ctx;
    vm.runInContext(source, vm.createContext(ctx));
    assert.equal(ctx.I18N.lang, 'zh');
    assert.equal(ctx.tx('nav.chat'), '深度问数');
    ctx.I18N.apply();                                          // 没有 document 时什么都不做
  },
  keys_for_tests() {
    // 供 Python 端核对标记里用到的 key:输出两种语言的词典
    const {I18N, tx} = load();
    const dump = {};
    for (const lang of I18N.LANGS) { I18N.set(lang); dump[lang] = Object.fromEntries(I18N.keys(lang).map(k => [k, tx(k)])); }
    process.stdout.write(JSON.stringify(dump));
  },
};
const name = process.argv[2];
if (!cases[name]) { console.error('unknown case', name, '; cases:', Object.keys(cases).join(', ')); process.exit(2); }
cases[name]();
