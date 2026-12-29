/* 评审台(DR-107):关系表、证据展开、取值样例、筛选、批量确认与否决、分流移出的关系。
   数据来自 /api/ont/review;写操作经 rvmOpen / rvmSubmit(index.html)提交到 /api/ont/apply。 */
const RV = {data: null, filter: {pending: true, status: '', q: ''}, shown: 50, picked: new Set(), open: new Set(), samples: {}};
const RV_STATUS = {verified: '已验证', asserted: '人工确认', candidate: '候选', inferred: '推理得出', gap: '证据不足', rejected: '已否决'};
// 图谱页上的状态名称跟随界面语言;评审页仍用上面的中文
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
function rvYes(v) { return v === true ? '是' : v === false ? '否' : '-'; }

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
    add('绑定依据', '动作注册表');
    add('目标对象', esc(r.tn || r.t));
  }
  if (ev.child_key || ev.parent_key) {
    add('取证的键', `${esc(r.child_table || r.s)}.${esc(ev.child_key || '?')} → ${esc(r.parent_table || r.t)}.${esc(ev.parent_key || '?')}`);
  } else {
    add('取证的键', '<span class="muted">没有记录连接键：这条关系还没有数据证据</span>');
  }
  if (ev.overlap != null) {
    const counts = ev.child_distinct != null ? `（子键 ${esc(ev.child_distinct)} 个取值${ev.matched_distinct != null ? `，其中 ${esc(ev.matched_distinct)} 个能在父表找到` : ''}）` : '';
    add('取值重合', `${esc(rvPct(ev.overlap))}${counts}`);
  }
  if (ev.orphan_rate != null && ev.orphan_rate > 0) add('在父表找不到', `${esc(rvPct(ev.orphan_rate * 100))} 的子键取值`);
  add('父键唯一 / 键名有据', `${rvYes(ev.parent_unique)} / ${rvYes(ev.name_ok)}${ev.direction === 'reverse' ? '；方向存疑（子列唯一而父列不唯一）' : ''}`);
  if (ev.condition) add('判别条件', esc(`${ev.condition.column} = ${ev.condition.value} 时成立`));
  if (ev.valid_rows) add('有效行规则', esc(ev.valid_rows));
  if (ev.evidence_complete === false || ev.sample_limited) {
    const sides = Object.entries(ev.sample_limited || {}).map(([k, v]) => (k === 'child' ? '子表' : '父表') + v).join('、');
    add('证据范围', `<span class="tag warn">不完整</span> ${esc(sides || '取证被截断或未完成')}${ev.verified_on_sample ? '；在抽样数据上成立，须在全量数据上核对' : ''}`);
  }
  if (r.note) add('判定说明', esc(r.note));
  if (r.why_review) add('待核实事项', esc(r.why_review));
  if (r.reason || r.by) add('评审记录', esc([r.by, r.time, r.reason].filter(Boolean).join(' · ')));
  const key = rvKey(r), sm = RV.samples[key];
  let samples = `<button class="ghost" onclick="rvSamples(${jsAttr(key)})">看取值样例</button>`;
  if (sm === 'loading') samples = '<span class="muted">取样中…</span>';
  else if (sm && sm.error) samples = `<span class="muted">${esc(sm.error)}</span>`;
  else if (sm) {
    const list = xs => xs.length ? xs.map(x => `<code>${esc(x)}</code>`).join(' ') : '<span class="muted">无</span>';
    samples = `<div>能在父表找到：${list(sm.matched || [])}</div><div>找不到：${list(sm.unmatched || [])}</div><div class="muted">${esc(sm.child || '')} 对 ${esc(sm.parent || '')}，各取至多 5 例</div>`;
  }
  if (ev.child_key && ev.parent_key) add('取值样例', samples);
  return `<table class="rv-ev">${rows.join('')}</table>`;
}

function rvRowHTML(r) {
  const key = rvKey(r), tag = r.status === 'verified' ? 'ok' : r.status === 'asserted' ? 'warn' : 'evt';
  const human = r.human_review === 'approved' ? '<span class="tag ok">已通过</span>'
    : r.human_review === 'rejected' ? '<span class="tag evt">已否决</span>'
    : r.pending ? '<span class="tag warn">待审</span>' : '<span class="muted">未评审</span>';
  const ops = r.status !== 'rejected'
    ? `<button class="ghost" onclick="rvOp('confirm_relation',${jsAttr(key)})">通过</button>
       <button class="ghost" onclick="rvOp('reject_relation',${jsAttr(key)})">否决</button>
       <button class="ghost rv-quiet" onclick="rvVerb(${jsAttr(key)},${jsAttr(r.verb)})">改动词</button>
       <button class="ghost rv-del" onclick="rvDelRel(${jsAttr(key)})">删除</button>`
    : `<button class="ghost" onclick="rvOp('confirm_relation',${jsAttr(key)})">重新确认</button>`;
  const open = RV.open.has(key);
  return `<tr class="${r.pending ? 'rv-pending' : ''}">
    <td><input type="checkbox" aria-label="选择这条关系" data-rv-pick="${esc(key)}" ${RV.picked.has(key) ? 'checked' : ''} onchange="rvPick(${jsAttr(key)},this.checked)"></td>
    <td>${esc(r.sn)} → ${esc(r.tn)}<div class="muted rv-ids">${esc(r.s)} → ${esc(r.t)}</div></td>
    <td>${esc(r.verb)}${r.role ? ` <span class="muted">· ${esc(r.role)}</span>` : ''}</td><td><span class="tag ${tag}">${esc(RV_STATUS[r.status] || r.status || '-')}</span></td>
    <td>${r.overlap != null ? esc(r.overlap) + '%' : '<span class="muted">-</span>'}</td>
    <td>${rvSemanticStatus(r.semantic)}</td>
    <td>${human}</td>
    <td class="rv-ops"><button class="ghost" aria-expanded="${open}" onclick="rvToggle(${jsAttr(key)})">${open ? '收起依据' : '查看依据'}</button> ${ops}</td></tr>`
    + (open ? `<tr class="rv-evrow"><td></td><td colspan="7">${rvEvidenceHTML(r)}</td></tr>` : '');
}

