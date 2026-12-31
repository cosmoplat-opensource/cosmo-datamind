/* Shared database selection. Each browser retains its own selection; the server DB is immutable. */
window.APP_DATA = {id: 'demo', context: null, ready: false, draft: null};

function appSourceId() { return window.APP_DATA.id; }
function appSourceStorageKey() { return appSourceId() === 'demo' ? 'dq_convs' : 'dq_convs:' + appSourceId(); }
function appRequestOptions(url, options) {
  const out = {...(options || {})};
  if (String(url).startsWith('/api/')) {
    const headers = new Headers(out.headers || {});
    if (appSourceId() && !headers.has('X-DataMind-Source')) headers.set('X-DataMind-Source', appSourceId());
    out.headers = headers;
  }
  return out;
}
/* 页面卸载(刷新、后退)时中止仍在进行的请求:中止是可捕获的 AbortError;否则 WebKit 会把被打断的请求
   报成未捕获的“access control checks”错误。自带 signal 的请求(如流式问数)沿用调用方的中止逻辑。 */
const APP_CAN_ABORT = typeof AbortController === 'function' && typeof addEventListener === 'function';   // 无此 API 的环境(如脚本测试沙箱)照常请求
let APP_UNLOAD = APP_CAN_ABORT ? new AbortController() : null;
if (APP_CAN_ABORT) {
  addEventListener('pagehide', () => APP_UNLOAD.abort());
  addEventListener('pageshow', () => { if (APP_UNLOAD.signal.aborted) APP_UNLOAD = new AbortController(); });   // 从往返缓存恢复后重新可用
}
function appFetch(url, options) {
  const opts = appRequestOptions(url, options);
  if (APP_UNLOAD && !opts.signal) opts.signal = APP_UNLOAD.signal;
  return fetch(url, opts);
}

async function appRequestDeadline(read, signal, timeoutMs) {
  const parent = signal || APP_UNLOAD?.signal;
  const abort = new AbortController();
  const cancel = () => abort.abort(parent.reason);
  if (parent?.aborted) cancel();
  else parent?.addEventListener('abort', cancel, {once: true});
  const timeout = new DOMException('请求超时。', 'TimeoutError');
  const timer = setTimeout(() => abort.abort(timeout), timeoutMs);
  try {
    return await read(abort.signal);
  } catch (error) {
    throw abort.signal.reason === timeout ? timeout : error;
  } finally {
    clearTimeout(timer);
    parent?.removeEventListener('abort', cancel);
  }
}

function appGraphInitialLayout(graph) {
  const select=document.getElementById('g_layout');
  if(select && !select.dataset.userSelected)select.value=graph.nodes.length>120?'force':'dagre';
}

function appSourceChange(id) {
  if (!id || id === appSourceId()) return;
  if (typeof BC_BUSY !== 'undefined' && BC_BUSY) {
    document.getElementById('app_source').value = appSourceId();
    toast(tx('side.source_busy'), false);
    return;
  }
  appSaveDraft();
  try { localStorage.setItem('datamind_source', id); } catch (_) {}
  // A new document prevents late queries, charts or worker streams from the previous source
  // updating the current page. Saved question history remains in its source-specific storage.
  const url = new URL(location.href);
  url.searchParams.set('source', id);
  location.assign(url.href);
}

function appSaveDraft() {
  const fields={};
  for (const id of ['sd_q','vz_sql','vz_title','vz_board_name','bc_name','bc_q','bc_workload','bc_cq','chat_q','sq_q']) {
    const el=document.getElementById(id); if(el)fields[id]=el.value;
  }
  const draft={fields, vizSource:document.getElementById('vz_src')?.value, sqlSource:document.getElementById('sd_src')?.value,
    board:typeof VZ_BOARD!=='undefined'?VZ_BOARD:[]};
  try { sessionStorage.setItem('datamind_draft:'+appSourceId(),JSON.stringify(draft)); } catch (_) {}
}

function appRestoreDraft() {
  let draft=null;
  try { draft=JSON.parse(sessionStorage.getItem('datamind_draft:'+appSourceId())||'null'); } catch (_) {}
  window.APP_DATA.draft=draft;
  if(!draft || typeof draft.fields!=='object')return;
  for(const [id,value] of Object.entries(draft.fields)) {
    if(!['sd_q','vz_sql','vz_title','vz_board_name','bc_name','bc_q','bc_workload','bc_cq','chat_q','sq_q'].includes(id))continue;
    const el=document.getElementById(id); if(el&&typeof value==='string')el.value=value;
  }
  if(typeof VZ_BOARD!=='undefined' && Array.isArray(draft.board))VZ_BOARD=draft.board;
}

