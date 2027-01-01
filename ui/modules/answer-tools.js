/* 答案下面的工具(DR-265):切换图表、存到看板、按其他维度继续问。只用答案已有的结果和本体登记的指标,不改变答案。 */
// 这张结果能画成哪几种图:金额与比率同图的双轴图不切换;饼图只用于一列、行数少、没有负数的结果
function atTypes(result) {
  const data = dqData(result), chart = result.chart || {}, x = chart.x || data.columns[0];
  const ys = (chart.y && chart.y.length ? chart.y : data.columns.slice(1)).filter(y => y !== x);
  const numeric = ys.length && data.rows.length > 1 && ys.every(y => data.rows.some(r => typeof r[y] === 'number') && data.rows.every(r => r[y] == null || typeof r[y] === 'number'));
  if (!numeric || ys.some(y => /_pct$/.test(y)) && ys.some(y => !/_pct$/.test(y))) return [];
  const whole = ys.length === 1 && data.columns.length === 2 && !/_pct$/.test(ys[0]) && data.rows.length <= 12 && data.rows.every(r => r[ys[0]] >= 0);
  return ['line', 'bar', ...(whole ? ['pie'] : [])];
}
function atBar(result, uid, i) {
  const types = atTypes(result), now = (result.chart || {}).type || 'line';
  return `<div class="at-bar">${types.map(t => `<button type="button" class="ghost" aria-pressed="${t === now}" onclick="atSwitch(this,'${uid}',${i},'${t}')">${tx('viz.t.' + t)}</button>`).join('')}
    ${result.sql && dqData(result).columns.length > 1 ? `<button type="button" class="ghost" onclick="atPin(this,${i})">${tx('at.pin')}</button>` : ''}</div>`;
}
function atSwitch(button, uid, i, type) {
  const result = button.closest('.dq-card')._d.results[i];
  result.chart = {...(result.chart || {}), type};
  button.parentElement.querySelectorAll('[aria-pressed]').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
  dqChart(document.getElementById('dqc_' + uid + '_' + i), result);
}
// 存到名为“我的看板”的看板,没有就新建;看板打开时按保存的语句重新取数
async function atPin(button, i) {
  const result = button.closest('.dq-card')._d.results[i], data = dqData(result), chart = result.chart || {}, x = chart.x || data.columns[0];
  const card = {title: result.title || tx('at.untitled'), src: appSourceId(), sql: result.sql, type: chart.type || 'line', x, ys: chart.y && chart.y.length ? chart.y : data.columns.filter(c => c !== x)};
  const boards = await J('/api/viz/boards');
  if (!Array.isArray(boards)) return toast(boards.error || tx('at.failed'), false);
  const board = boards.find(b => b.name === tx('at.board')), charts = (board && board.charts) || [];
  if (charts.some(c => c.sql === card.sql && c.src === card.src)) return toast(tx('at.exists'), true);
  const d = await J('/api/viz/save', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id: board && board.id, name: tx('at.board'), charts: [...charts, card]})});
  if (d.error) return toast(d.error, false);
  button.textContent = tx('at.pinned'); button.disabled = true;
  if (loaded.viz) vzBoardsLoad();
  toast(tx('at.pinned_toast', {board: tx('at.board')}), true);
}
// 同一个指标换个角度问。问题由登记的指标和维度拼出,已经问过的不再列
function atNextQuestions(metrics, names, asked, en) {
  const metric = metrics.find(m => names.includes(m.name)), same = s => s.replace(/\s/g, '').toLowerCase();
  if (!metric) return [];
  const gap = d => /^[A-Za-z]/.test(d.label) ? ' ' : '', out = [];
  if (metric.range) out.push(en ? metric.name + ' by month' : '按月统计' + metric.name);
  const dims = metric.dims.filter(d => !d.id.startsWith('time:') && !/_/.test(d.label)), objects = dims.filter(d => /^obj:[^:]+$/.test(d.id)), columns = dims.filter(d => d.id.startsWith('col:'));
  for (const d of objects.slice(0, 3)) out.push(en ? `Top 5 ${d.label} by ${metric.name}` : `${metric.name}最高的前5个${gap(d)}${d.label}`);
  for (const d of columns.slice(0, 1)) out.push(en ? `${metric.name} by ${d.label}` : `按${gap(d)}${d.label}统计${metric.name}`);
  return out.filter(q => same(q) !== same(asked)).slice(0, 4);
}
async function atFollow(box, d, question) {
  const graph = ((d.answer_record || {}).graphs || (d.anchor || {}).graphs || [])[0] || (APP_DATA.context || {}).default_graph;
  const names = [...((d.answer_status || {}).computed || []), ...(d.metric_cards || []).map(m => m.name)];
  if (!box || !graph || !names.length || !(d.results || []).length) return;
  const options = await J('/api/metric/options?graph=' + encodeURIComponent(graph) + (I18N.lang === 'en' ? '&lang=en' : ''));
  if (!box.isConnected || !Array.isArray(options.metrics)) return;
  const list = atNextQuestions(options.metrics, names, question, I18N.lang === 'en');
  if (list.length) box.innerHTML = `<span class="muted fs-12">${tx('at.next')}</span> ` + list.map(q => `<button type="button" class="eg" onclick="dqAskEg(this.textContent)">${esc(q)}</button>`).join('');
}
