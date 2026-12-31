/* 评审台(DR-107):关系表、证据展开、取值样例、筛选、批量确认与否决、分流移出的关系。
   数据来自 /api/ont/review;写操作经 rvmOpen / rvmSubmit(index.html)提交到 /api/ont/apply。 */
const RV = {data: null, filter: {pending: true, status: '', q: ''}, shown: 50, picked: new Set(), open: new Set(), samples: {}};
const RV_STATUSES = ['verified', 'asserted', 'candidate', 'inferred', 'gap', 'rejected'];
// 关系状态的名称,图谱页、评审页和构建结果共用
function rvStatusName(status) {
  const name = {verified: tx('graph.st.verified'), asserted: tx('graph.st.asserted'), candidate: tx('graph.st.candidate'), inferred: tx('graph.st.inferred'), gap: tx('graph.st.gap'), rejected: tx('graph.st.rejected')};
  return Object.hasOwn(name, status) ? name[status] : status;
}
const RV_PAGE = 50;
// rvLoad(index.html)的请求序号:连续切换图谱时只采用最后一次请求的结果,晚到的响应丢弃(DR-161)
let RV_LOAD_SEQ = 0;

// 关系在评审里的键:源->目标,同一对对象有多种关系时带 #角色(DR-114),与后端的 rel: 引用写法一致
function rvSemanticStatus(status) {
  const label = {pass: tx('graph.sem.pass'), approved: tx('graph.sem.approved'), model_supported: tx('graph.sem.model'), fail: tx('graph.sem.fail'), disputed: tx('graph.sem.disputed'), rejected: tx('graph.st.rejected')};
  if (!Object.hasOwn(label, status)) return `<span class="muted">${esc(tx('graph.sem.none'))}</span>`;
  return `<span class="tag ${['fail', 'disputed', 'rejected'].includes(status) ? 'warn' : 'ok'}">${label[status]}</span>`;
}
function rvObjectStatus(obj) {
  if (obj.confirmed) return `<span class="tag ok">${esc(tx('graph.st.asserted'))}</span>`;
  if (obj.candidate) return `<span class="tag warn">${esc(tx('graph.st.candidate'))}</span>`;
  return `<span class="muted">${esc(tx('graph.node.unconfirmed'))}</span>`;
}
function rvKey(r) { return r.s + '->' + r.t + (r.role ? '#' + r.role : ''); }
function rvPct(v) { return typeof v === 'number' && isFinite(v) ? (Math.round(v * 10) / 10) + '%' : '-'; }
function rvYes(v) { return v === true ? tx('review.yes') : v === false ? tx('review.no') : '-'; }

function rvVisible() {
  const f = RV.filter, q = f.q.trim().toLowerCase();
  return ((RV.data && RV.data.rows) || []).filter(r =>
    (!f.pending || r.pending) && (!f.status || r.status === f.status) &&
    (!q || [r.s, r.t, r.sn, r.tn, r.verb, r.role, r.child_table, r.parent_table].some(x => String(x || '').toLowerCase().includes(q))));
}

