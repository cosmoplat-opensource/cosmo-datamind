/* 首页(DR-253):概览、趋势、待处理事项、最近提问和近 7 天问数。
   数字全部取自已有接口,本页不另算口径;某一项读取失败只影响它自己那一行。 */
let HOME_REQUEST = 0;
const HOME_KPI_PAGE = {tables: 'catalog', rows: 'catalog', metrics: 'metrics', objects: 'graph', links: 'review'};
const homeLink = (page, text) => `<a href="#${page}">${esc(text)}</a>`;

async function home() {
  const request = ++HOME_REQUEST, current = () => request === HOME_REQUEST;
  homeRecent();
  homeSide(current);
  const d = await J('/api/overview');
  if (!current()) return;
  if (d.error || !d.kpi) {                       // 后端故障时 d.kpi 为空,在取值之前返回
    $('#kpis').innerHTML = '<div class="kpi" style="grid-column:1/-1"><div class="l bad">' + esc(d.error || tx('home.unavailable')) + '</div></div>';
    return;
  }
  const k = d.kpi;
  $('#kpis').innerHTML = [['tables', k.tables], ['rows', k.rows.toLocaleString()], ['metrics', k.metrics], ['objects', k.objects], ['links', k.links]]
    .map(([l, n]) => `<a class="kpi" href="#${HOME_KPI_PAGE[l]}"><div class="n">${n}</div><div class="l" data-i18n="home.kpi.${l}">${tx('home.kpi.' + l)}</div></a>`).join('');
  appOverviewCharts(d);
}

async function homeSide(current) {
  const names = ['engine', 'review', 'metrics', 'actions', 'quality', 'week', 'watch'];
  const urls = ['/api/ont/runtimes', '/api/ont/review', '/api/metrics', '/api/actions', '/api/quality', '/api/qa/health?days=7', '/api/watch?graphs=' + encodeURIComponent(((window.APP_DATA?.context || {}).graphs || []).join(','))];
  $('#home_todo').innerHTML = $('#home_week').innerHTML = `<div class="muted">${tx('common.loading')}</div>`;
  // 没有本体时评审和指标都没有内容,不去请求
  const none = window.APP_DATA?.context && !(APP_DATA.context.graphs || []).length, skip = ['/api/ont/review', '/api/metrics'];
  const values = await Promise.all(urls.map(url => none && skip.includes(url) ? {} : J(url).catch(() => ({error: tx('home.unread')}))));
  if (!current()) return;
  const d = Object.fromEntries(names.map((name, i) => [name, values[i] || {error: tx('home.unread')}]));
  const names_ = (window.APP_DATA?.context || {}).graph_names || {};
  $('#home_scope').textContent = d.review.graph ? tx('home.scope', {name: names_[d.review.graph] || d.review.graph}) : '';
  homeTodo(d);
  homeWeek(d.week);
}

// 每项给出数量和处理它的页面;数量为 0 的不列。没有本体时,评审和指标两项无从谈起,只提示先建本体
function homeTodo(d) {
  const graphs = (window.APP_DATA?.context || {}).graphs || [], items = [], failed = [];
  const add = (source, page, n, text) => { if (source.error) failed.push(page); else if (n) items.push([page, text]); };
  if (d.engine.current_ready === false) items.push(['enginecfg', tx('home.todo.engine')]);
  if (!graphs.length) items.push(['build', tx('home.todo.build')]);
  else {
    const c = d.review.counts || {}, open = Object.values(d.metrics).flat().filter(m => m && mStatus(m) === 'candidate').length;
    add(d.review, 'review', c.pending, tx('home.todo.relations', {n: c.pending}));
    add(d.review, 'review', c.obj_candidate, tx('home.todo.objects', {n: c.obj_candidate}));
    add(d.metrics, 'metrics', open, tx('home.todo.metrics', {n: open}));
  }
  if (d.watch) add(d.watch, 'watch', d.watch.alerts, tx('home.todo.watch', {n: d.watch.alerts}));
  const errors = (d.quality.levels || {}).error, week = d.week.feedback || {};
  add(d.quality, 'quality', errors, tx('home.todo.quality', {n: errors}));
  add(d.actions, 'actioncenter', d.actions.pending, tx('home.todo.actions', {n: d.actions.pending}));
  add(d.week, 'qahealth', week.open, tx('home.todo.feedback', {n: week.open}));
  $('#home_todo').innerHTML = (items.length ? `<ul class="home-list">${items.map(([page, text]) => `<li>${homeLink(page, text)}</li>`).join('')}</ul>`
    : failed.length ? '' : `<div class="muted">${tx('home.todo.none')}</div>`)
    + (failed.length ? `<div class="muted" role="alert">${esc(tx('home.todo.failed', {pages: [...new Set(failed)].map(p => tx('nav.' + p)).join(tx('metric.sep'))}))}</div>` : '');
}

