/* 简易版(DR-249):选数据、提问或点选、看结果。选项都由后端按本体和数据给出,这里不含任何表名或指标名。
   页面内容用 h() 逐个创建节点,数据只作为文本放进去,不拼 HTML。 */
(function () {
  const $ = id => document.getElementById(id);
  const S = {id: '', sources: [], state: null, pick: {}, last: null, busy: 0};
  const STORE = 'datamind_source';       // 与专业版相同:切换版本后仍是同一份数据
  const saved = {get() { try { return localStorage.getItem(STORE) || ''; } catch (_) { return ''; } }, set(v) { try { localStorage.setItem(STORE, v); } catch (_) {} }};

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'class') el.className = v;
      else if (k === 'value') el.value = v;
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(kid));
    return el;
  }
  const chip = (text, go, strong) => h('button', {type: 'button', class: strong ? 'strong' : '', onclick: go}, text);

  async function call(path, body, form) {
    const url = path + (path.includes('?') ? '&' : '?') + 'lang=' + I18N.lang;
    const headers = S.id ? {'X-DataMind-Source': S.id} : {};
    if (body && !form) headers['Content-Type'] = 'application/json';
    try {
      const r = await fetch(url, {method: body ? 'POST' : 'GET', headers, body: form ? body : body ? JSON.stringify(body) : undefined});
      return await r.json().catch(() => ({error: tx('simple.failed')}));
    } catch (_) { return {error: tx('simple.offline')}; }
  }
  function say(text, bad) {
    const el = $('s_msg');
    el.textContent = text || ''; el.hidden = !text; el.classList.toggle('bad', !!bad);
  }

  // ── 数据 ──
  async function loadSources() {
    const d = await call('/api/build/sources');
    if (d.error) { say(d.error, true); return; }
    S.sources = (d.sources || []).filter(s => s.kind === 'sqlite' && s.ready);
    if (!S.sources.some(s => s.id === S.id)) S.id = (S.sources.find(s => s.id === saved.get()) || S.sources[0] || {id: ''}).id;
    drawSources();
  }
  const sourceName = s => s.id === 'uploads' ? tx('simple.mine') : s.id === 'demo' && I18N.lang === 'en' && /[^\x00-\x7f]/.test(s.name) ? tx('simple.main') : s.name;
  function drawSources() {
    $('s_sources').replaceChildren(...S.sources.map(s => h('button', {type: 'button', 'aria-pressed': String(s.id === S.id), onclick: () => choose(s.id)},
      sourceName(s) + ' · ' + tx('simple.tables', {n: s.tables}))));
  }
  async function choose(id) {
    S.id = id; S.pick = {}; S.last = null; saved.set(id); $('s_q').value = ''; $('s_out').replaceChildren();
    drawSources(); await refresh();
  }
  async function refresh() {
    const at = ++S.busy;
    say(''); 
    let st = await call('/api/simple/state');
    if (at !== S.busy) return;
    if (!st.error && !st.ready && st.tables && !st.too_large) {
      say(tx('simple.reading'));
      const done = await call('/api/simple/prepare', {});
      if (at !== S.busy) return;
      if (!done.error) st = await call('/api/simple/state');
      if (at !== S.busy) return;
      say(done.error || ((done.dropped || []).length ? tx('simple.dropped', {names: done.dropped.join('、')}) : ''), true);
    }
    if (st.error) say(st.error, true);
    if (st.too_large && !st.ready) say(tx('simple.too_large', {n: st.tables}), true);
    S.state = st.ready ? st : null;
    $('s_ask').hidden = !S.state;
    drawPick(); drawExamples(); drawMine();
  }
  async function upload(files) {
    if (!files.length) return;
    const form = new FormData();
    for (const f of files) form.append('files', f);
    say(tx('simple.uploading'));
    const d = await call('/api/build/upload', form, true);
    $('s_file').value = '';
    const bad = [...(d.tables || []).filter(t => t.error).map(t => t.table + '：' + t.error), ...(d.notes || []).map(n => n.note)];
    const good = (d.tables || []).filter(t => !t.error);
    if (d.error || !good.length) { say(d.error || bad.join('；') || tx('simple.no_table'), true); return; }
    S.id = 'uploads'; saved.set('uploads'); S.pick = {}; S.last = null; $('s_q').value = ''; $('s_out').replaceChildren();
    await loadSources(); await refresh();
    if (bad.length) say(bad.join('；'), true);
  }

  // ── 点选 ──
  const metrics = () => (S.state && S.state.metrics) || [];
  const metric = id => metrics().find(m => m.id === id);
  const listed = () => { const own = metrics().filter(m => !m.count), counts = metrics().filter(m => m.count); return counts.length <= 12 ? [...own, ...counts] : own.length ? own : counts; };
  function select(label, options, value, change) {
    const el = h('select', {'aria-label': label, onchange: () => change(el.value)}, options.map(o => o.group
      ? h('optgroup', {label: o.group}, o.items.map(i => h('option', {value: i[0]}, i[1]))) : h('option', {value: o[0]}, o[1])));
    el.value = value == null ? '' : value;
    if (el.selectedIndex < 0) el.selectedIndex = 0;
    return el;
  }
  function periods(m) {
    if (!m || !m.range) return [];
    const [y1, m1] = m.range[0].split('-').map(Number), [y2, m2] = m.range[1].split('-').map(Number), years = [], months = [];
    for (let y = y2; y >= y1; y--) years.push([String(y), String(y)]);
    for (let n = y2 * 12 + m2 - 1; n >= y1 * 12 + m1 - 1 && months.length < 36; n--) { const v = Math.floor(n / 12) + '-' + String(n % 12 + 1).padStart(2, '0'); months.push([v, v]); }
    return [{group: tx('simple.year'), items: years}, {group: tx('simple.month'), items: months}];
  }
  const byText = x => tx('simple.by_x', {x: I18N.lang === 'zh' && /^[A-Za-z]/.test(x) ? ' ' + x : x});
  const periodText = p => !p ? '' : p[0] === p[1] ? p[0] : p[0] + ' ~ ' + p[1];
  function drawPick() {
    if (!S.state || !listed().length) { $('s_pick').replaceChildren(); return; }
    let m = metric(S.pick.metric);
    if (!m) { m = listed()[0]; S.pick = {metric: m.id}; }
    const items = listed().includes(m) ? listed() : [m, ...listed()], p = S.pick, custom = p.period && p.period[0] !== p.period[1];
    const change = (key, v) => { S.pick = {...S.pick, [key]: v}; drawPick(); };
    const scopes = m.scopes.length ? select(tx('simple.scope'), [...(m.scopes.some(s => s.default) ? [] : [['', tx('simple.scope_pick')]]), ...m.scopes.map(s => [s.name, s.name])],
      p.scope || (m.scopes.find(s => s.default) || {}).name, v => change('scope', v || null)) : null;
    $('s_pick').replaceChildren(
      select(tx('simple.what'), items.map(x => [x.id, x.name]), m.id, v => { S.pick = {metric: v}; drawPick(); }), ...(scopes ? [scopes] : []),
      select(tx('simple.by'), [['', tx('simple.by_none')], ...m.dims.map(d => [d.id, byText(d.label)])], p.by, v => change('by', v || null)),
      ...(m.range ? [select(tx('simple.when'), [['', tx('simple.all_time')], ...(custom ? [['*', periodText(p.period)]] : []), ...periods(m)], custom ? '*' : p.period ? p.period[0] : '',
        v => v !== '*' && change('period', v ? [v, v] : null))] : []),
      ...(p.by ? [select(tx('simple.order'), [['', tx('simple.order_default')], ['5', tx('simple.top', {n: 5})], ['10', tx('simple.top', {n: 10})], ['-5', tx('simple.bottom', {n: 5})]],
        p.top ? String(p.rank === 'asc' ? -p.top : p.top) : '', v => { S.pick = {...S.pick, top: v ? Math.abs(+v) : null, rank: v ? (+v < 0 ? 'asc' : 'desc') : null}; drawPick(); })] : []),
      h('button', {type: 'button', class: 'main', onclick: () => ask(S.pick)}, tx('simple.show')));
  }
  function drawExamples() {
    const own = metrics().filter(m => !m.count), out = [];
    const en = I18N.lang === 'en', add = text => { if (!out.includes(text)) out.push(text); };
    for (const m of own.filter(m => !m.scopes.length || m.scopes.some(s => s.default)).slice(0, 2)) {
      if (m.range) add(en ? m.name + ' by month' : '按月统计' + m.name);
      const d = m.dims.find(d => /^obj:[^:]+$/.test(d.id)) || m.dims.find(d => !d.id.startsWith('time:'));
      if (d) add(en ? 'Top 5 ' + d.label + ' by ' + m.name : m.name + '最高的前5个' + (/^[A-Za-z]/.test(d.label) ? ' ' : '') + d.label);
    }
    const c = metrics().find(m => m.count && own.some(o => o.dims.some(d => /^obj:[^:]+$/.test(d.id) && (m.name.startsWith(d.label) || m.name.endsWith(d.label))))) || metrics().find(m => m.count);
    if (c) add(c.name);
    $('s_examples').replaceChildren(...out.slice(0, 5).map(q => chip(q, () => { $('s_q').value = q; ask({text: q}); })));
  }

  // ── 提问和结果 ──
  const num = v => typeof v !== 'number' ? (v == null ? tx('simple.blank') : String(v))
    : v.toLocaleString(I18N.lang === 'en' ? 'en-US' : 'zh-CN', Math.abs(v) >= 1 || v === 0 ? {maximumFractionDigits: 2} : {maximumSignificantDigits: 3});
  async function ask(body) {
    const at = ++S.busy, out = $('s_out');
    out.replaceChildren(h('div', {class: 'card sub'}, tx('simple.working')));
    S.last = body;
    const d = await call('/api/simple/ask', body);
    if (at !== S.busy) return;
    const card = d.state === 'answer' ? answer(d) : d.state === 'choose' ? choices(d, body) : h('div', {class: 'card'}, d.error || tx('simple.failed'));
    out.replaceChildren(card);
    if (d.state === 'answer') { S.pick = d.pick; drawPick(); draw(card, d); }
    card.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }
  const retry = change => { const {text, unknown, choices: _c, ...pick} = S.pick; const next = {...pick, ...change}; ask(next); };

  function answer(d) {
    const m = metric(d.pick.metric) || {dims: [], scopes: []}, card = h('div', {class: 'card'}, h('h2', {}, d.title));
    S.pick = d.pick;
    if (d.empty) {
      const last = d.range && d.range[1].slice(0, 7);
      card.append(h('p', {}, d.range ? tx('simple.empty_range', {from: d.range[0], to: d.range[1]}) : tx('simple.empty')),
        h('div', {class: 'chips'}, last && d.pick.period ? chip(tx('simple.see', {x: last}), () => retry({period: [last, last]}), true) : null,
          d.pick.period ? chip(tx('simple.all_time'), () => retry({period: null})) : null));
    } else if (d.columns.length === 1) {
      card.append(h('div', {class: 'big'}, num(d.rows[0][0]), m.unit ? h('small', {}, m.unit) : null));
    } else {
      if (d.rows.length > 1) card.append(h('div', {class: 'chart'}));
      card.append(h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, d.columns.map((c, i) => h('th', {class: i ? 'n' : ''}, c)))),
        h('tbody', {}, d.rows.map(r => h('tr', {}, r.map((v, i) => h('td', {class: i ? 'n' : ''}, i ? num(v) : v == null || v === '' ? tx('simple.blank') : String(v)))))))));
      if (d.truncated) card.append(h('p', {class: 'sub'}, tx('simple.truncated', {n: d.rows.length})));
    }
    const how = [d.how, d.scope ? tx('simple.scope_used', {x: d.scope}) : '', d.range ? tx('simple.covers', {from: d.range[0], to: d.range[1]}) : '', d.note].filter(Boolean);
    card.append(h('div', {class: 'how'}, h('b', {}, tx('simple.how')), ...how.map(x => h('div', {}, x))));
    const next = [];
    if (!d.empty) {
      if (d.pick.by && !d.time) for (const x of m.dims.filter(x => x.id === 'time:month')) next.push(x);
      const kinds = m.dims.filter(x => x.id !== d.pick.by && !x.id.startsWith('time:'));
      if (!d.pick.by) next.push(...m.dims.filter(x => x.id === 'time:month'));
      next.push(...kinds.filter(x => /^obj:[^:]+$/.test(x.id)).slice(0, 3), ...kinds.filter(x => x.id.startsWith('col:')).slice(0, 1));
    }
    if (next.length) card.append(h('h3', {}, tx('simple.next')), h('div', {class: 'chips'}, next.map(x => chip(byText(x.label), () => retry({by: x.id, rank: null, top: null})))));
    card.append(h('details', {}, h('summary', {}, tx('simple.sql')), h('pre', {}, d.sql)));
    if (d.columns.length > 1 && !d.empty) card.append(h('p', {style: 'margin-top:10px'}, h('button', {type: 'button', class: 'link', onclick: () => csv(d)}, tx('simple.csv'))));
    return card;
  }
  function draw(card, d) {
    const box = card.querySelector('.chart');
    if (!box || typeof echarts === 'undefined') return;
    const rows = d.time ? d.rows : d.rows.slice(0, 20), cats = rows.map(r => r[0] == null || r[0] === '' ? tx('simple.blank') : String(r[0])), flat = !d.time;
    const chart = echarts.init(box), cat = {type: 'category', data: cats, inverse: flat, axisLabel: flat ? {width: 150, overflow: 'truncate'} : {}}, val = {type: 'value', scale: false};
    if (flat) box.style.height = Math.max(180, rows.length * 30 + 60) + 'px';
    chart.setOption({color: ['#4A5FF3'], tooltip: {trigger: 'axis', valueFormatter: num}, grid: {left: 12, right: 52, top: 16, bottom: 12, containLabel: true},
      xAxis: flat ? val : cat, yAxis: flat ? cat : val, series: [{type: d.time && rows.length > 12 && !d.pick.rank ? 'line' : 'bar', name: d.columns[1], data: rows.map(r => r[1]), barMaxWidth: 36}]});
    chart.resize();
    addEventListener('resize', () => box.isConnected && chart.resize());
  }
  function csv(d) {
    // 以 = + - @ 开头的文字在表格软件里会被当成公式执行,前面加一个单引号
    const cell = v => { let s = v == null ? '' : String(v); if (typeof v === 'string' && /^[=+\-@\t\r]/.test(s)) s = "'" + s; return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    const url = URL.createObjectURL(new Blob(['\ufeff' + [d.columns, ...d.rows].map(r => r.map(cell).join(',')).join('\r\n')], {type: 'text/csv;charset=utf-8'}));
    const a = h('a', {href: url, download: d.title.replace(/[\\/:*?"<>|]/g, '_') + '.csv'});
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function choices(d, body) {
    const p = d.pick, m = metric(p.metric), card = h('div', {class: 'card'}), known = [];
    S.pick = p;
    if (m) known.push(m.name);
    const dim = (m ? [m] : metrics()).flatMap(x => x.dims).find(x => x.id === p.by);
    if (dim) known.push(byText(dim.label));
    if (p.period) known.push(periodText(p.period));
    if (p.top) known.push(p.rank === 'asc' ? tx('simple.bottom', {n: p.top}) : tx('simple.top', {n: p.top}));
    const unknown = p.unknown || [];
    card.append(h('h2', {}, tx('simple.ask_' + (['scope', 'period', 'by', 'words'].includes(d.why) ? d.why : 'metric'))));
    if (known.length) card.append(h('p', {class: 'sub'}, tx('simple.understood', {x: known.join(' · ')})));
    if (unknown.length) card.append(h('p', {class: 'sub'}, tx('simple.not_found', {x: unknown.map(w => '“' + w + '”').join(' ')})));
    const chips = [];
    if (d.why === 'scope') for (const s of d.scopes) chips.push(chip(s, () => retry({scope: s}), true));
    else if (d.why === 'metric') {
      const pool = (p.choices || []).length ? p.choices.map(metric).filter(Boolean) : p.by ? listed().filter(x => !x.count && x.dims.some(k => k.id === p.by)) : listed();
      for (const x of pool.slice(0, 14)) chips.push(chip(x.name, () => retry({metric: x.id}), true));
    } else if (d.why === 'period') chips.push(chip(tx('simple.all_time'), () => retry({period: null}), true));
    else if (m) {
      for (const x of m.dims.filter(x => x.id !== p.by).slice(0, 14)) chips.push(chip(byText(x.label), () => retry({by: x.id}), true));
      if (unknown.length) chips.push(chip(tx('simple.ignore', {x: unknown.join(' ')}), () => retry({})));
    }
    card.append(h('div', {class: 'chips'}, chips));
    if (S.state.has_model && body.text) card.append(h('p', {style: 'margin-top:14px'}, h('button', {type: 'button', class: 'main', onclick: () => model(body.text)}, tx('simple.model'))));
    if (S.state.editable) card.append(h('p', {class: 'sub', style: 'margin-top:12px'}, tx('simple.missing') + ' ', h('button', {type: 'button', class: 'link', onclick: () => { $('s_mine').scrollIntoView({behavior: 'smooth'}); }}, tx('simple.add'))));
    return card;
  }
  async function model(text) {
    const at = ++S.busy, out = $('s_out');
    out.replaceChildren(h('div', {class: 'card sub'}, tx('simple.model_working')));
    const d = await call('/api/chat', {q: text, graphs: [S.state.graph]});
    if (at !== S.busy) return;
    const card = h('div', {class: 'card'}, h('h2', {}, text), h('p', {}, d.error || d.narrative || d.summary || tx('simple.failed')));
    for (const r of d.results || []) {
      const cols = (r.data || {}).columns || [], rows = (r.data || {}).rows || [];
      card.append(h('h3', {}, r.title || ''), h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, cols.map(c => h('th', {}, c)))),
        h('tbody', {}, rows.slice(0, 200).map(row => h('tr', {}, cols.map(c => h('td', {}, num(row[c])))))))),
        h('details', {}, h('summary', {}, tx('simple.sql')), h('pre', {}, r.sql || '')));
    }
    card.append(h('p', {class: 'sub'}, tx('simple.model_note')));
    out.replaceChildren(card);
  }

  // ── 自己的数据 ──
  function drawMine() {
    const box = $('s_mine'), st = S.state;
    box.hidden = !(st && st.editable);
    if (box.hidden) return;
    const f = st.found, own = metrics().filter(m => !m.count);
    box.replaceChildren(h('h2', {}, own.length ? tx('simple.own_title') : tx('simple.own_first')),
      own.length ? h('ul', {class: 'list'}, own.map(m => h('li', {}, h('span', {}, h('b', {}, m.name), ' ', h('span', {class: 'sub'}, m.how)),
        m.own ? h('button', {type: 'button', class: 'link', 'aria-label': tx('simple.remove') + ' ' + m.name, onclick: () => remove(m)}, tx('simple.remove')) : null))) : h('p', {class: 'sub'}, tx('simple.own_hint')),
      h('h3', {}, tx('simple.add')), f.numbers.length ? form(f.numbers) : h('p', {class: 'sub'}, tx('simple.no_numbers')),
      h('details', {}, h('summary', {}, tx('simple.found', {n: f.tables.length, m: f.links.length})),
        h('ul', {class: 'list'}, f.tables.map(t => h('li', {}, h('span', {}, t.label), h('span', {class: 'sub'}, tx('simple.rows', {n: num(t.rows)})))),
          f.links.map(l => h('li', {}, h('span', {}, tx('simple.link', {a: l.from, b: l.to, x: l.child === l.parent ? l.child : l.child + ' = ' + l.parent})),
            h('span', {class: 'sub'}, l.overlap == null ? '' : tx('simple.match', {n: num(l.overlap)})))))));
  }
  async function remove(m) {
    const d = await call('/api/simple/metric/delete', {id: m.id});
    if (d.error) { say(d.error, true); return; }
    S.pick = {}; $('s_out').replaceChildren(); await refresh();
  }
  function form(numbers) {
    const v = {table: numbers[0].table, agg: 'sum', values: []}, box = h('form', {class: 'fill', onsubmit: save}), name = h('input', {type: 'text', maxlength: 40, size: 14, placeholder: tx('simple.name_hint'), 'aria-label': tx('simple.name')}),
      unit = h('input', {type: 'text', maxlength: 20, size: 6, placeholder: tx('simple.unit'), 'aria-label': tx('simple.unit')});
    function redraw() {
      const t = numbers.find(n => n.table === v.table);
      if (!t.columns.some(c => c.col === v.col)) v.col = t.columns[0].col;
      if (!t.dates.some(d => d.col === v.time)) v.time = t.dates.length === 1 ? t.dates[0].col : '';
      const split = t.splits.find(s => s.col === v.only);
      if (!split) v.only = '';
      box.replaceChildren(tx('simple.f_from'), select(tx('simple.f_table'), numbers.map(n => [n.table, n.label]), v.table, x => { Object.assign(v, {table: x, col: '', time: '', only: '', values: []}); redraw(); }),
        tx('simple.f_col'), select(tx('simple.f_column'), t.columns.map(c => [c.col, c.label]), v.col, x => { v.col = x; }),
        select(tx('simple.f_agg'), ['sum', 'avg', 'max', 'min'].map(a => [a, tx('simple.agg_' + a)]), v.agg, x => { v.agg = x; }),
        ...(t.dates.length ? [tx('simple.f_date'), select(tx('simple.f_date'), [['', t.dates.length > 1 ? tx('simple.f_date_pick') : tx('simple.f_no_date')], ...t.dates.map(d => [d.col, d.label])], v.time, x => { v.time = x; })] : []),
        ...(t.splits.length ? [tx('simple.f_only'), select(tx('simple.f_only'), [['', tx('simple.f_all')], ...t.splits.map(s => [s.col, tx('simple.f_part', {x: s.label})])], v.only, x => { v.only = x; v.values = []; redraw(); })] : []),
        ...(split ? split.values.map(x => { const c = h('input', {type: 'checkbox', onchange: () => { v.values = c.checked ? [...v.values, x] : v.values.filter(y => y !== x); }}); c.checked = v.values.includes(x); return h('label', {class: 'opt'}, c, x); }) : []),
        tx('simple.f_name'), name, unit, h('button', {type: 'submit', class: 'main'}, tx('simple.save')),
        ...(!split && t.splits.length ? [h('p', {class: 'sub hint'}, tx('simple.f_check', {x: t.splits.slice(0, 2).map(s => tx('simple.f_values', {x: s.label, v: s.values.slice(0, 5).join(', ')})).join('; ')}))] : []));
    }
    async function save(e) {
      e.preventDefault();
      if (v.only && !v.values.length) { say(tx('simple.f_need_part'), true); return; }
      const d = await call('/api/simple/metric', {name: name.value, unit: unit.value, table: v.table, col: v.col, agg: v.agg, time: v.time || null, only: v.only ? {col: v.only, values: v.values} : null});
      if (d.error) { say(d.error, true); $('s_msg').scrollIntoView({block: 'nearest'}); return; }
      await refresh(); S.pick = {metric: d.id}; drawPick();
      const m = metric(d.id);
      ask({metric: d.id, by: m && m.range ? 'time:month' : null});
    }
    redraw();
    return box;
  }

  $('s_form').addEventListener('submit', e => { e.preventDefault(); const q = $('s_q').value.trim(); if (q) ask({text: q}); });
  $('s_file').addEventListener('change', e => upload(e.target.files));
  for (const n of ['dragover', 'dragleave', 'drop']) addEventListener(n, e => { if (n !== 'dragleave') e.preventDefault(); document.body.classList.toggle('drop', n === 'dragover'); if (n === 'drop' && e.dataTransfer) upload(e.dataTransfer.files); });
  addEventListener('datamind:langchange', async () => { drawSources(); await refresh(); if (S.last && $('s_out').children.length) ask(S.last); });
  (async () => { await loadSources(); if (S.sources.length) await refresh(); else say(tx('simple.none')); })();
})();
