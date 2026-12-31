/* 构建前预处理(DR-060)：外部库只读抽样、构建前检查、分轮计划与逐轮构建。
   检查只读、不调模型；逐轮构建复用 bcInquire，每轮在上一轮的本体上继续构建。 */
(function () {
  // 检查报告存在各自的卡片元素上(el._report)：页面上可能有多张检查卡片，按钮必须用自己那张的计划
  const PREP = {running: false, abort: false};
  // 服务端用顿号和「等」列表名(同一段文字也进提示词);英文界面换成英文标点
  const listText = s => I18N.lang === 'en' ? String(s || '').replace(/ 等$/, ' …').replace(/、/g, ', ') : s;
  const LV = level => ['warn', 'info'].includes(level) ? `<span class="bp-lv ${level}">${tx('build.prep.lv_' + level)}</span>` : '';

  function card(html) {
    const log = $('#bc_log');
    if (log.querySelector('.bc-welcome')) log.innerHTML = '';
    const el = document.createElement('div');
    el.className = 'bc-prep';
    el.innerHTML = html;
    log.appendChild(el);
    log.scrollTop = 1e9;
    return el;
  }

  async function bcPrep() {
    if (BC_BUSY || PREP.running) { toast(tx('build.prep.busy')); return; }
    const el = card(`<div class="bp-h">${tx('build.prep.title')} · <b>${esc(BC.srcName || BC.src)}</b></div><div class="muted">${tx('build.prep.reading')}</div>`);
    const d = await J('/api/build/prep', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source: BC.src})}).catch(e => ({error: String(e)}));
    if (!d || d.error) {
      el.innerHTML = `<div class="bp-h">${tx('build.prep.title')} · <b>${esc(BC.srcName || BC.src)}</b></div><div role="alert" class="bp-err">${esc(d && d.error || tx('build.prep.failed'))}</div>`
        + (d && d.external ? `<button class="ghost" onclick="bcSampleDlg(${jsAttr(BC.src)})">${tx('build.prep.sample')}</button>` : '');
      return;
    }
    el._report = d;
    render(el, d);
  }

  function render(el, d) {
    const s = d.summary;
    const doc = d.docs || {};
    const refs = (d.references || []).map(r => `<div class="bp-ref"><b>${esc(r.name)}</b> · ${esc(r.reason)}`
      + (r.skill ? ` <span class="muted">${tx('build.prep.skill',{s:esc(r.skill)})}</span>` : '')
      + (r.separate ? '' : ` <a href="#" onclick="event.preventDefault();bcPrepUseRef(${jsAttr(r.industry)},${jsAttr(r.skill || '')})">${tx('build.prep.use')}</a>`) + '</div>').join('');
    const scen = (d.scenario || []).map(k => `<div class="bp-ref"><b>${esc(k.name)}</b> · ${esc(k.reason)} <span class="muted">${tx('build.prep.how',{s:esc(k.strategy)})}</span></div>`).join('');
    const fnd = (d.findings || []).map(f => `<details class="bp-f"><summary>${LV(f.level)}${esc(f.title)}</summary>`
      + `<div class="bp-fd">${esc(f.detail)}${f.examples && f.examples.length ? '<div class="muted">'+tx('build.prep.eg') + f.examples.map(esc).join('; ') + '</div>' : ''}</div></details>`).join('');
    const hubs = (d.hub_keys || []).slice(0, 8).map(h => `<span class="bp-chip">${tx('build.prep.hub',{k:esc(h.key),n:Number(h.tables)})}</span>`).join('');
    const rounds = (d.plan || []).map(p => `<div class="bp-round" data-r="${Number(p.round)}">
      <label><input type="checkbox" checked data-round="${Number(p.round)}"> <b>${tx('build.round_n', {n: Number(p.round)})}</b> · ${esc(listText(p.label))} <span class="muted">${tx('build.prep.n_tables',{n:Number(p.count)})}${p.family_members ? tx('build.prep.family', {n: Object.values(p.family_members).reduce((a, m) => a + m.length, 0)}) : ''}${p.hint ? ' · ' + esc(listText(p.hint)) : ''}</span></label>
      <span class="bp-st" aria-live="polite"></span>
      <details><summary class="muted">${tx('build.prep.list')}</summary><div class="bp-tabs">${p.tables.map(esc).join(tx('build.sep'))}</div></details></div>`).join('');
    const docLine = doc.files
      ? tx('build.prep.docs',{f:doc.files,c:doc.chunks,d:doc.described,t:doc.tables})
        + (doc.doc_only_count ? tx('build.prep.doc_only',{n:doc.doc_only_count,eg:doc.doc_only.slice(0, 3).map(esc).join(tx('build.sep'))}) : '')
      : tx('build.prep.no_docs') + (s.has_comments ? '' : tx('build.prep.no_comments_hint'));
    // 只预填使用者自己写的诉求；输入框里的默认诉求只是示例，带到别的数据源会误导建模
    const typed = ($('#bc_q').value || '').trim();
    const goal = typed && typed !== ((BC.def && BC.def.build_query) || '').trim() ? typed : '';
    el.innerHTML = `<div class="bp-h">${tx('build.prep.title')} · <b>${esc(d.source.name)}</b></div>
      <div class="bp-sum"><span>${tx('build.prep.s_tables',{n:s.tables})}</span><span>${tx('build.prep.s_cols',{n:s.columns})}</span><span>${tx('build.prep.s_rows',{n:s.rows.toLocaleString()})}</span>
        <span>${tx('build.prep.s_fk',{n:s.declared_fks})}</span><span>${tx('build.prep.s_empty',{n:d.empty_tables})}</span>
        <span>${s.has_comments ? tx('build.prep.s_comments',{t:s.table_comment_pct,c:s.column_comment_pct}) : tx('build.prep.s_no_comments')}</span></div>
      <div class="bp-sec">${tx('build.prep.found')}</div>${fnd || '<div class="muted">'+tx('build.prep.nothing')+'</div>'}
      ${hubs ? `<div class="bp-sec">${tx('build.prep.hubs')}</div><div>${hubs}</div>` : ''}
      ${scen ? `<div class="bp-sec">${tx('build.prep.scen')}</div>${scen}` : ''}
      <div class="bp-sec">${tx('build.prep.cover')}</div><div class="bp-line">${docLine}</div>
      ${refs ? `<div class="bp-sec">${tx('build.prep.refs')}</div>${refs}` : ''}
      <div class="bp-sec">${tx('build.prep.plan')} <span class="muted">${tx('build.prep.plan_note',{n:Number(d.max_tables)})}</span></div>
      ${d.excluded && d.excluded.length ? `<details class="bp-f"><summary><span class="bp-lv info">${tx('build.prep.excluded')}</span>${tx('build.prep.excluded_n',{n:d.excluded.length})}</summary><div class="bp-tabs">${d.excluded.map(esc).join(tx('build.sep'))}</div></details>` : ''}
      <div class="bp-rounds">${rounds}</div>
      <div class="bp-run">
        <textarea class="bp-goal" aria-label="${tx('build.prep.goal')}" placeholder="${tx('build.prep.goal')}${tx('build.prep.goal_ph')}">${esc(goal)}</textarea>
        <div class="row" style="gap:6px"><button class="bp-go" onclick="bcPlanRun(this)">${tx('build.prep.run')}</button>
        <button class="ghost bp-stop" style="display:none" onclick="bcPlanStop()">${tx('build.prep.stop')}</button>
        <span class="muted bp-note"></span></div></div>`;
    if (window.a11yScan) a11yScan();
  }

  function useRef(industry, skill) {
    if (window.bcRefsApply) {
      const cur = window.bcRefsPayload ? bcRefsPayload() : {};
      bcRefsApply({version: 1, industry: {id: industry, mode: 'reference'},
        ontology_standard: cur.ontology_standard || {id: 'bfo_iof', mode: 'reference'}});
    }
    // 领域技能随参照一起采用：勾选后构建时注入提示词
    if (skill && !BC.skills.has(skill)) {
      BC.skills.add(skill);
      const n = document.getElementById('bc_cur_sk'); if (n) n.textContent = BC.skills.size;
      if (window.bcSkills) bcSkills();
    }
    toast(skill ? tx('build.prep.used_both') : tx('build.prep.used'));
  }

  async function run(btn) {
    const box = btn.closest('.bc-prep'), d = box && box._report;
    if (!d || PREP.running || BC_BUSY) return;
    // 检查之后切换了数据源：表清单属于原数据源，不能拿去另一个数据源上构建
    if (d.source && d.source.id !== BC.src) { toast(tx('build.prep.changed',{s:d.source.name})); return; }
    const picked = [...box.querySelectorAll('input[data-round]')].filter(x => x.checked).map(x => +x.dataset.round);
    const rounds = (d.plan || []).filter(p => picked.includes(p.round));
    if (!rounds.length) { toast(tx('build.prep.pick_one')); return; }
    const goal = (box.querySelector('.bp-goal').value || '').trim() || tx('build.prep.default_goal',{s:d.source.name});
    PREP.running = true; PREP.abort = false;
    btn.disabled = true; box.querySelector('.bp-stop').style.display = '';
    const note = box.querySelector('.bp-note');
    let ok = 0;
    try {
      for (let i = 0; i < rounds.length; i++) {
        const p = rounds[i], st = box.querySelector(`.bp-round[data-r="${p.round}"] .bp-st`);
        if (PREP.abort) { note.textContent = tx('build.prep.stopped',{n:i}); break; }
        st.textContent = tx('build.building'); note.textContent = tx('build.prep.at',{n:i + 1,all:rounds.length});
        const q = `${goal}\n${tx('build.prep.scope',{n:p.round,t:p.count,s:p.label})}`;
        // 第一轮新建本体时给出明确名称：留空会由模型自拟，实测会照搬提示词里的示例名
        const first = i === 0 && !BC.base;
        // 名称框的默认值不算使用者填写
        const typedName = ($('#bc_name').value || '').trim();
        const userName = typedName && typedName !== ((BC.def && BC.def.build_name) || '').trim() ? typedName : '';
        const name = first ? (userName || goal.replace(/[,,。;;::\s].*$/, '').slice(0, 24) || tx('build.prep.auto_name',{s:d.source.name})) : '';
        const done = await bcInquire({q, tables: p.tables, name});
        if (!done) { st.textContent = tx('build.prep.x'); note.textContent = tx('build.prep.round_failed',{n:p.round}); break; }
        st.textContent = `✓ ${done.stats ? tx('build.prep.stats', {o: done.stats.objects, l: done.stats.links, v: done.stats.verified}) : tx('build.prep.done')}`;
        ok++;
        // 后续轮次在这张本体上继续构建(与「继续构建」同一机制：只增补与升级，不删除既有结论)
        if (!BC.base || BC.base !== done.graph_key) { BC.base = done.graph_key; BC.baseName = done.name || done.graph_key; bcIterSync(); bcHintSync(); }
      }
      if (ok === rounds.length) note.textContent = tx('build.prep.all_done',{n:ok});
    } finally {
      PREP.running = false; btn.disabled = false; box.querySelector('.bp-stop').style.display = 'none';
    }
  }

  /* ── 外部库只读抽样 ── */
  // 与后端 /api/build/connect/sample 一致：只读抽样目前支持 MySQL/Doris/PostgreSQL
  const SAMPLED_KINDS = ['mysql', 'doris', 'postgresql', 'postgres', 'pg'];
  function sampleable(s) {
    if (!s || s.kind === 'sqlite' || s.kind === 'api') return false;
    const k = String(s.kind || '').toLowerCase();
    if (SAMPLED_KINDS.includes(k)) return true;
    const m = /^(?:jdbc:)?([a-z0-9+.-]+):\/\//i.exec(String(s.dsn || '').trim());
    return k === 'external' && !!m && SAMPLED_KINDS.includes(m[1].toLowerCase());
  }

  function sampleDlg(id) {
    const ext = (BC._sources || []).filter(sampleable);
    if (!ext.length) { toast(tx('build.sm.none')); return; }
    const m = $('#bc_sample_modal');
    m.querySelector('.bs-list').innerHTML = ext.map(s => `<label class="bs-row"><input type="checkbox" value="${esc(s.id)}" ${s.id === id ? 'checked' : ''}> ${esc(s.name)}</label>`).join('');
    m.querySelector('.bs-name').value = '';
    m.querySelector('.bs-msg').textContent = '';
    m.querySelector('.bs-go').disabled = false;
    m.querySelector('.bs-use').style.display = 'none';
    m.style.display = 'flex';
  }

  let sampled = '';                       // 抽样完成、等使用者看完提示再切换的数据源
  function sampleUse() {
    $('#bc_sample_modal').style.display = 'none';
    if (sampled) bcSelectSrc(sampled);
  }

  async function sampleGo() {
    const m = $('#bc_sample_modal'), msg = m.querySelector('.bs-msg'), go = m.querySelector('.bs-go');
    const ids = [...m.querySelectorAll('.bs-list input:checked')].map(x => x.value);
    if (!ids.length) { msg.textContent = tx('build.sm.pick'); return; }
    go.disabled = true; msg.textContent = tx('build.connecting'); m.querySelector('.bs-use').style.display = 'none';
    let reader = null;
    try {
      const resp = await fetch('/api/build/connect/sample', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'Accept': 'text/event-stream'},
        body: JSON.stringify({ids, name: m.querySelector('.bs-name').value.trim()})});
      if (!resp.ok) { const e = await resp.json().catch(() => ({})); throw new Error(e.error || ('HTTP ' + resp.status)); }
      reader = resp.body.getReader();
      const dec = new TextDecoder(); let buf = '', done = null;
      while (!done) {
        const part = await reader.read(); if (part.done) break;
        buf += dec.decode(part.value, {stream: true});
        let k;
        while ((k = buf.indexOf('\n\n')) >= 0) {
          const line = buf.slice(0, k).split('\n').find(x => x.startsWith('data:')); buf = buf.slice(k + 2);
          if (!line) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.type === 'status') msg.textContent = ev.text;
          else if (ev.type === 'progress') msg.textContent = tx('build.sm.progress',{s:ev.source,n:ev.done,all:ev.total,t:ev.table});
          else if (ev.type === 'error') throw new Error(ev.error);
          else if (ev.type === 'done') done = ev;
        }
      }
      if (!done) throw new Error(tx('build.sm.broken'));
      const unread = (done.foreign_keys_unread || []).join(tx('build.sep'));
      const notes = (done.failed.length ? tx('build.sm.failed_n',{n:done.failed.length}) : '')
        + (done.incomplete_tables ? tx('build.sm.partial',{n:done.incomplete_tables}) : '')
        + (unread ? tx('build.sm.fk',{s:unread}) : '');
      msg.textContent = tx('build.sm.done',{n:done.tables,r:done.rows.toLocaleString()}) + notes;
      toast(tx('build.sm.added',{s:done.conn.name}));
      await bcSources(); sampled = done.conn.id;
      // 切换数据源会整页刷新,提示随之消失:有需要留意的情况时,由使用者看完再切换
      if (notes) m.querySelector('.bs-use').style.display = '';
      else sampleUse();
    } catch (e) {
      msg.textContent = tx('build.sm.failed',{why:e && e.message || e});
      if (reader) reader.cancel().catch(() => {});      // 出错后不再读取剩余的流
    } finally { go.disabled = false; }
  }

  window.bcPrep = bcPrep;
  window.bcPrepUseRef = useRef;
  window.bcPlanRun = run;
  window.bcPlanStop = () => { if (!PREP.running) return; PREP.abort = true; toast(tx('build.prep.will_stop')); };
  window.bcPlanRunning = () => PREP.running;
  window.bcSampleable = sampleable;
  window.bcSampleDlg = sampleDlg;
  window.bcSampleGo = sampleGo;
  window.bcSampleUse = sampleUse;
})();