// 侧栏数据库下拉与状态行;切换界面语言时按同一份数据重画(DR-207)
let APP_SOURCE_VIEW = null;
function appSourceStatus() {
  const select = document.getElementById('app_source'), status = document.getElementById('app_source_status');
  const view = APP_SOURCE_VIEW;
  if (!view || !select || !status) return;
  status.removeAttribute('data-i18n');
  if (!view.ready) {
    status.textContent = view.error || tx('side.source_failed');
    select.innerHTML = `<option value="">${tx('side.source_unavailable')}</option>`;
    return;
  }
  const context = window.APP_DATA.context, value = select.value;
  select.innerHTML = view.ready.map(s => `<option value="${esc(s.id)}">${tx('side.source_option', {name: esc(sourceLabel(s, view.ready)), tables: s.tables})}</option>`).join('');
  if (value) select.value = value;
  status.textContent = tx('side.source_status', {tables: context.tables, graphs: context.graphs.length})
    + (view.replaced ? tx('side.source_replaced') : '');
}

async function appSourceInit() {
  const select = document.getElementById('app_source');
  const status = document.getElementById('app_source_status');
  try {
    // Bootstrap is independent of a stale saved source, so removed connections remain recoverable.
    const response = await fetch('/api/build/sources');
    const data = await response.json();
    if (!response.ok || !Array.isArray(data.sources)) throw new Error(data.error || tx('side.source_list_failed'));
    const ready = data.sources.filter(s => s.kind === 'sqlite' && s.ready);
    window.APP_DATA.sources=ready;
    if (!ready.length) throw new Error(tx('side.source_none'));
    let wanted = new URL(location.href).searchParams.get('source');
    if (!wanted) { try { wanted = localStorage.getItem('datamind_source'); } catch (_) {} }
    const source = ready.find(s => s.id === (wanted || 'demo')) || ready[0];
    window.APP_DATA.id = source.id;
    const context = await J('/api/data/context');
    if (context.error) throw new Error(context.error);
    window.APP_DATA.context = context;
    window.APP_DATA.ready = true;
    APP_SOURCE_VIEW = {ready, replaced: !!(wanted && wanted !== source.id), error: ''};
    appSourceStatus();
    select.value = source.id; select.disabled = false; select.title = sourceName(source);
    if (wanted && wanted !== source.id) {
      toast(tx('side.source_switched', {name: sourceName(source)}), false);
    }
    try { localStorage.setItem('datamind_source', source.id); } catch (_) {}
    if (typeof BC !== 'undefined') { BC.src = source.id; BC.srcName = source.name; }
    if(source.id!=='demo') {
      for(const id of ['sd_q','vz_sql']){const el=document.getElementById(id);if(el)el.value='';}
    }
    appRestoreDraft();
    if (source.id !== 'demo' && typeof DQ_DS !== 'undefined') {
      DQ_DS.graphs = context.default_graph ? [context.default_graph] : [];
      DQ_DS.graphNames = context.default_graph ? [(context.graph_names || {})[context.default_graph] || context.default_graph] : [];
    }
    // Copy identifiable legacy history to the new bucket; keep the original record untouched.
    if(source.id!=='demo') {
      try {
        const old=JSON.parse(localStorage.getItem('dq_convs')||'[]'),current=JSON.parse(localStorage.getItem(appSourceStorageKey())||'[]');
        if(Array.isArray(old)&&Array.isArray(current)) {
          const ids=new Set(current.map(c=>c.id));
          const owned=old.filter(c=>{const keys=c.scope?.graphs||[];return keys.length&&keys.every(k=>context.graphs.includes(k))&&!ids.has(c.id);});
          if(owned.length)localStorage.setItem(appSourceStorageKey(),JSON.stringify([...current,...owned]));
        }
      }catch(_){}
    }
    return true;
  } catch (error) {
    window.APP_DATA.id = ''; window.APP_DATA.ready = false;
    APP_SOURCE_VIEW = {ready: null, replaced: false, error: error.message || ''};
    appSourceStatus();
    select.disabled = true;
    return false;
  }
}