function rvRelationDetail(rd, nodes) {
  const status = `<span class="tag ${rd.status==='verified'?'ok':rd.status==='asserted'?'warn':'evt'}">${esc(rvStatusName(rd.status))}</span>`;
  const action = rd.evidence_status === 'configured' && nodes.find(n=>n.id===rd.source && n.kind==='action');
  if (action) {
    const target = nodes.find(n=>n.id===rd.target);
    return `<h3 style="padding-right:28px">${esc(action.name||rd.source)}</h3>
      <div class="step">${status} ${esc(tx('graph.rel.action'))}</div>
      <div class="step">${esc(tx('graph.rel.action_id'))}　<code>${esc(action.action_id||rd.source)}</code></div>
      <div class="step">${esc(tx('graph.rel.type'))}　${esc(rd.verb)}</div>
      <div class="step">${esc(tx('graph.rel.target'))}　${esc(target?.name||rd.target)}（${esc(rd.target)}）</div>
      <div class="step">${esc(tx('graph.rel.basis'))}　${esc(tx('graph.rel.registry'))}</div>`;
  }
  const ov=rd.overlap_pct, ovc=ov>=90?'#16a34a':ov>=60?'#d97706':'#b91c1c';
  return `<h3 style="padding-right:28px">${esc(rd.source)} —[${esc(rd.verb)}${rd.role?" · "+esc(rd.role):""}]→ ${esc(rd.target)}</h3>
    <div class="step">${status}${esc(tx('graph.rel.card'))} ${esc(rd.card||tx('graph.rel.unset'))}</div>
    <h3 style="margin-top:8px">${esc(tx('graph.rel.evidence'))}</h3>
    <div class="step">${esc(tx('graph.rel.child'))} ${esc(rd.child_key)||'-'} → ${esc(tx('graph.rel.parent'))} ${esc(rd.parent_key)||'-'}</div>
    <div class="step">${esc(tx('graph.rel.overlap'))}　${ov!=null?`<b style="color:${ovc}">${esc(ov)}%</b>`:`<span class="muted">${esc(tx('graph.rel.no_overlap'))}</span>`}</div>
    <div class="step">${esc(tx('graph.rel.sources'))}　${(rd.sources||[]).map(esc).join('、')||'-'}</div>`;
}

/* 一条关系的评审依据。纯函数:所有来自数据或模型的文本都经 esc。 */
function rvEvidenceHTML(r) {
  const ev = r.evidence || {}, rows = [];
  const add = (label, html) => rows.push(`<tr><th>${esc(label)}</th><td>${html}</td></tr>`);
  if (ev.source === 'action_registry') {
    add(tx('review.ev.basis'), tx('review.ev.registry'));
    add(tx('review.ev.target'), esc(r.tn || r.t));
  }
  if (ev.child_key || ev.parent_key) {
    add(tx('review.ev.keys'), `${esc(r.child_table || r.s)}.${esc(ev.child_key || '?')} → ${esc(r.parent_table || r.t)}.${esc(ev.parent_key || '?')}`);
  } else {
    add(tx('review.ev.keys'), '<span class="muted">'+tx('review.ev.no_keys')+'</span>');
  }
  if (ev.overlap != null) {
    const counts = ev.child_distinct != null ? tx('review.ev.counts',{n:esc(ev.child_distinct),m:ev.matched_distinct != null ? tx('review.ev.matched',{n:esc(ev.matched_distinct)}) : ''}) : '';
    add(tx('review.ev.overlap'), `${esc(rvPct(ev.overlap))}${counts}`);
  }
  if (ev.orphan_rate != null && ev.orphan_rate > 0) add(tx('review.ev.orphans'), tx('review.ev.orphan_rate',{p:esc(rvPct(ev.orphan_rate * 100))}));
  add(tx('review.ev.unique'), `${rvYes(ev.parent_unique)} / ${rvYes(ev.name_ok)}${ev.direction === 'reverse' ? tx('review.ev.reverse') : ''}`);
  if (ev.condition) add(tx('review.ev.condition'), esc(tx('review.ev.when',{x:ev.condition.column,v:ev.condition.value})));
  if (ev.valid_rows) add(tx('review.ev.valid_rows'), esc(ev.valid_rows));
  if (ev.evidence_complete === false || ev.sample_limited) {
    const sides = Object.entries(ev.sample_limited || {}).map(([k, v]) => (k === 'child' ? tx('review.ev.child') : tx('review.ev.parent')) + v).join(tx('metric.sep'));
    add(tx('review.ev.scope'), `<span class="tag warn">${tx('review.ev.incomplete')}</span> ${esc(sides || tx('review.ev.truncated'))}${ev.verified_on_sample ? tx('review.ev.on_sample') : ''}`);
  }
  if (r.note) add(tx('review.ev.note'), esc(r.note));
  if (r.why_review) add(tx('review.ev.why'), esc(r.why_review));
  if (r.reason || r.by) add(tx('review.ev.record'), esc([r.by, r.time, r.reason].filter(Boolean).join(' · ')));
  const key = rvKey(r), sm = RV.samples[key];
  let samples = `<button class="ghost" onclick="rvSamples(${jsAttr(key)})">${tx('review.ev.see_samples')}</button>`;
  if (sm === 'loading') samples = '<span class="muted">'+tx('review.ev.sampling')+'</span>';
  else if (sm && sm.error) samples = `<span class="muted">${esc(sm.error)}</span>`;
  else if (sm) {
    const list = xs => xs.length ? xs.map(x => `<code>${esc(x)}</code>`).join(' ') : '<span class="muted">'+tx('review.ev.none')+'</span>';
    samples = `<div>${tx('review.ev.in_parent')}${list(sm.matched || [])}</div><div>${tx('review.ev.not_in_parent')}${list(sm.unmatched || [])}</div><div class="muted">${tx('review.ev.sample_scope',{a:esc(sm.child || ''),b:esc(sm.parent || '')})}</div>`;
  }
  if (ev.child_key && ev.parent_key) add(tx('review.ev.samples'), samples);
  return `<table class="rv-ev">${rows.join('')}</table>`;
}

