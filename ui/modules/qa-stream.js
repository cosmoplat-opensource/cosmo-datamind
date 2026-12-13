/* 深度问数与根因诊断共用请求取消、消息卡片和服务端事件解析。 */
let DQ_ABORT = null;

async function* dqStreamEvents(response, signal) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (signal.aborted) return;
      buffer += decoder.decode(value, { stream: !done });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = done ? '' : frames.pop();
      for (const frame of frames) {
        if (signal.aborted) return;
        const payload = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
          .join('\n');
        if (!payload) continue;
        let event;
        try {
          event = JSON.parse(payload);
        } catch {
          continue;
        }
        if (event && typeof event.type === 'string') yield event;
      }
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}

function dqAbort() {
  if (!DQ_ABORT) return;
  DQ_ABORT.abort();
  DQ_ABORT = null;
  $('#chat_btn').disabled = false;
}

function dqQuestionCard(q) {
  $('#dqv_deep').classList.remove('dqv-empty');
  const stream = $('#dq_stream');
  const hero = stream.querySelector('.dq-hero');
  if (hero) hero.remove();
  stream.insertAdjacentHTML('beforeend', `<div class="dq-usermsg">${esc(q)}</div>`);
  const card = document.createElement('div');
  card.className = 'dq-card';
  stream.appendChild(card);
  stream.scrollTop = 1e9;
  return { stream, card };
}
async function ask() {
  const input = $('#chat_q'),
    q = input.value.trim();
  if (!q) return;
  input.value = '';
  dqAbort();
  const ac = new AbortController();
  DQ_ABORT = ac;
  $('#chat_btn').disabled = true;
  try {
    if (DQ_MODE === 'diag') await diagAsk(q, ac);
    else await dqAsk(q, ac);
  } finally {
    if (DQ_ABORT === ac) {
      DQ_ABORT = null;
      $('#chat_btn').disabled = false;
    }
  }
}
async function diagAsk(q, ac) {
  DQ_ANC_LAST = null;
  dqAncBar(null); // 诊断不沿用上一轮问数的分析范围。
  const { stream, card } = dqQuestionCard(q);
  card.innerHTML = `<div class="dq-tags"><span class="dq-t idx">根因诊断</span><span class="dq-t def">限定在本体范围内</span></div>
  <details class="dq-exec" open><summary>执行记录</summary><div class="dq-log" id="_dglog"></div></details><div id="_dgres"></div>`;
  const log = card.querySelector('#_dglog');
  const res = card.querySelector('#_dgres');
  try {
    const resp = await appFetch('/api/diagnose/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: ac.signal,
      body: JSON.stringify({ q }),
    });
    if (!resp.ok) {
      res.textContent = '诊断请求失败（HTTP ' + resp.status + '）。';
      return;
    }
    for await (const d of dqStreamEvents(resp, ac.signal)) {
      if (d.type === 'step') {
        log.insertAdjacentHTML(
          'beforeend',
          `<div class="dq-logstep"><span class="ck${d.ok ? '' : ' no'}">${d.ok ? '✓' : '✗'}</span><span>[${esc(d.ts || '')}] ${esc(d.info || d.step)}</span></div>`,
        );
        stream.scrollTop = 1e9;
      } else if (d.type === 'status') {
        log.insertAdjacentHTML('beforeend', `<div class="dq-logstep"><span class="muted">${esc(d.text)}</span></div>`);
        stream.scrollTop = 1e9;
      } else if (d.type === 'error') {
        res.innerHTML = `<div class="step" style="color:#b91c1c;margin-top:8px">${esc(d.error)}</div>`;
      } else if (d.type === 'done') {
        const CB = { verified: ['ok', '已验证'], candidate: ['warn', '待取证'] };
        res.innerHTML =
          `<h3 style="margin:10px 0 6px">候选根因 <span class="muted" style="font-weight:400;font-size:12px">实体:${esc(d.entity)} · 沿 ${d.relations_used} 条本体关系召回${(d.metrics || []).length ? ' · 指标:' + d.metrics.map(esc).join('、') : ''}</span></h3>` +
          (d.causes || [])
            .map(
              (
                c,
                i,
              ) => `<div class="step" style="border-left:3px solid ${c.confidence === 'verified' ? '#16a34a' : '#d97706'};padding-left:10px;margin-bottom:6px">
        <b>${'①②③'[i] || i + 1} ${esc(c.cause)}</b> <span class="tag ${(CB[c.confidence] || CB.candidate)[0]}">${(CB[c.confidence] || CB.candidate)[1]}</span>
        <div class="muted" style="font-size:12px">路径:${esc(c.path)}${c.in_bounds ? '' : ' <span style="color:#d97706">(路径越界，已降候选)</span>'}</div>
        <div class="muted" style="font-size:12px">依据:${esc(c.evidence)}</div></div>`,
            )
            .join('') +
          (d.checklist && d.checklist.length
            ? `<h3 style="margin:10px 0 6px">现场检查清单</h3>` +
              d.checklist.map((x) => `<div class="step">□ ${esc(x)}</div>`).join('') +
              `<div style="margin-top:8px"><button class="ghost" onclick='acOpen("dispatch_inspection",{line:${jsAttr(d.entity)},items:${jsAttr((d.checklist || []).join('\n'))}})'>按清单发起检查工单(派工)↗</button></div>`
            : '') +
          `<div class="dq-foot" style="margin-top:8px"><span>仅使用本体内的对象与字段</span><span style="flex:1"></span>
        <span class="dq-react"><span title="有帮助" onclick="dqFb(this,${jsAttr(q)},'useful','diagnose')">有用</span><span title="待改进" onclick="dqFb(this,${jsAttr(q)},'needs_work','diagnose')">待改进</span></span></div>`;
      }
      if (d.type === 'done' || d.type === 'error') {
        stream.scrollTop = 1e9;
        return;
      }
    }
    if (!ac.signal.aborted) res.textContent = '诊断服务未返回完整结果。';
  } catch (e) {
    if (ac.signal.aborted) return;
    res.textContent = '诊断请求失败，请稍后重试。';
  }
  stream.scrollTop = 1e9;
}
async function dqAsk(q, ac) {
  const started = dqBeginQuestion(),
    myConv = started.conv;
  if (started.branched) toast('已从历史记录新建分析，原记录保持不变', true);
  const { stream, card } = dqQuestionCard(q);
  const live = [];
  let status = '正在连接引擎…';
  const pr = [];
  const scroll = () => {
    if (!ac.signal.aborted) stream.scrollTop = 1e9;
  };
  card.innerHTML =
    `<div class="dq-tags"><span class="dq-t idx">本次新分析 · 引擎运行中</span><span class="dq-t def">demo-deep-qa</span></div>` +
    `<details class="dq-exec" open><summary>执行记录</summary><div class="dq-log" id="_dqlog"></div></details><div id="_dqanc"></div><div id="_dqres"></div>`;
  const lg = card.querySelector('#_dqlog'),
    rs = card.querySelector('#_dqres');
  const renderLog = () => {
    if (!card.isConnected) return;
    lg.innerHTML =
      live
        .map(
          (s) =>
            `<div class="dq-logstep"><span class="ck ${s.ok ? '' : 'no'}">${s.ok ? '✓' : '✗'}</span><span>${s.ts ? `<span class="muted">[${esc(s.ts)}]</span> ` : ''}<b>${esc(s.step)}</b>${s.info ? ' — ' + esc(s.info) : ''}</span></div>`,
        )
        .join('') +
      (status
        ? `<div class="dq-logstep"><span class="ck">⏳</span><span class="muted">${esc(status)}</span></div>`
        : '');
    scroll();
  };
  renderLog();
  try {
    const skill = DQ_SKILL || 'demo-deep-qa';
    const requestId = 'qa_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
    const resp = await appFetch('/api/chat/stream', {
      method: 'POST',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-cache' },
      signal: ac.signal,
      body: JSON.stringify({
        q,
        history: CHAT_HIST.slice(-2),
        skill,
        graphs: DQ_DS.graphs,
        tables: DQ_DS.tables,
        attachments: DQ_ATTS.map((a) => a.name),
        cache_policy: 'bypass',
        nocache: 1,
        request_id: requestId,
      }),
    });
    if (!resp.ok) {
      card.innerHTML = `<span class="dq-t warn">请求失败: HTTP ${resp.status}</span>`;
      return;
    }
    let done = null;
    for await (const ev of dqStreamEvents(resp, ac.signal)) {
      if (ev.type === 'step') {
        live.push(ev);
        status = '';
        renderLog();
      } else if (ev.type === 'status') {
        status = ev.text;
        renderLog();
      } else if (ev.type === 'result') {
        const r = ev.result;
        pr.push(r);
        const cid = '_pc' + pr.length;
        rs.insertAdjacentHTML(
          'beforeend',
          `<div class="dq-res"><h4>${esc(r.title)} <span class="dq-t ok" style="font-size:12px">新生成</span></h4><div class="chart" id="${cid}"></div></div>`,
        );
        const el = rs.querySelector('#' + cid);
        if (el) dqChart(el, r);
        scroll();
      } else if (ev.type === 'narrative_delta') {
        let nd = card.querySelector('#_dqnarr');
        if (!nd) {
          rs.insertAdjacentHTML('afterend', '<div class="dq-insight" id="_dqnarr" style="white-space:pre-wrap"></div>');
          nd = card.querySelector('#_dqnarr');
        }
        nd.textContent += ev.text;
        scroll();
      } else if (ev.type === 'anchor') {
        const ab = card.querySelector('#_dqanc');
        if (ab) {
          ab.innerHTML = dqAnchorHTML(ev.anchor);
          scroll();
        }
        dqAncBar(ev.anchor);
      } else if (ev.type === 'done') {
        done = ev;
      } else if (ev.type === 'error') {
        card.innerHTML = dqContractErrorHTML(ev);
        return;
      }
    }
    if (ac.signal.aborted) return;
    if (!done) throw new Error('问数服务未返回完整结果。');
    if (card.isConnected) {
      CHAT_HIST.push({ q, summary: done.summary || '' });
      dqRenderCard(card, q, done);
      dqAncBar(done.anchor);
      const dT = {
        answer_status: done.answer_status,
        narrative: done.narrative,
        summary: done.summary,
        anchor: done.anchor,
        evidence_card: done.evidence_card,
        metric_cards: done.metric_cards,
        degraded: done.degraded,
        application_check: done.application_check,
        cached: done.cached,
        elapsed: done.elapsed,
        session: done.session,
        steps: done.steps,
        results: (done.results || []).map((r) => ({
          title: r.title,
          result_id: r.result_id,
          sql: r.sql,
          chart: r.chart,
          data: {
            columns: r.data.columns,
            rows: (r.data.rows || []).slice(0, DQ_HIST_ROWS),
            total_rows: (r.data.rows || []).length,
          },
        })),
      };
      myConv.turns.push({ q, d: dT });
      if (!myConv.title) myConv.title = q;
      dqSaveConv(myConv);
    }
  } catch (e) {
    if (e && e.name === 'AbortError') return;
    if (card.isConnected) {
      // 连接中断时保留已经展示的步骤和图表。
      if (live.length || pr.length)
        rs.insertAdjacentHTML(
          'beforeend',
          `<div class="dq-t warn" style="display:block;margin-top:8px">连接中断，以上为已收到的部分结果。</div>`,
        );
      else card.innerHTML = `<span class="dq-t warn">问数请求失败，请稍后重试。</span>`;
    }
  }
  scroll();
}
