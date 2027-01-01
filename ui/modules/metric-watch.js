/* 指标预警页(DR-265):设定条件,按最近一个完整月份检查;触发后按维度拆开看变化来自哪里。 */
let MW = {items: null, metrics: []}, MW_SEQ = 0;
const MW_START = 10;             // 示例里的起始百分比
const mwNum = v => v == null ? '—' : Number(v).toLocaleString('en-US', {maximumFractionDigits: 2});
const mwPct = v => v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(1) + '%';
const mwLang = () => I18N.lang === 'en' ? '&lang=en' : '';
const mwRule = r => tx('watch.rule.' + r.kind, {n: mwNum(r.value)});
async function watchInit() {
  const seq = ++MW_SEQ, graphs = await graphList('watch', watchInit);
  if (!graphs || seq !== MW_SEQ) return;
  const pick = $('#mw_graph'), keep = pick.value || (APP_DATA.context || {}).default_graph;
  pick.innerHTML = graphOptions(graphs.filter(g => g.queryable !== false), g => g.name);
  if (graphs.some(g => g.id === keep)) pick.value = keep;
  await mwMetrics();             // 没有预警时要用指标名给出示例,先取指标
  await mwLoad();
}
async function mwMetrics() {
  const d = await J('/api/metric/options?graph=' + encodeURIComponent($('#mw_graph').value) + mwLang());
  if (d.error) { $('#mw_note').textContent = d.error; MW.metrics = []; } else { $('#mw_note').textContent = ''; MW.metrics = d.metrics.filter(m => m.range); }
  $('#mw_metric').innerHTML = MW.metrics.map(m => `<option value="${esc(m.id)}">${esc(m.name)}${m.unit ? ' (' + esc(m.unit) + ')' : ''}</option>`).join('');
  $('#mw_add').disabled = !MW.metrics.length;
  mwScopes();
}
function mwScopes() {
  const metric = MW.metrics.find(m => m.id === $('#mw_metric').value), scopes = (metric && metric.scopes) || [];
  $('#mw_scope_box').hidden = !scopes.length;
  $('#mw_scope').innerHTML = scopes.map(s => `<option value="${esc(s.name)}"${s.default ? ' selected' : ''}>${esc(s.name)}</option>`).join('');
}
function mwUnit() { $('#mw_unit').textContent = ['drop', 'rise'].includes($('#mw_kind').value) ? '%' : ''; }
async function mwLoad() {
  const seq = ++MW_SEQ, graphs = ((APP_DATA.context || {}).graphs || []).join(',');
  const d = await J('/api/watch?graphs=' + encodeURIComponent(graphs) + mwLang());
  if (seq !== MW_SEQ) return;
  if (d.error) { $('#mw_list').innerHTML = `<div class="muted" role="alert">${esc(d.error)}</div>`; return; }
  MW.items = d.items; mwDraw();
}
function mwDraw() {
  const items = MW.items || [], order = {alert: 0, unknown: 1, ok: 2};
  if (!items.length) {
    const chips = MW.metrics.slice(0, 3).map(m => `<button type="button" class="eg" onclick="mwFill(${jsAttr(m.id)})">${esc(m.name)} ${tx('watch.rule.drop', {n: MW_START})}</button>`).join('');
    $('#mw_list').innerHTML = `<div class="card mw-empty"><p>${tx('watch.none')}</p>${chips ? `<div class="at-next"><span class="muted fs-12">${tx('watch.try')}</span>${chips}</div>` : ''}</div>`; return;
  }
  items.sort((a, b) => order[a.state] - order[b.state]);
  $('#mw_list').innerHTML = items.map(r => `<div class="mw-item" data-state="${r.state}"><div class="mw-head"><span class="tag ${{alert: 'warn', ok: 'ok'}[r.state] || ''}">${tx('watch.state.' + r.state)}</span>
    <b>${esc(r.name || r.metric)}</b><span class="muted">${mwRule(r)}${r.scope ? ' · ' + esc(r.scope) : ''}</span><span class="grow"></span>
    ${r.month ? `<button type="button" class="ghost" aria-expanded="false" onclick="mwWhy(this,${jsAttr(r.id)})">${tx('watch.why')}</button>` : ''}<button type="button" class="ghost" onclick="mwDelete(${jsAttr(r.id)})">${tx('watch.delete')}</button></div>
    ${r.month ? `<div class="mw-body"><div><div class="muted fs-12">${esc(r.month)}</div><div class="mw-value">${mwNum(r.current)} <small>${esc(r.unit || '')}</small></div><div class="muted fs-12">${tx('watch.change', {d: mwPct(r.change), v: mwNum(r.before)})}</div></div><div class="mw-spark" id="mws_${esc(r.id)}"></div></div>` : ''}
    ${r.message || r.reason === 'no_data' || r.reason === 'no_previous' ? `<div class="muted fs-12">${esc(r.message || tx('watch.reason.' + r.reason))}</div>` : ''}
    ${r.partial ? `<div class="muted fs-12">${tx('watch.partial', {m: esc(r.partial)})}</div>` : ''}${r.note ? `<div class="fs-12">${esc(r.note)}</div>` : ''}<div class="mw-why" hidden></div></div>`).join('');
  for (const r of items) if (r.series && r.series.length > 1) mk($('#mws_' + r.id), {animation: false, grid: {top: 6, bottom: 20, left: 8, right: 8}, tooltip: {trigger: 'axis', confine: true}, xAxis: {type: 'category', data: r.series.map(x => x[0]), ...AX, axisLabel: {...AX.axisLabel, hideOverlap: true}}, yAxis: {type: 'value', show: false, scale: true},
    series: [{name: r.name, type: 'line', data: r.series.map(x => x[1]), itemStyle: {color: '#4A5FF3'}, symbolSize: 5,
      ...(['below', 'above'].includes(r.kind) ? {markLine: {symbol: 'none', label: {show: false}, lineStyle: {color: '#b45309'}, data: [{yAxis: r.value}]}} : {})}]});
}
async function mwWhy(button, id) {
  const r = MW.items.find(x => x.id === id), box = button.closest('.mw-item').querySelector('.mw-why');
  box.hidden = !box.hidden; button.setAttribute('aria-expanded', String(!box.hidden));
  if (box.hidden) return;
  box.innerHTML = `<div class="muted">${tx('common.loading')}</div>`;
  const d = await J(`/api/watch/breakdown?graph=${encodeURIComponent(r.graph)}&metric=${encodeURIComponent(r.metric)}&month=${r.month}${r.scope ? '&scope=' + encodeURIComponent(r.scope) : ''}${mwLang()}`);
  box.innerHTML = d.error ? `<div class="muted" role="alert">${esc(d.error)}</div>` : mwWhyHTML(d);
}
function mwWhyHTML(d) {
  const top = d.dimensions.slice(0, 4);
  if (!top.length) return `<div class="muted">${tx('watch.why_none')}</div>`;
  return `<div class="muted fs-12">${tx('watch.why_note', {a: esc(d.previous), b: esc(d.month)})}${d.additive ? '' : ' ' + tx('watch.why_ratio')}</div><div class="mw-dims">` + top.map(dim => `<div><h4>${esc(dim.label)}</h4><table><tr><th>${tx('watch.th.value')}</th><th>${esc(d.previous)}</th><th>${esc(d.month)}</th><th>${tx('watch.th.delta')}</th>${d.additive ? `<th>${tx('watch.th.share')}</th>` : ''}</tr>`
    + dim.moves.map(m => `<tr><td>${m.value === '' ? `<span class="muted">${tx('watch.blank')}</span>` : esc(m.value)}</td><td>${mwNum(m.before)}</td><td>${mwNum(m.now)}</td><td>${m.delta > 0 ? '+' : ''}${mwNum(m.delta)}</td>${d.additive ? `<td>${m.share == null ? '—' : m.share.toFixed(1) + '%'}</td>` : ''}</tr>`).join('') + `</table>${dim.values > dim.moves.length ? `<div class="muted fs-12">${tx('watch.more', {n: dim.values - dim.moves.length})}</div>` : ''}</div>`).join('') + '</div>';
}
// 示例只填表单,由用户改好后自己添加
function mwFill(id) {
  $('#mw_metric').value = id; mwScopes(); $('#mw_kind').value = 'drop'; mwUnit();
  const value = $('#mw_value'); value.value = MW_START; value.focus(); value.select?.();
}
async function mwAdd() {
  const text = $('#mw_value').value.trim();
  if (!text || !Number.isFinite(+text)) { $('#mw_value').focus(); return toast(tx('watch.need_value'), false); }
  const body = {graph: $('#mw_graph').value, metric: $('#mw_metric').value, scope: $('#mw_scope_box').hidden ? null : $('#mw_scope').value, kind: $('#mw_kind').value, value: +text, note: $('#mw_note_text').value};
  const d = await J('/api/watch', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (d.error) return toast(d.error, false);
  $('#mw_value').value = $('#mw_note_text').value = ''; toast(tx('watch.added'), true); mwLoad();
}
async function mwDelete(id) {
  if (!confirm(tx('watch.delete_ask'))) return;
  const d = await J('/api/watch/delete', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id})});
  if (d.error) return toast(d.error, false);
  mwLoad();
}
async function watchRefreshLang() { if (!MW.items) return; const metric = $('#mw_metric').value; await mwMetrics(); if (MW.metrics.some(m => m.id === metric)) { $('#mw_metric').value = metric; mwScopes(); } mwLoad(); }