function rvRowHTML(r) {
  const key = rvKey(r), tag = r.status === 'verified' ? 'ok' : r.status === 'asserted' ? 'warn' : 'evt';
  const human = r.human_review === 'approved' ? '<span class="tag ok">'+tx('review.approved')+'</span>'
    : r.human_review === 'rejected' ? '<span class="tag evt">'+tx('graph.st.rejected')+'</span>'
    : r.pending ? '<span class="tag warn">'+tx('review.pending')+'</span>' : '<span class="muted">'+tx('review.unreviewed')+'</span>';
  const ops = r.status !== 'rejected'
    ? `<button class="ghost" onclick="rvOp('confirm_relation',${jsAttr(key)})">${tx('review.approve')}</button>
       <button class="ghost" onclick="rvOp('reject_relation',${jsAttr(key)})">${tx('review.reject')}</button>`
    : `<button class="ghost" onclick="rvOp('confirm_relation',${jsAttr(key)})">${tx('review.reconfirm')}</button>`;
  // 改动词和删除用得少,放在展开的依据下面,行内只留依据和裁决(DR-256)
  const edits = r.status === 'rejected' ? '' : `<div class="rv-edits"><button class="ghost rv-quiet" onclick="rvVerb(${jsAttr(key)},${jsAttr(r.verb)})">${tx('review.verb_edit')}</button>
       <button class="ghost rv-del" onclick="rvDelRel(${jsAttr(key)})">${tx('review.delete_rel')}</button></div>`;
  const open = RV.open.has(key);
  return `<tr class="${r.pending ? 'rv-pending' : ''}">
    <td><input type="checkbox" aria-label="${tx('review.pick')}" data-rv-pick="${esc(key)}" ${RV.picked.has(key) ? 'checked' : ''} onchange="rvPick(${jsAttr(key)},this.checked)"></td>
    <td>${esc(r.sn)} → ${esc(r.tn)}<div class="muted rv-ids">${esc(r.s)} → ${esc(r.t)}</div></td>
    <td>${esc(r.verb)}${r.role ? ` <span class="muted">· ${esc(r.role)}</span>` : ''}</td><td><span class="tag ${tag}">${esc(rvStatusName(r.status) || '-')}</span></td>
    <td>${r.overlap != null ? esc(r.overlap) + '%' : '<span class="muted">-</span>'}</td>
    <td>${rvSemanticStatus(r.semantic)}</td>
    <td>${human}</td>
    <td class="rv-ops"><button class="ghost" aria-expanded="${open}" onclick="rvToggle(${jsAttr(key)})">${open ? tx('review.hide_ev') : tx('review.show_ev')}</button> ${ops}</td></tr>`
    + (open ? `<tr class="rv-evrow"><td></td><td colspan="7">${rvEvidenceHTML(r)}${edits}</td></tr>` : '');
}