function homeWeek(d) {
  const out = $('#home_week');
  if (d.error) { out.innerHTML = `<div class="muted" role="alert">${esc(d.error)}</div>`; return; }
  if (!d.total) { out.innerHTML = `<div class="muted">${tx('home.week.none')}</div>`; return; }
  const s = d.states, known = d.total - s.unrecorded - s.aborted;
  const rows = [['answered', s.answered], ['partial', s.partial], ['unanswered', s.unanswered], ['awaiting_choice', s.awaiting_choice]].filter(([, n]) => n);
  out.innerHTML = `<div class="home-big">${esc(known)} <small>${tx('home.week.asked')}</small></div><ul class="home-list">`
    + rows.map(([k, n]) => `<li><span>${tx('qa.state.' + k)}</span><b>${esc(n)}</b></li>`).join('') + `</ul>${homeLink('qahealth', tx('home.week.more'))}`;
}

function homeRecent() {
  const rows = dqAllConv().slice(0, 5);
  $('#home_recent').innerHTML = rows.length ? `<ul class="home-list">${rows.map(c =>
    `<li><button type="button" class="home-q" onclick="homeOpen(${jsAttr(c.id)})">${esc(c.title || tx('qa.history_untitled'))}</button><small class="muted">${esc(dqHistoryTime(c.ts))}</small></li>`).join('')}</ul>`
    : `<div class="muted">${tx('home.recent.none')}</div>`;
}
function homeOpen(id) { goPage('chat'); location.hash = 'chat'; dqOpen(id); }

function homeAsk(event) {
  event.preventDefault();
  const q = $('#home_q').value.trim();
  if (!q) { $('#home_q').focus(); return; }
  $('#home_q').value = '';
  goPage('chat'); location.hash = 'chat';
  dqNew();
  dqAskEg(q);
}

// 侧栏分组的折叠状态按浏览器保存
const NAV_FOLDED = 'datamind_nav_folded';
// 展开还是收起也告诉读屏软件
function navFoldState() { document.querySelectorAll('.nav-group').forEach(g => g.querySelector('.gh').setAttribute('aria-expanded', String(!g.classList.contains('collapsed')))); }
function dqGroup(gh) {
  gh.parentElement.classList.toggle('collapsed');
  navFoldState();
  const folded = [...document.querySelectorAll('.nav-group.collapsed')].map(g => g.dataset.g);
  try { localStorage.setItem(NAV_FOLDED, JSON.stringify(folded)); } catch (_) {}
}
(() => {
  let folded = ['robotics'];                    // 没有保存过时只收起机器人一组
  try { folded = JSON.parse(localStorage.getItem(NAV_FOLDED) || '["robotics"]'); } catch (_) {}
  if (Array.isArray(folded)) document.querySelectorAll('.nav-group').forEach(g => g.classList.toggle('collapsed', folded.includes(g.dataset.g)));
  navFoldState();
})();
