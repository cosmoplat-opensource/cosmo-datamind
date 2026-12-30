/* 简易版(DR-249):选数据、建本体、提问。只是另一套界面,构建、指标和问数都调用与专业版相同的接口,
   事件流用 build-stream.js 和 qa-stream.js 里的函数读取。选项由后端按本体和数据给出,这里不含任何表名或指标名。
   页面内容用 h() 逐个创建节点,数据只作为文本放进去,不拼 HTML。 */
(function () {
  const $ = id => document.getElementById(id);
  const S = {id: '', sources: [], graphs: [], graph: '', state: null, pick: {}, last: null, busy: 0, building: false, abort: null};
  const STORE = 'datamind_source';       // 与专业版相同:切换版本后仍是同一份数据
  const saved = {get(k = STORE) { try { return localStorage.getItem(k) || ''; } catch (_) { return ''; } }, set(v, k = STORE) { try { localStorage.setItem(k, v); } catch (_) {} }};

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
    if (S.building) { say(tx('simple.build_busy'), true); return; }
    S.id = id; S.graph = ''; S.pick = {}; S.last = null; saved.set(id); $('s_q').value = ''; $('s_out').replaceChildren();
    drawSources(); await refresh();
  }
  // 这份数据已有的本体和可以统计的内容
  async function refresh() {
    const at = ++S.busy;
    say('');
    const graphs = await call('/api/graphs');
    if (at !== S.busy) return;
    if (graphs.error) say(graphs.error, true);
    S.graphs = Array.isArray(graphs) ? graphs.filter(g => g.queryable) : [];
    const wanted = S.graph || saved.get('datamind_simple_graph_' + S.id);
    S.graph = (S.graphs.find(g => g.id === wanted) || S.graphs[0] || {id: ''}).id;
    S.state = null;
    if (S.graph) {
      const st = await call('/api/metric/options?graph=' + encodeURIComponent(S.graph));
      if (at !== S.busy) return;
      if (st.error) say(st.error, true); else S.state = st;
      if ((st.unavailable || []).length) say(tx('simple.dropped', {names: st.unavailable.join(', ')}), true);
    }
    draw();
  }
  function draw() {
    $('s_ask').hidden = !S.state;
    drawOntology(); drawPick(); drawExamples(); drawMine();
  }
  async function useGraph(id) {
    S.graph = id; saved.set(id, 'datamind_simple_graph_' + S.id); S.pick = {}; S.last = null; $('s_out').replaceChildren();
    await refresh();
  }

  // ── 本体:先认出对象和它们之间核对过的关系,问数只用这些关系 ──
  const editable = () => S.graph.startsWith('built_');
  const tableCount = () => (S.sources.find(s => s.id === S.id) || {}).tables || 0;
  function drawOntology() {
    const box = $('s_onto'), st = S.state;
    box.hidden = !S.id || !tableCount();
    if (box.hidden || S.building) return;
    if (!st) {
      const note = h('input', {type: 'text', maxlength: 300, placeholder: tx('simple.onto_note_hint'), 'aria-label': tx('simple.onto_note')});
      box.replaceChildren(h('h2', {}, tx('simple.onto_first')), h('p', {class: 'sub'}, tx('simple.onto_why')),
        h('div', {class: 'line'}, note, h('button', {type: 'button', class: 'main', onclick: () => build(note.value)}, tx('simple.onto_build'))));
      return;
    }
    const sure = st.links.filter(l => l.checked), unsure = st.links.filter(l => !l.checked), fresh = tableCount() > st.tables.length;
    const more = h('details', {ontoggle: () => more.open && graph(more.querySelector('.graph'))}, h('summary', {}, tx('simple.onto_see')), h('div', {class: 'graph'}),
      st.links.length ? h('ul', {class: 'list'}, st.links.slice(0, 200).map(l => h('li', {}, h('span', {}, tx('simple.link', {a: l.from, b: l.to, x: l.child === l.parent ? l.child : l.child + ' = ' + l.parent})),
        h('span', {class: 'sub'}, l.checked ? tx('simple.link_ok') + (l.overlap == null ? '' : ' · ' + tx('simple.match', {n: num(l.overlap)})) : tx('simple.link_maybe'))))) : null);
    box.replaceChildren(h('div', {class: 'line'}, h('b', {}, tx('simple.onto')),
      S.graphs.length > 1 ? select(tx('simple.onto'), S.graphs.map(g => [g.id, g.name]), S.graph, useGraph) : h('span', {}, (S.graphs[0] || {}).name || ''),
      h('span', {class: 'sub'}, tx('simple.onto_sum', {n: st.tables.length, m: sure.length}) + (unsure.length ? tx('simple.onto_unsure', {n: unsure.length}) : '')),
      h('button', {type: 'button', class: 'link', onclick: () => again.hidden = !again.hidden}, (editable() ? tx('simple.onto_more') : tx('simple.onto_new')))));
    const note = h('input', {type: 'text', maxlength: 300, placeholder: tx('simple.onto_note_hint'), 'aria-label': tx('simple.onto_note')});
    const again = h('div', {class: 'line'}, note, h('button', {type: 'button', class: 'main', onclick: () => build(note.value)}, (editable() ? tx('simple.onto_update') : tx('simple.onto_build'))));
    again.hidden = !(fresh && editable());
    if (!again.hidden) box.append(h('p', {class: 'sub'}, tx('simple.onto_changed')));
    box.append(again, more);
  }
  async function graph(box) {
    if (!box || box.dataset.done || typeof echarts === 'undefined') return;
    box.dataset.done = '1';
    const g = await call('/api/graph/' + encodeURIComponent(S.graph));
    if (g.error || !box.isConnected) { box.hidden = true; return; }
    const label = Object.fromEntries((S.state ? S.state.tables : []).map(t => [t.table.toLowerCase(), t.label]));
    const name = n => label[((n.tables || [])[0] || '').toLowerCase()] || n.name || n.id, few = g.nodes.length <= 40;
    const chart = echarts.init(box);
    chart.setOption({tooltip: {formatter: x => echarts.format.encodeHTML(x.data.tip || '')}, series: [{type: 'graph', layout: 'force', roam: true, draggable: true,
      force: {repulsion: few ? 420 : 140, edgeLength: few ? 130 : 60}, label: {show: few, position: 'right', color: '#1f2d3d', fontSize: 14}, symbolSize: few ? 26 : 12, itemStyle: {color: '#4A5FF3'},
      emphasis: {label: {show: true}}, data: g.nodes.map(n => ({id: n.id, name: name(n), tip: name(n)})),
      links: g.edges.map(e => ({source: e.s, target: e.t, tip: (e.child_key || '') + ' = ' + (e.parent_key || ''), lineStyle: e.usable ? {color: '#8b97b1', width: 2} : {color: '#d97706', type: 'dashed'}}))}]});
  }
  async function build(note) {
    if (S.building) return;
    const keep = editable() ? S.graph : '', box = $('s_onto'), line = h('p', {class: 'sub', role: 'status'}, tx('simple.onto_start')), bar = h('ul', {class: 'steps'});
    S.building = true; S.busy++;
    const body = {q: note.trim() || tx('simple.onto_ask'), source: S.id, name: keep ? '' : sourceName(S.sources.find(s => s.id === S.id)), ...(keep ? {base_graph: keep} : {})};
    const job = await call('/api/build/jobs', body);
    if (job.error) { S.building = false; say(job.error, true); drawOntology(); return; }
    BC_JOB = job.job_id;
    box.replaceChildren(h('h2', {}, tx('simple.onto_building')), line, bar, h('p', {}, h('button', {type: 'button', class: 'link', onclick: () => call('/api/build/jobs/' + job.job_id + '/cancel', {})}, tx('simple.onto_cancel'))));
    let steps = 0;
    try {
      const done = await bcFollowJob(job.job_id, ev => {
        if (ev.type === 'step') steps++;
        line.textContent = ev.type === 'tick' ? tx('simple.onto_tick', {n: steps, s: Math.round(ev.elapsed)}) : tx('simple.onto_step', {n: steps});
        // 构建过程的说明只有中文,英文界面只显示进度
        if (ev.type === 'step' && I18N.lang === 'zh') { bar.append(h('li', {}, ev.info || ev.step)); while (bar.children.length > 4) bar.firstChild.remove(); }
      });
      S.building = false; BC_JOB = ''; $('s_out').replaceChildren();
      await useGraph(done.graph_key);
    } catch (e) {
      S.building = false; BC_JOB = '';
      await refresh(); say(String(e && e.message || e), true);
    }
  }
  async function upload(files) {
    if (!files.length) return;
    if (S.building) { say(tx('simple.build_busy'), true); return; }
    const form = new FormData();
    for (const f of files) form.append('files', f);
    say(tx('simple.uploading'));
    const d = await call('/api/build/upload', form, true);
    $('s_file').value = '';
    const bad = [...(d.tables || []).filter(t => t.error).map(t => t.table + '：' + t.error), ...(d.notes || []).map(n => n.note)];
    const good = (d.tables || []).filter(t => !t.error);
    if (d.error || !good.length) { say(d.error || bad.join('；') || tx('simple.no_table'), true); return; }
    S.id = 'uploads'; S.graph = ''; saved.set('uploads'); S.pick = {}; S.last = null; $('s_q').value = ''; $('s_out').replaceChildren();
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
  // 点选的内容写成一句话:显示在记录里,也让取数依据按同样的词找到对象
  function phrase(p) {
    const m = metric(p.metric), d = m && m.dims.find(x => x.id === p.by);
    return [m ? m.name : '', p.scope, d ? byText(d.label) : '', ...(p.where || []).map(w => w.value), periodText(p.period), p.top ? (p.rank === 'asc' ? tx('simple.bottom', {n: p.top}) : tx('simple.top', {n: p.top})) : ''].filter(Boolean).join(' ');
  }
  // 与专业版的提问用同一个接口:带上所选本体,查询先过本体校验再执行
  async function ask(body, skipped) {
    if (S.abort) S.abort.abort();
    const ac = S.abort = new AbortController(), out = $('s_out'), line = h('div', {class: 'card sub', role: 'status'}, tx('simple.working'));
    out.replaceChildren(line);
    S.last = body;
    const q = body.text || phrase(body) || tx('simple.title');
    let d = null;
    try {
      const r = await fetch('/api/chat/stream', {method: 'POST', cache: 'no-store', signal: ac.signal, headers: {'Content-Type': 'application/json', 'X-DataMind-Source': S.id},
        body: JSON.stringify({q, graphs: [S.graph], history: [], cache_policy: 'bypass', nocache: 1, ...(body.text ? {} : {pick: body})})});
      if (!r.ok) d = await r.json().catch(() => ({error: tx('simple.failed')}));
      else for await (const ev of dqStreamEvents(r, ac.signal)) {
        if (ev.type === 'status') line.textContent = I18N.lang === 'zh' ? ev.text : tx('simple.working');
        else if (ev.type === 'done' || ev.type === 'error') d = ev;
      }
    } catch (_) { d = {error: tx('simple.offline')}; }
    if (ac.signal.aborted) return;
    d = d || {error: tx('simple.failed')};
    const cards = (d.results || []).map(x => ({...x, columns: dqData(x).columns, rows: dqData(x).rows.map(row => dqData(x).columns.map(c => row[c]))}));
    const list = cards.length ? cards.map((x, i) => answer(x, d, skipped, i === cards.length - 1)) : [d.clarify ? choices(d, body) : refused(d)];
    out.replaceChildren(...list);
    if (cards.length) { const p = (cards[0].explain || {}).pick; if (p) { S.pick = p; drawPick(); } cards.forEach((x, i) => chartIn(list[i], x)); }
    out.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }
  const strip = p => { const {text, unknown, choices: _c, ...pick} = p; return pick; };
  const retry = (change, skipped) => ask({...strip(S.pick), ...change}, skipped);
  function refused(d) {
    const card = h('div', {class: 'card'}, h('h2', {}, tx('simple.cannot')), h('p', {}, d.error || d.narrative || tx('simple.failed')));
    return card;
  }

  function answer(x, d, skipped, last) {
    const e = x.explain || {}, used = (d.metric_cards || []).filter(c => (x.contracts || []).includes(c.id)), p = e.pick || {};
    const m = metric(p.metric) || metric((used[0] || {}).id), range = e.range || (m && m.range), blank = !x.rows.length || x.rows.every(r => r[r.length - 1] == null);
    const head = c => m && c === m.name + '_' + m.unit ? m.name + (I18N.lang === 'en' ? ' (' + m.unit + ')' : '（' + m.unit + '）') : c;
    x.heads = e.pick && x.columns.length === 2 ? [((x.chart || {}).x || x.columns[0]), head(x.columns[1])] : x.columns.map(head);
    const card = h('div', {class: 'card'}, h('h2', {}, x.title));
    if (blank) {
      const end = range && range[1].slice(0, 7);
      card.append(h('p', {}, range ? tx('simple.empty_range', {from: range[0], to: range[1]}) : tx('simple.empty')),
        h('div', {class: 'chips'}, end && p.period ? chip(tx('simple.see', {x: end}), () => retry({period: [end, end]}), true) : null, p.period ? chip(tx('simple.all_time'), () => retry({period: null})) : null));
    } else if (x.columns.length === 1 && x.rows.length === 1) {
      card.append(h('div', {class: 'big'}, num(x.rows[0][0]), m && m.unit ? h('small', {}, m.unit) : null));
    } else {
      if (x.rows.length > 1 && x.columns.length === 2 && typeof x.rows[0][1] === 'number') card.append(h('div', {class: 'chart'}));
      const n = x.columns.map((_, i) => x.rows.some(r => typeof r[i] === 'number'));
      card.append(h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, x.heads.map((c, i) => h('th', {class: n[i] ? 'n' : ''}, c)))),
        h('tbody', {}, x.rows.slice(0, 500).map(r => h('tr', {}, r.map((v, i) => h('td', {class: n[i] ? 'n' : ''}, n[i] ? num(v) : v == null || v === '' ? tx('simple.blank') : String(v)))))))));
      if (x.rows.length > 500 || (x.data || {}).truncated) card.append(h('p', {class: 'sub'}, tx('simple.truncated', {n: Math.min(500, x.rows.length)})));
    }
    // 依据:指标口径、用到的对象,以及是否通过本体校验
    const label = Object.fromEntries(S.state.tables.map(t => [t.table.toLowerCase(), t.label])), tables = ((d.anchor || {}).used || []).map(t => label[t.toLowerCase()] || t);
    const how = [skipped && skipped.length ? tx('simple.skipped', {x: skipped.join(' ')}) : '', e.how || (m ? m.how : ''), ...(e.how || m ? [] : used.map(c => c.caliber)), e.scope || x.scope ? tx('simple.scope_used', {x: e.scope || x.scope}) : '', range ? tx('simple.covers', {from: range[0], to: range[1]}) : '',
      tables.length ? tx('simple.used', {x: tables.join(', ')}) : '', (d.steps || []).some(s => s.step === 'ontology_gate' && s.ok) ? tx('simple.gate_ok') : '',
      !(x.contracts || []).length && !e.pick ? tx('simple.model_note') : ''].filter(Boolean);
    card.append(h('div', {class: 'how'}, h('b', {}, tx('simple.how')), ...how.map(t => h('div', {}, t))));
    if (last && d.narrative && (!e.pick || (d.data_coverage || []).length || (d.evidence_issues || []).length)) card.append(h('p', {class: 'said'}, d.narrative));
    const next = [];
    if (m && last && !blank) {
      const kinds = m.dims.filter(k => k.id !== p.by && !k.id.startsWith('time:'));
      if (!/^time:/.test(p.by || '')) next.push(...m.dims.filter(k => k.id === 'time:month'));
      next.push(...kinds.filter(k => /^obj:[^:]+$/.test(k.id)).slice(0, 3), ...kinds.filter(k => k.id.startsWith('col:')).slice(0, 1));
    }
    if (next.length) card.append(h('h3', {}, tx('simple.next')), h('div', {class: 'chips'}, next.map(k => chip(byText(k.label), () => ask({...strip(p), metric: m.id, scope: p.scope || null, by: k.id, rank: null, top: null})))));
    card.append(h('details', {}, h('summary', {}, tx('simple.sql')), h('pre', {}, x.sql)));
    if (x.columns.length > 1 && !blank) card.append(h('p', {style: 'margin-top:10px'}, h('button', {type: 'button', class: 'link', onclick: () => csv(x)}, tx('simple.csv'))));
    return card;
  }
  function chartIn(card, d) {
    const box = card.querySelector('.chart');
    if (!box || typeof echarts === 'undefined') return;
    const time = d.explain ? d.explain.time : /^\d{4}(-|$)/.test(String(d.rows[0][0])), rows = time ? d.rows : d.rows.slice(0, 20), cats = rows.map(r => r[0] == null || r[0] === '' ? tx('simple.blank') : String(r[0])), flat = !time;
    if (flat) box.style.height = Math.max(180, rows.length * 30 + 60) + 'px';
    const chart = echarts.init(box), cat = {type: 'category', data: cats, inverse: flat, axisLabel: flat ? {width: 150, overflow: 'truncate'} : {}}, val = {type: 'value', scale: false};
    chart.setOption({color: ['#4A5FF3'], tooltip: {trigger: 'axis', valueFormatter: num}, grid: {left: 12, right: 52, top: 16, bottom: 12, containLabel: true},
      xAxis: flat ? val : cat, yAxis: flat ? cat : val, series: [{type: time && rows.length > 12 ? 'line' : 'bar', name: d.heads[1], data: rows.map(r => r[1]), barMaxWidth: 36}]});
    addEventListener('resize', () => box.isConnected && chart.resize());
  }
  function csv(d) {
    // 以 = + - @ 开头的文字在表格软件里会被当成公式执行,前面加一个单引号
    const cell = v => { let s = v == null ? '' : String(v); if (typeof v === 'string' && /^[=+\-@\t\r]/.test(s)) s = "'" + s; return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    const url = URL.createObjectURL(new Blob(['\ufeff' + [d.heads, ...d.rows].map(r => r.map(cell).join(',')).join('\r\n')], {type: 'text/csv;charset=utf-8'}));
    const a = h('a', {href: url, download: d.title.replace(/[\\/:*?"<>|]/g, '_') + '.csv'});
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function choices(d, body) {
    const why = d.clarify.why, p = d.clarify.pick, m = metric(p.metric), card = h('div', {class: 'card'}), known = [];
    S.pick = p;
    if (m) known.push(m.name);
    const dim = (m ? [m] : metrics()).flatMap(x => x.dims).find(x => x.id === p.by);
    if (dim) known.push(byText(dim.label));
    if (p.period) known.push(periodText(p.period));
    if (p.top) known.push(p.rank === 'asc' ? tx('simple.bottom', {n: p.top}) : tx('simple.top', {n: p.top}));
    const unknown = p.unknown || [];
    const range = why === 'range' ? d.clarify.range : null, end = range && range[1].slice(0, 7);
    card.append(h('h2', {}, tx('simple.ask_' + (range ? 'period' : ['scope', 'period', 'by', 'words'].includes(why) ? why : 'metric'))));
    if (known.length) card.append(h('p', {class: 'sub'}, tx('simple.understood', {x: known.join(' · ')})));
    if (unknown.length) card.append(h('p', {class: 'sub'}, tx('simple.not_found', {x: unknown.map(w => '“' + w + '”').join(' ')})));
    const chips = [];
    if (range) {
      card.append(h('p', {}, tx('simple.empty_range', {from: range[0], to: range[1]})));
      chips.push(chip(tx('simple.see', {x: end}), () => retry({period: [end, end]}), true), chip(tx('simple.all_time'), () => retry({period: null}), true));
    } else if (why === 'scope') for (const s of d.clarify.scopes || (m ? m.scopes.map(x => x.name) : [])) chips.push(chip(s, () => retry({scope: s}, unknown), true));
    else if (why === 'metric') {
      const pool = (p.choices || []).length ? p.choices.map(metric).filter(Boolean) : p.by ? listed().filter(x => !x.count && x.dims.some(k => k.id === p.by)) : listed();
      for (const x of pool.slice(0, 14)) chips.push(chip(x.name, () => retry({metric: x.id}, unknown), true));
    } else if (why === 'period') chips.push(chip(tx('simple.all_time'), () => retry({period: null}, unknown), true));
    else if (m) {
      for (const x of m.dims.filter(x => x.id !== p.by).slice(0, 14)) chips.push(chip(byText(x.label), () => retry({by: x.id}, unknown), true));
      if (unknown.length) chips.push(chip(tx('simple.ignore', {x: unknown.join(' ')}), () => retry({}, unknown)));
    }
    card.append(h('div', {class: 'chips'}, chips));
    if (editable()) card.append(h('p', {class: 'sub', style: 'margin-top:12px'}, tx('simple.missing') + ' ', h('button', {type: 'button', class: 'link', onclick: () => $('s_mine').scrollIntoView({behavior: 'smooth'})}, tx('simple.add'))));
    return card;
  }
  // ── 自己的数据 ──
  function drawMine() {
    const box = $('s_mine'), st = S.state;
    box.hidden = !(st && editable());
    if (box.hidden) return;
    const f = st, own = metrics().filter(m => !m.count);
    box.replaceChildren(h('h2', {}, own.length ? tx('simple.own_title') : tx('simple.own_first')),
      own.length ? h('ul', {class: 'list'}, own.map(m => h('li', {}, h('span', {}, h('b', {}, m.name), ' ', h('span', {class: 'sub'}, m.how)),
        m.own ? h('button', {type: 'button', class: 'link', 'aria-label': tx('simple.remove') + ' ' + m.name, onclick: () => remove(m)}, tx('simple.remove')) : null))) : h('p', {class: 'sub'}, tx('simple.own_hint')),
      h('h3', {}, tx('simple.add')), f.numbers.length ? form(f.numbers) : h('p', {class: 'sub'}, tx('simple.no_numbers')));
  }
  async function remove(m) {
    const d = await call('/api/metric/status', {graph: S.graph, metric: m.id, status: 'deprecated', reason: tx('simple.removed_reason')});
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
      const d = await call('/api/metric/define', {graph: S.graph, lang: I18N.lang, name: name.value, unit: unit.value, table: v.table, col: v.col, agg: v.agg, time: v.time || null, only: v.only ? {col: v.only, values: v.values} : null});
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
  addEventListener('datamind:langchange', async () => { drawSources(); if (S.building) return; await refresh(); if (S.last && S.state && $('s_out').children.length) ask(S.last); });
  (async () => { await loadSources(); if (S.sources.length) await refresh(); else say(tx('simple.none')); })();
})();