function rvAsideHTML(items) {
  if (!items || !items.length) return '';
  return `<details class="rv-aside"><summary>${tx('review.aside',{n:items.length})}</summary>
    <div class="muted">${tx('review.aside_note')}</div>
    <table><tr><th>${tx('review.col.rel')}</th><th>${tx('review.col.verb')}</th><th>${tx('review.col.decision')}</th><th>${tx('review.col.reason')}</th><th>${tx('review.col.ops')}</th></tr>${items.map(x =>
      `<tr><td>${esc(x.sn)} → ${esc(x.tn)}</td><td>${esc(x.verb)}</td>
       <td>${x.decision === 'defer' ? tx('review.deferred') : tx('review.auto_rejected')}</td><td>${esc(x.reason || '-')}</td>
       <td><button class="ghost" onclick="rvAddBack(${jsAttr(rvKey(x))},${jsAttr(x.verb)})">${tx('review.reconfirm_rel')}</button></td></tr>`).join('')}</table></details>`;
}

function rvDraw() {
  const d = RV.data, body = $('#rv_body');
  if (!d || !body) return;
  const rows = rvVisible(), shown = rows.slice(0, RV.shown), f = RV.filter;
  const picked = [...RV.picked].filter(k => rows.some(r => rvKey(r) === k));
  // “全选本页 / 取消全选”只看本页显示的行:筛选或收起后,页外仍选中的行不能让按钮误判为本页已全选
  const allShownPicked = shown.length > 0 && shown.every(r => RV.picked.has(rvKey(r)));
  const status = RV_STATUSES.map(k => `<option value="${k}" ${f.status === k ? 'selected' : ''}>${esc(rvStatusName(k))}</option>`).join('');
  body.innerHTML = `<div class="rv-bar">
     <label><input type="checkbox" ${f.pending ? 'checked' : ''} onchange="rvSetFilter('pending',this.checked)"> ${tx('review.only_pending')}</label>
     <label>${tx('review.col.status')} <select onchange="rvSetFilter('status',this.value)"><option value="">${tx('review.all')}</option>${status}</select></label>
     <input placeholder="${tx('review.filter_hint')}" value="${esc(f.q)}" oninput="rvSetFilter('q',this.value)" aria-label="${tx('review.filter_label')}">
     <span class="muted">${tx('review.shown',{a:shown.length,b:rows.length,n:d.rows.length})}</span><span style="flex:1"></span>
     <span>${tx('review.picked',{n:picked.length})}</span>
     <button class="ghost" ${picked.length ? '' : 'disabled'} onclick="rvBatch('confirm_relation')">${tx('review.approve_picked')}</button>
     <button class="ghost" ${picked.length ? '' : 'disabled'} onclick="rvBatch('reject_relation')">${tx('review.reject_picked')}</button>
     <button class="ghost" onclick="rvPickAll(${allShownPicked ? 'false' : 'true'})">${allShownPicked ? tx('review.unpick_all') : tx('review.pick_all')}</button></div>`
    + (shown.length
      ? `<table class="rv-table"><tr><th></th><th>${tx('review.col.rel')}</th><th>${tx('review.col.verb')}</th><th>${tx('review.col.status')}</th><th>${tx('review.ev.overlap')}</th><th>${tx('review.col.semantic')}</th><th>${tx('review.col.human')}</th><th>${tx('review.col.ops')}</th></tr>${shown.map(rvRowHTML).join('')}</table>`
      : `<div class="muted" style="padding:14px 4px">${d.rows.length ? tx('review.no_match') : tx('review.no_rels')}</div>`)
    + (rows.length > shown.length ? `<div style="margin:10px 0"><button class="ghost" onclick="rvMore()">${tx('review.more',{n:Math.min(RV_PAGE, rows.length - shown.length)})}</button></div>` : '')
    + rvAsideHTML(d.set_aside);
  // 输入框重绘后保持焦点与光标,否则每敲一个字就失焦
  // 勾选一行会重绘整张表:把焦点还给刚操作的勾选框,键盘用户才能接着往下选
  if (RV._focusPick != null) {
    const box = [...body.querySelectorAll('input[data-rv-pick]')].find(x => x.dataset.rvPick === RV._focusPick);
    if (box) box.focus();
    RV._focusPick = null;
  }
  if (RV._focusQ) { const q = body.querySelector('.rv-bar input[placeholder]'); if (q && q.focus) { q.focus(); if (q.setSelectionRange) q.setSelectionRange(f.q.length, f.q.length); } RV._focusQ = false; }
}

