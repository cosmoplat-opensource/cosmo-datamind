/* 深度问数与根因诊断共用请求取消、消息卡片和服务端事件解析。 */
let DQ_ABORT = null;

/* 本体对话和根因诊断查过的数据:语句和结果都可以展开核对。 */
function agentQueries(list) {
  if (!(list || []).length) return '';
  return (
    `<details class="agent-queries" style="margin:8px 0"><summary>${tx('qa.queries',{n:list.length})}</summary>` +
    list
      .map(
        (x) => `<div class="step" style="margin-top:6px"><b>${tx('qa.query_n',{n:esc(x.n)})}</b> ${esc(x.why)}${x.ok ? '' : ' <span class="tag warn">'+tx('qa.not_run')+'</span>'}
        <pre class="code" style="white-space:pre-wrap;font-size:12px">${esc(x.sql)}</pre>
        <pre style="white-space:pre-wrap;font-size:12px;max-height:220px;overflow:auto">${esc(x.result)}</pre></div>`,
      )
      .join('') +
    '</details>'
  );
}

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
  card.innerHTML = `<div class="dq-tags"><span class="dq-t idx">${tx('qa.diag.tag')}</span><span class="dq-t def">${tx('qa.diag.scope_tag')}</span></div>
  <details class="dq-exec" open><summary>${tx('qa.run.exec_log')}</summary><div class="dq-log" id="_dglog"></div></details><div id="_dgres"></div>`;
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
      res.textContent = tx('qa.diag.http_failed', {status: resp.status});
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
        const CB = { verified: ['ok', tx('qa.diag.verified')], candidate: ['warn', tx('qa.diag.candidate')] };
        res.innerHTML =
          `<h3 style="margin:10px 0 6px">${tx('qa.diag.causes')} <span class="muted" style="font-weight:400;font-size:12px">${tx('qa.diag.scope',{e:esc(d.entity),n:d.relations_used})}${(d.metrics || []).length ? tx('qa.diag.metrics', {s: d.metrics.map(esc).join(tx('qa.bar.sep'))}) : ''}</span></h3>` +
          (d.causes || [])
            .map(
              (
                c,
                i,
              ) => `<div class="step" style="border-left:3px solid ${c.confidence === 'verified' ? '#15803d' : '#b45309'};padding-left:10px;margin-bottom:6px">
        <b>${'①②③'[i] || i + 1} ${esc(c.cause)}</b> <span class="tag ${(CB[c.confidence] || CB.candidate)[0]}">${(CB[c.confidence] || CB.candidate)[1]}</span>
        <div class="muted" style="font-size:12px">${tx('qa.diag.path')}${esc(c.path)}${c.in_bounds ? '' : ' <span style="color:#b45309">'+tx('qa.diag.outside')+'</span>'}</div>
        <div class="muted" style="font-size:12px">${tx('qa.diag.why')}${esc(c.evidence)}</div>
        <div class="muted" style="font-size:12px">${(c.queries || []).length ? tx('qa.diag.data', {s: c.queries.map(esc).join(tx('qa.bar.sep'))}) : '<span style="color:#b45309">'+tx('qa.diag.no_data')+'</span>'}</div></div>`,
            )
            .join('') +
          agentQueries(d.queries) +
          (d.checklist && d.checklist.length
            ? `<h3 style="margin:10px 0 6px">${tx('qa.diag.checklist')}</h3>` +
              d.checklist.map((x) => `<div class="step">□ ${esc(x)}</div>`).join('') +
              `<div style="margin-top:8px"><button class="ghost" onclick='acOpen("dispatch_inspection",{line:${jsAttr(d.entity)},items:${jsAttr((d.checklist || []).join('\n'))}})'>${tx('qa.diag.dispatch')}</button></div>`
            : '') +
          `<div class="dq-foot" style="margin-top:8px"><span>${tx('qa.diag.scope_note')}</span><span style="flex:1"></span>
        <span class="dq-react"><span title="${tx('qa.diag.useful_t')}" onclick="dqFb(this,${jsAttr(q)},'useful','diagnose')">${tx('qa.diag.useful')}</span><span title="${tx('qa.diag.improve')}" onclick="dqFb(this,${jsAttr(q)},'needs_work','diagnose')">${tx('qa.diag.improve')}</span></span></div>`;
      }
      if (d.type === 'done' || d.type === 'error') {
        stream.scrollTop = 1e9;
        return;
      }
    }
    if (!ac.signal.aborted) res.textContent = tx('qa.diag.incomplete');
  } catch (e) {
    if (ac.signal.aborted) return;
    res.textContent = tx('qa.diag.failed');
  }
  stream.scrollTop = 1e9;
}
async function dqAsk(q, ac) {
  const started = dqBeginQuestion(),
    myConv = started.conv;
  if (started.branched) toast(tx('qa.run.branched'), true);
  const { stream, card } = dqQuestionCard(q);
  const live = [];
  let status = tx('qa.run.connecting');
  const pr = [];
  let settled = false;
  const scroll = () => {
    if (!ac.signal.aborted) stream.scrollTop = 1e9;
  };
  card.innerHTML =
    `<div class="dq-tags"><span class="dq-t idx">${tx('qa.run.live_tag')}</span><span class="dq-t def">demo-deep-qa</span></div>` +
    `<details class="dq-exec" open><summary>${tx('qa.run.exec_log')}</summary><div class="dq-log" id="_dqlog"></div></details><div id="_dqanc"></div><div id="_dqres"></div>`;
  const lg = card.querySelector('#_dqlog'),
    rs = card.querySelector('#_dqres');
  const renderLog = () => {
    if (!card.isConnected) return;
    lg.innerHTML =
      live.map(dqStepHTML).join('') +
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
      card.innerHTML = `<span class="dq-t warn">${tx('qa.run.http_failed', {status: resp.status})}</span>`;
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
          `<div class="dq-res"><h4>${esc(r.title)} <span class="dq-t ok" style="font-size:12px">${tx('qa.run.new_result')}</span></h4><div class="chart" id="${cid}"></div></div>`,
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
    if (!done) throw new Error(tx('qa.run.incomplete'));
    if (card.isConnected) {
      CHAT_HIST.push({ q, summary: done.summary || '' });
      disposeCharts(card);
      dqRenderCard(card, q, done);
      // 完成后停在这一轮的开头(提问与结论),不再滚到底部的最后一张图。
      settled = true;
      dqScrollToAnswer(stream, card);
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
        results: (done.results || []).map(dqStoredResult),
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
          `<div class="dq-t warn" style="display:block;margin-top:8px">${tx('qa.run.interrupted')}</div>`,
        );
      else card.innerHTML = `<span class="dq-t warn">${tx('qa.run.failed')}</span>`;
    }
  }
  if (!settled) scroll();
}