function rvAsideHTML(items) {
  if (!items || !items.length) return '';
  return `<details class="rv-aside"><summary>构建时被分流移出图谱的关系（${items.length} 条）</summary>
    <div class="muted">这些关系因没有数据证据或证据明显不成立，没有进入图谱。确有业务依据的，可说明依据并重新确认。</div>
    <table><tr><th>关系</th><th>动词</th><th>处理</th><th>原因</th><th>操作</th></tr>${items.map(x =>
      `<tr><td>${esc(x.sn)} → ${esc(x.tn)}</td><td>${esc(x.verb)}</td>
       <td>${x.decision === 'defer' ? '暂缓（无数据）' : '自动驳回'}</td><td>${esc(x.reason || '-')}</td>
       <td><button class="ghost" onclick="rvAddBack(${jsAttr(rvKey(x))},${jsAttr(x.verb)})">重新确认关系</button></td></tr>`).join('')}</table></details>`;
}

function rvDraw() {
  const d = RV.data, body = $('#rv_body');
  if (!d || !body) return;
  const rows = rvVisible(), shown = rows.slice(0, RV.shown), f = RV.filter;
  const picked = [...RV.picked].filter(k => rows.some(r => rvKey(r) === k));
  // “全选本页 / 取消全选”只看本页显示的行:筛选或收起后,页外仍选中的行不能让按钮误判为本页已全选
  const allShownPicked = shown.length > 0 && shown.every(r => RV.picked.has(rvKey(r)));
  const status = Object.entries(RV_STATUS).map(([k, v]) => `<option value="${esc(k)}" ${f.status === k ? 'selected' : ''}>${esc(v)}</option>`).join('');
  body.innerHTML = `<div class="rv-bar">
     <label><input type="checkbox" ${f.pending ? 'checked' : ''} onchange="rvSetFilter('pending',this.checked)"> 只看待审</label>
     <label>状态 <select onchange="rvSetFilter('status',this.value)"><option value="">全部</option>${status}</select></label>
     <input placeholder="按对象、表名或动词筛选" value="${esc(f.q)}" oninput="rvSetFilter('q',this.value)" aria-label="筛选关系">
     <span class="muted">显示 ${shown.length} / ${rows.length} 条（共 ${d.rows.length} 条）</span><span style="flex:1"></span>
     <span>已选 ${picked.length} 条</span>
     <button class="ghost" ${picked.length ? '' : 'disabled'} onclick="rvBatch('confirm_relation')">通过所选</button>
     <button class="ghost" ${picked.length ? '' : 'disabled'} onclick="rvBatch('reject_relation')">否决所选</button>
     <button class="ghost" onclick="rvPickAll(${allShownPicked ? 'false' : 'true'})">${allShownPicked ? '取消全选' : '全选本页'}</button></div>`
    + (shown.length
      ? `<table class="rv-table"><tr><th></th><th>关系</th><th>动词</th><th>状态</th><th>取值重合</th><th>语义评审</th><th>人工审核</th><th>操作</th></tr>${shown.map(rvRowHTML).join('')}</table>`
      : `<div class="muted" style="padding:14px 4px">${d.rows.length ? '没有符合筛选条件的关系。' : '这张图谱还没有关系。'}</div>`)
    + (rows.length > shown.length ? `<div style="margin:10px 0"><button class="ghost" onclick="rvMore()">再显示 ${Math.min(RV_PAGE, rows.length - shown.length)} 条</button></div>` : '')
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
  RV.samples[key] = d.error ? {error: d.error} : (d.samples || {error: '没有取到样例'});
  rvDraw();
}

/* 批量确认或否决:复用评审表单(评审人必填;否决必须写原因),一次提交,服务端要么全部记录要么都不记。 */
function rvBatch(op) {
  const visible = new Set(rvVisible().map(rvKey)), targets = [...RV.picked].filter(k => visible.has(k)).map(k => 'rel:' + k);
  if (!targets.length) { toast('先勾选要处理的关系', false); return; }
  rvmOpen(op, targets[0], `共 ${targets.length} 条关系，使用同一条评审意见`);
  RVM.batch = targets;
  $('#rvm_title').textContent = (op === 'reject_relation' ? '批量否决 ' : '批量通过 ') + targets.length + ' 条';
}
function rvAddBack(key, verb) { rvmOpen('add_relation', 'rel:' + key, '关系 ' + key, {verb: verb || '关联'}); }