/* 由 rvLoad 调用:换了图谱或刷新后重置选择与展开状态;没有待审项时不默认只看待审。 */
function rvRender(d) {
  const sameGraph = RV.data && RV.data.graph === d.graph;
  RV.data = d; RV.picked.clear(); RV.samples = {};
  if (!sameGraph) { RV.open.clear(); RV.shown = RV_PAGE; RV.filter = {pending: (d.counts.pending || 0) > 0, status: '', q: ''}; }
  else if (RV.filter.pending && !(d.counts.pending > 0)) RV.filter.pending = false;
  rvDraw();
}
function rvSetFilter(name, value) { RV.filter[name] = value; RV.shown = RV_PAGE; RV._focusQ = name === 'q'; rvDraw(); }
function rvMore() { RV.shown += RV_PAGE; rvDraw(); }
function rvToggle(key) { if (RV.open.has(key)) RV.open.delete(key); else RV.open.add(key); rvDraw(); }
function rvPick(key, on) { if (on) RV.picked.add(key); else RV.picked.delete(key); RV._focusPick = key; rvDraw(); }
function rvPickAll(on) {
  const page = rvVisible().slice(0, RV.shown).map(rvKey);
  if (on) { RV.picked.clear(); page.forEach(k => RV.picked.add(k)); } else page.forEach(k => RV.picked.delete(k));
  rvDraw();
}

async function rvSamples(key) {
  const snapshot = RV.data;
  const row = snapshot?.rows.find(r => rvKey(r) === key);
  if (!row) return;
  const {s, t, role} = row, graph = RV.data.graph;
  RV.samples[key] = 'loading'; rvDraw();
  const d = await J(`/api/ont/relation/${encodeURIComponent(graph)}?s=${encodeURIComponent(s)}&t=${encodeURIComponent(t)}${role ? '&role=' + encodeURIComponent(role) : ''}&samples=1`).catch(e => ({error: '' + e}));
  if (RV.data !== snapshot) return;  // 切换或刷新后不显示先前版本的样例。
  RV.samples[key] = d.error ? {error: d.error} : (d.samples || {error: tx('review.no_samples')});
  rvDraw();
}

/* 批量确认或否决:复用评审表单(评审人必填;否决必须写原因),一次提交,服务端要么全部记录要么都不记。 */
function rvBatch(op) {
  const visible = new Set(rvVisible().map(rvKey)), targets = [...RV.picked].filter(k => visible.has(k)).map(k => 'rel:' + k);
  if (!targets.length) { toast(tx('review.pick_first'), false); return; }
  rvmOpen(op, targets[0], tx('review.batch_sub',{n:targets.length}));
  RVM.batch = targets;
  $('#rvm_title').textContent = op === 'reject_relation' ? tx('review.batch_reject', {n: targets.length}) : tx('review.batch_approve', {n: targets.length});
}
function rvAddBack(key, verb) { rvmOpen('add_relation', 'rel:' + key, tx('review.rel') + key, {verb: verb || '关联'}); }
