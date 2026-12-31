/* 深度问数会话状态：区分本次实时分析与历史回放，历史记录只读、续问自动分支。 */
window.DQ_VIEW_MODE = 'new';
// 浏览器只保存部分结果行。服务端查询上限与本地回放上限分别记录。
const DQ_HIST_ROWS = 2000;
let leftLiveChat = false;

function dqStoredResult(result) {
  const { title, result_id, sql, chart } = result;
  const data = dqData(result), rows = data.rows;   // 个别结果没有 data(取数被拦截等),按空结果保存,不让整轮对话存不下来
  const saved = {
    title, result_id, sql, chart,
    data: {
      columns: data.columns,
      rows: rows.slice(0, DQ_HIST_ROWS),
      total_rows: rows.length,
      truncated: data.truncated,
      truncated_cells: data.truncated_cells,
    },
  };
  // 历史页展示查询时的检查记录，排除规则内部用于诊断的原始数据。
  if (Array.isArray(result.quality_checks)) {
    saved.quality_checks = result.quality_checks.map(({ name, version, field, path, rows, state, checked_at }) =>
      ({ name, version, field, path, rows, state, checked_at }));
  }
  return saved;
}

function dqRowSummary(data) {
  data = dqData({ data });
  const shown = data.rows.length;
  const returned = Number.isSafeInteger(data.total_rows) && data.total_rows > shown ? data.total_rows : shown;
  const notes = [data.truncated ? tx('qa.hist.first', {n: returned}) : String(returned)];
  if (returned > shown) notes.push(tx('qa.hist.kept', {n: shown}));
  if (data.truncated_cells > 0) notes.push(tx('qa.hist.cells', {n: data.truncated_cells}));
  return notes.join(' · ');
}

function dqLeaveChat() {
  leftLiveChat = true;
  dqRenderHist();
}

function dqAllConv() {
  try {
    const records=JSON.parse(localStorage.getItem(typeof appSourceStorageKey === 'function' ? appSourceStorageKey() : 'dq_convs') || '[]');
    if(!Array.isArray(records))return [];
    if(window.APP_DATA?.ready)return records.filter(c=>{
      if(c.sourceId)return c.sourceId===appSourceId();
      const keys=c.scope?.graphs||[];
      return !keys.length || keys.every(k=>APP_DATA.context.graphs.includes(k));
    });
    return records;
  }
  catch (_) { return []; }
}

function dqHistoryTime(ts) {
  if (!ts) return tx('qa.history_old');
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return tx('qa.history_old');
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function dqSaveConv(conv) {
  conv = conv || DQ_CONV;
  if (!conv) return;
  if (!conv.scope) conv.scope = dqScopeSnapshot();
  if(typeof appSourceId==='function')conv.sourceId=appSourceId();
  conv.ts = Date.now();
  let all = dqAllConv().filter(c => c.id !== conv.id);
  all.unshift(conv);
  all = all.slice(0, 30);
  try {
    localStorage.setItem(typeof appSourceStorageKey === 'function' ? appSourceStorageKey() : 'dq_convs', JSON.stringify(all));
    $('#dq_save_warning').hidden = true;
  } catch (_) {
    $('#dq_save_warning').hidden = false;
  }
  dqRenderHist();
}

function dqRenderHist() {
  const all = dqAllConv();
  // 本次停留期间隐藏正在进行的分析。离开问数页后，可从历史栏打开已保存的轮次。
  const visible = all.filter(c => !(window.DQ_VIEW_MODE === 'live' && !leftLiveChat && DQ_CONV && c.id === DQ_CONV.id));
  $('#dq_hist').innerHTML = visible.length ? visible.map(c => {
    const selected = window.DQ_VIEW_MODE === 'history' && DQ_CONV && c.id === DQ_CONV.id;
    return `<div class="it ${selected ? 'on' : ''}" onclick="dqOpen(${esc(JSON.stringify(c.id))})">`
      // 标题是独立的按钮(点击冒泡到整行打开记录),删除按钮与它并列,不嵌在另一个可交互元素里
      + `<button type="button" class="t"${selected ? ' aria-current="true"' : ''}>${esc(c.title || tx('qa.history_untitled'))} <small class="muted">· ${esc(dqHistoryTime(c.ts))}</small></button>`
      + `<button type="button" class="del" title="${tx('qa.delete')}" aria-label="${tx('qa.delete_record')}" onclick="event.stopPropagation();dqDelConv(${esc(JSON.stringify(c.id))})">✕</button></div>`;
  }).join('') : `<div class="muted" style="padding:8px 6px">${tx('qa.history_empty')}</div>`;
}

function dqDelConv(id) {
  const all = dqAllConv().filter(c => c.id !== id);
  try { localStorage.setItem(typeof appSourceStorageKey === 'function' ? appSourceStorageKey() : 'dq_convs', JSON.stringify(all)); } catch (_) {}
  if (DQ_CONV && DQ_CONV.id === id) dqNew();
  else dqRenderHist();
}

function dqOpen(id) {
  const c = dqAllConv().find(x => x.id === id);
  if (!c) return;
  $('#dq_save_warning').hidden = true;
  dqAbort();
  dqRestoreScope(c);
  DQ_CONV = c;
  window.DQ_VIEW_MODE = 'history';
  CHAT_HIST = c.turns.map(t => ({q: t.q, summary: (t.d && t.d.summary) || ''}));
  $('#dqv_deep').classList.remove('dqv-empty');
  dqMode('deep');
  const stream = $('#dq_stream');
  disposeCharts(stream);
  stream.innerHTML = '';
  c.turns.forEach(t => {
    stream.insertAdjacentHTML('beforeend', `<div class="dq-usermsg">${esc(t.q)}</div>`);
    const card = document.createElement('div');
    card.className = 'dq-card';
    stream.appendChild(card);
    dqRenderCard(card, t.q, t.d, 'history');
  });
  const last = c.turns[c.turns.length - 1];
  dqAncBar(last && last.d && last.d.anchor);
  dqRenderHist();
  stream.scrollTop = 1e9;
}

function dqBeginQuestion() {
  const fromHistory = window.DQ_VIEW_MODE === 'history';
  const inherited = fromHistory ? CHAT_HIST.slice(-2) : CHAT_HIST;
  if (fromHistory) {
    // 历史记录是只读快照。续问继承最近上下文，但写入新的会话，不覆盖原记录。
    DQ_CONV = null;
    disposeCharts($('#dq_stream'));
    $('#dq_stream').innerHTML = '';
    dqAncBar(null);
  }
  if (!DQ_CONV) {
    DQ_CONV = {id: 'c' + Math.random().toString(36).slice(2, 9), title: '', turns: [], ts: 0,
      scope: dqScopeSnapshot()};
    disposeCharts($('#dq_stream'));
    $('#dq_stream').innerHTML = '';
  }
  CHAT_HIST = inherited;
  leftLiveChat = false;
  window.DQ_VIEW_MODE = 'live';
  dqRenderHist();
  return {conv: DQ_CONV, branched: fromHistory};
}

Object.assign(window, {
  dqAllConv, dqSaveConv, dqRenderHist, dqDelConv, dqOpen, dqBeginQuestion, dqStoredResult, dqRowSummary
});