// 首页两张趋势图来自本体登记的指标(服务端按来源表与单位分组、按月计算);
// 图谱没有可计算的指标时,改为展示各表记录数与字段数。
// 纵轴用「万、亿」或 K、M 缩写,完整数值在提示框里
const appCompact = v => new Intl.NumberFormat(I18N.lang === 'en' ? 'en' : 'zh-CN', {notation: 'compact', maximumFractionDigits: 1}).format(v);
const appValueAxis = () => ({type: 'value', ...AX, axisLabel: {...(AX.axisLabel || {}), formatter: appCompact}});
function appOverviewCharts(data) {
  const charts = data.charts || [], rows = data.table_distribution || [];
  const colors = ['#4A5FF3', '#4ade80', '#f59e0b'];
  [['#c_trend', 'home_trend_title'], ['#c_prod', 'home_prod_title']].forEach(([selector, title], i) => {
    const chart = charts[i];
    document.getElementById(title).removeAttribute('data-i18n');   // 标题改由数据决定,切换语言时不再被换回占位文字
    if (chart && (chart.rows || []).length) {
      document.getElementById(title).textContent = chart.title;
      mk($(selector), {grid:{top:30,left:12,right:20,bottom:30,containLabel:true},legend:{textStyle:{color:'#64748b'}},tooltip:{trigger:'axis'},
        xAxis:{type:'category',data:chart.rows.map(r=>r.m),...AX},yAxis:appValueAxis(),
        series:chart.series.map((name, j) => ({name, type:j ? 'line' : (i ? 'line' : 'bar'), areaStyle:i && !j ? {opacity:.15} : undefined,
          data:chart.rows.map(r=>r[name] ?? null), itemStyle:{color:colors[(i + j) % colors.length]}}))});
      return;
    }
    const field = i ? 'cols' : 'rows';
    document.getElementById(title).textContent = tx(i ? 'home.chart.cols' : 'home.chart.rows');
    mk($(selector), {grid:{top:20,left:12,right:20,bottom:12,containLabel:true},tooltip:{trigger:'axis'},
      xAxis:{type:'category',data:rows.map(r=>r.cn||r.name),axisLabel:{rotate:35,fontSize:11}},
      yAxis:appValueAxis(),series:[{type:'bar',data:rows.map(r=>r[field]),itemStyle:{color:colors[i]}}]});
  });
}

function appMetricChart(el, data) {
  const rows = data.data.rows || [], cols = data.data.columns || [];
  if (!rows.length) { el.textContent = tx('side.no_rows'); return; }
  const time = cols.find(c=>c!==data.metric);
  if (!time) {
    const chart=echarts.getInstanceByDom(el); if(chart)chart.dispose();
    el.innerHTML=`<div style="padding:40px;text-align:center"><div class="muted">${esc(data.metric)}</div><div style="font-size:32px;font-weight:700">${cell(rows[0][data.metric])}</div><div class="muted">${esc(data.unit||'')}</div></div>`;
    return;
  }
  mk(el,{grid:{top:28,left:60,right:20,bottom:30},tooltip:{trigger:'axis'},
    xAxis:{type:'category',data:rows.map(r=>r[time]),...AX},yAxis:{type:'value',...AX},
    series:[{name:data.metric,type:'line',data:rows.map(r=>r[data.metric]),itemStyle:{color:'#4A5FF3'}}]});
}
/* 数据源下拉项的显示名:与列表里其他数据源重名时附上文件名(仍相同则附连接编号),
   否则两个同名数据库在下拉框里无法区分,选中的未必是想要的那个(DR-161)。 */
// 主库是使用者自己的文件时,服务端另给 file,名称按界面语言拼(DR-237)
function sourceName(s) { return s.file ? tx('side.source_main', {file: s.file}) : s.builtin && s.id === 'uploads' ? tx('side.source_uploads') : String(s.name || s.id || ''); }
function sourceLabel(s, all) {
  const name = sourceName(s);
  const peers = (all || []).filter(x => x !== s && sourceName(x) === name);
  if (!peers.length) return name;
  const base = x => String(x.path || '').split(/[\\/]/).pop();
  const hint = base(s) && !peers.some(x => base(x) === base(s)) ? base(s) : s.id;
  return `${name}（${hint}）`;
}
Object.assign(window, {sourceLabel, appSourceStatus, appSourceId, appSourceStorageKey, appRequestOptions, appFetch, appSourceChange, appSourceInit});
