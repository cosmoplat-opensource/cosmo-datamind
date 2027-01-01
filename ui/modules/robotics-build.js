/* Source build controller and page — DR-142 / DR-145 / DR-146. */
(function (global) {
  'use strict';
  const terminal = status => ['completed', 'failed', 'interrupted'].includes(status);
  const errorOf = e => ({message: e.message || String(e), ...(e.status ? {status:e.status} : {}), ...(e.code ? {code:e.code} : {})});
  async function json(fetcher, url, options) {
    const response = await fetcher(url, options);
    let body;
    try { body = await response.json(); } catch (_) { throw Object.assign(new Error(tx('rbb.e_json',{s:response.status})), {status:response.status}); }
    if (!response.ok) throw Object.assign(new Error(body.error?.message || body.error || tx('rbb.e_http',{s:response.status})), {status:response.status, code:body.error?.code});
    return body;
  }
  function createController(options = {}) {
    const fetcher = options.fetch || global.fetch.bind(global), emit = options.onChange || (() => {});
    const schedule = options.schedule || global.setTimeout.bind(global), cancel = options.cancelSchedule || global.clearTimeout.bind(global);
    const newId = options.requestId || (() => global.dmRequestId());
    let state = {enabled:false, busy:false, draft:{name:'', profile:'ur_pick_place', behavior_tree:null, node_models:null}, run:null, events:[], after:0, error:null};
    let caps = null, dead = false, generation = 0, timer = null, flight = null, selected = null, requestId = null, retryId = null;
    const snapshot = () => ({...state, draft:{...state.draft}, events:[...state.events]});
    const notify = () => { if (!dead) emit(snapshot()); };
    const clearTimer = () => { if (timer !== null) cancel(timer); timer = null; };
    const current = token => !dead && token === generation;
    function later() {
      clearTimer();
      if (!dead && selected && !terminal(state.run?.status)) {
        const token = generation;
        timer = schedule(() => { timer = null; if (current(token)) return poll(); }, 1000);
      }
    }
    function select(id, row = null) {
      generation++; clearTimer(); flight = null; selected = id; retryId = null;
      state = {...state, run:row, events:[], after:0, error:null};
    }
    async function init() {
      try {
        const result = await json(fetcher, '/api/robotics/capabilities');
        if (dead) return;
        caps = result; state.enabled = result.enabled === true; state.limits = result.limits; state.error = result.configuration_issue; state.build_ready=result.build_ready; state.building_method=result.building_method;
      } catch (e) { if (dead) return; state.enabled = false; state.error = errorOf(e); }
      notify();
    }
    function setDraft(patch) {
      if (dead) return;
      if (Object.keys(patch).some(k => state.draft[k] !== patch[k])) requestId = null;
      state.draft = {...state.draft, ...patch}; notify();
    }
    function validate() {
      if (!state.enabled) return tx('rbb.e_off');
      if(caps?.build_ready===false)return caps.configuration_issue?.message||tx('rbb.e_model');
      const d = state.draft;
      if (!d.name?.trim()) return tx('rbb.e_name');
      if (d.name.length > 256) return tx('rbb.e_long');
      if (!caps?.recipes?.find(r => r.id === 'bt_xml')?.profiles?.includes(d.profile)) return tx('rbb.e_tpl');
      for (const [key, label] of [['behavior_tree',tx('rbb.tree')], ['node_models',tx('rbb.models')]]) {
        const file = d[key];
        if (!file || !file.size) return tx('rbb.e_file',{file:label});
        if (file.size > caps.limits.file_bytes) return tx('rbb.e_size',{file:label,n:caps.limits.file_bytes});
      }
      return null;
    }
    async function submit() {
      if (dead || state.busy) return;
      const problem = validate();
      if (problem) { state.error = {message:problem}; notify(); return; }
      requestId ||= newId();
      const body = new FormData();
      for (const [k,v] of Object.entries({name:state.draft.name, recipe:'bt_xml', profile:state.draft.profile, request_id:requestId,
        behavior_tree:state.draft.behavior_tree, node_models:state.draft.node_models})) body.append(k,v);
      if(state.draft.description)body.append('description',state.draft.description);
      const token = generation;
      state.busy = true; state.error = null; notify();
      try {
        const row = await json(fetcher, '/api/robotics/builds', {method:'POST', body});
        if (!current(token)) return;
        if(row.session_ref?.namespace==='robotics_design'){state.session=row;}else{select(row.run_id, row); later();}
      } catch (e) { if (current(token)) state.error = errorOf(e); }
      finally { if (!dead) { state.busy = false; notify(); } }
    }
    function poll() {
      if (dead || !selected) return Promise.resolve();
      if (flight) return flight;
      clearTimer();
      const token = generation, id = selected, after = state.after;
      const promise = (async () => {
        try {
          const row = await json(fetcher, '/api/domain-runs/' + encodeURIComponent(id));
          if (!current(token)) return;
          // Read events after the run: a terminal row must include its committed final event.
          const events = await json(fetcher, '/api/domain-runs/' + encodeURIComponent(id) + '/events?after=' + after);
          if (!current(token)) return;
          if (row.run_id !== id) throw new Error(tx('rbb.e_run'));
          const merged = new Map(state.events.map(e => [e.seq, e]));
          for (const event of events.items || []) merged.set(event.seq, event);
          state.events = [...merged.values()].sort((a,b) => a.seq - b.seq);
          state.after = Math.max(after, ...state.events.map(e => e.seq));
          state.run = row; state.error = null;
        } catch (e) { if (current(token)) state.error = errorOf(e); }
        finally {
          if (current(token)) { flight = null; notify(); if (state.error?.status !== 404) later(); }
        }
      })();
      flight = promise;
      return promise;
    }
    async function openRun(id) {
      if (dead) return;
      select(id); notify(); await poll();
    }
    async function retry() {
      if (dead || state.busy || !state.enabled || !['failed','interrupted'].includes(state.run?.status)) return;
      retryId ||= newId();
      const token = generation, id = state.run.run_id;
      state.busy = true; state.error = null; notify();
      try {
        const row = await json(fetcher, '/api/domain-runs/' + encodeURIComponent(id) + '/retry', {
          method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({request_id:retryId})});
        if (!current(token)) return;
        select(row.run_id, row); later();
      } catch (e) { if (current(token)) state.error = errorOf(e); }
      finally { if (!dead) { state.busy = false; notify(); } }
    }
    return {init, setDraft, submit, openRun, poll, retry, snapshot,
      dispose() { dead = true; generation++; clearTimer(); }};
  }

  let active = null, routeKey = null;
  function page(pageName) {
    if (pageName !== 'build') { active?.dispose(); active = null; routeKey = null; return; }
    const query = new URLSearchParams(global.location.hash.startsWith('#build?') ? global.location.hash.split('?')[1] : '');
    const recipe = query.get('recipe') === 'robotics' ? 'robotics' : 'data', runId = query.get('run');
    const sessionId=query.get('session');
    const key = recipe + ':' + (sessionId || runId || '') + ':' + (query.get('check')||query.get('adaptation')||'');
    if (active && routeKey === key) return;
    active?.dispose(); routeKey = key;
    const doc = global.document, select = doc.getElementById('rb_recipe'), panel = doc.getElementById('rb_panel');
    const robotic = recipe === 'robotics';
    select.value = recipe; select.disabled = true;
    doc.querySelector('#p_build .bc-grid').hidden = robotic;
    doc.querySelector('#p_build .bc-hero').hidden = robotic;
    panel.hidden = !robotic;
    const ui = global.RoboticsAssets;
    select.onchange = () => { global.location.hash = select.value === 'robotics' ? '#build?recipe=robotics' : '#build'; };
    if(robotic&&sessionId){panel.innerHTML='<section class="card" id="design_host"></section>';active=global.RoboticsDesign.mount(panel.firstChild,sessionId,{checkId:query.get('check'),adaptationId:query.get('adaptation')});select.disabled=false;return;}
    panel.innerHTML = `<header class="rb-hero"><div class="rb-hero-copy"><svg aria-hidden="true" width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="M11 7 6 16M13 7l5 9M8 18h8"/></svg><div><h2 data-i18n="rbb.title">${tx('rbb.title')}</h2><p data-i18n="rbb.lead">${tx('rbb.lead')}</p><div class="rb-pipeline"><span data-i18n="rbb.p1">${tx('rbb.p1')}</span><i>→</i><span data-i18n="rbb.p2">${tx('rbb.p2')}</span><i>→</i><span data-i18n="rbb.p3">${tx('rbb.p3')}</span></div></div></div><span class="rb-hero-badge"><span data-i18n="rbb.tpl">${tx('rbb.tpl')}</span><br><b data-i18n="rbb.ur">${tx('rbb.ur')}</b></span></header>
      <div class="rb-workspace"><div class="rb-source-panel card"><div class="rb-section-title"><h3 data-i18n="rbb.src">${tx('rbb.src')}</h3><span class="rb-soft-tag" data-i18n="rbb.two">${tx('rbb.two')}</span></div>
      <form id="rb_form" class="rb-form" novalidate hidden>
        <div><label for="rb_name" data-i18n="rbb.name">${tx('rbb.name')}</label><input id="rb_name" maxlength="256" autocomplete="off" placeholder="${tx('rbb.a_name')}" data-i18n-placeholder="rbb.a_name"></div>
        <div><label for="rb_profile" data-i18n="rbb.tpl">${tx('rbb.tpl')}</label><select id="rb_profile" aria-label="${tx('rbb.tpl')}" data-i18n-aria-label="rbb.tpl"><option value="ur_pick_place" data-i18n="rbb.ur_opt">${tx('rbb.ur_opt')}</option></select></div>
        <div class="rb-upload"><div class="rb-upload-title"><span aria-hidden="true">01</span><label for="rb_tree" data-i18n="rbb.tree">${tx('rbb.tree')}</label></div><p data-i18n="rbb.tree_note">${tx('rbb.tree_note')}</p><input id="rb_tree" type="file" accept=".xml,application/xml,text/xml"></div>
        <div class="rb-upload"><div class="rb-upload-title"><span aria-hidden="true">02</span><label for="rb_models" data-i18n="rbb.models">${tx('rbb.models')}</label></div><p data-i18n="rbb.models_note">${tx('rbb.models_note')}</p><input id="rb_models" type="file" accept=".xml,application/xml,text/xml"></div>
        <div><label for="rb_description" data-i18n="rbb.req">${tx('rbb.req')}</label><textarea id="rb_description" maxlength="20000"></textarea><p id="rb_method"></p></div><p class="muted" id="rb_limits" data-i18n="rbb.caps">${tx('rbb.caps')}</p>
        <div id="rb_error" role="alert" hidden></div>
        <button type="submit" class="dq-send rb-submit" data-i18n="rbb.go">${tx('rbb.go')}</button><a class="rb-history-link" href="#jobs" data-i18n="rbb.history">${tx('rbb.history')}</a>
      </form></div>
      <section class="rb-workbench card"><div class="rb-section-title"><h3 data-i18n="rbb.area">${tx('rbb.area')}</h3><span id="rb_stage" class="rb-soft-tag" role="status" data-i18n="rbb.waiting">${tx('rbb.waiting')}</span></div>
        <div id="rb_welcome" class="rb-welcome"><div class="rb-empty-mark" aria-hidden="true">◇</div><h3 data-i18n="rbb.w_title">${tx('rbb.w_title')}</h3><p><span data-i18n="rbb.w1">${tx('rbb.w1')}</span><br><span data-i18n="rbb.w2">${tx('rbb.w2')}</span></p><div class="rb-feature-list"><div><b data-i18n="rbb.f1">${tx('rbb.f1')}</b><span data-i18n="rbb.f1n">${tx('rbb.f1n')}</span></div><div><b data-i18n="rbb.f2">${tx('rbb.f2')}</b><span data-i18n="rbb.f2n">${tx('rbb.f2n')}</span></div><div><b data-i18n="rbb.f3">${tx('rbb.f3')}</b><span data-i18n="rbb.f3n">${tx('rbb.f3n')}</span></div></div></div>
        <section class="rb-content" data-testid="robotics-run" hidden></section>
      </section></div>`;
    const form = doc.getElementById('rb_form'), runPanel = panel.querySelector('[data-testid="robotics-run"]');
    const error = doc.getElementById('rb_error');
    let controller;
    function render(state) {
      const robotOption = select.querySelector('[value="robotics"]');
      if (state.enabled && !robotOption) {
        const option = doc.createElement('option'); option.value = 'robotics'; option.dataset.i18n = 'build.recipe_robot'; option.textContent = tx('build.recipe_robot'); select.append(option);
      } else if (!state.enabled && robotOption) robotOption.remove();
      select.value = robotic && state.enabled ? 'robotics' : 'data';
      form.querySelector('button').disabled = !state.enabled || state.busy || state.build_ready===false;
      error.hidden = !state.error; error.textContent = state.error ? (state.error.code==='configuration_error'?tx('rbb.e_cfg'):'')+ui.errorText(state.error) : '';
      doc.getElementById('rb_method').textContent=state.building_method==='legacy_xml'?tx('rbb.m_legacy'):state.building_method==='llm_tbox_abox'?tx('rbb.m_llm'):'';
      if(state.session){global.location.hash='#build?recipe=robotics&session='+encodeURIComponent(state.session.session_id);return;}
      const row = state.run;
      runPanel.hidden = !row;
      doc.getElementById('rb_welcome').hidden = !!row;
      doc.getElementById('rb_stage').textContent = state.busy ? tx('rbb.sending') : row ? ui.statusText(row.status) : tx('rbb.waiting');
      if (!row) return;
      const e = ui.escape, ref = row.output_asset_ref;
      runPanel.dataset.runId = row.run_id; runPanel.dataset.status = row.status;
      runPanel.innerHTML = `<div class="rb-heading"><span class="tag">${e(ui.statusText(row.status))}</span><h3>${e(row.build_input?.name)}</h3><details class="rb-run-meta"><summary data-i18n="rbb.detail">${tx('rbb.detail')}</summary><code>${e(row.run_id)}</code></details></div>
        ${row.retry_of ? `<p>${tx('rbb.retry_of')} <a href="${e(ui.runLink(row.retry_of))}">${e(row.retry_of)}</a></p>` : ''}
        <ol class="rb-events">${state.events.map(event => `<li data-event-seq="${e(event.seq)}"><span>${e(event.seq)} · ${e(ui.statusText(event.payload?.status || event.payload?.stage || event.kind))}</span><small>${e(event.created_at || '')}</small></li>`).join('')}</ol>
        ${row.result ? ui.readiness(row.result) + ui.issues(row.result.issues) : `<p class="muted" data-i18n="rbb.bg">${tx('rbb.bg')}</p>`}
        ${ui.sources(row.build_input?.sources)}
        <div class="rb-actions">${ref ? `<a href="${e(global.RoboticsTask.link(ref.ontology_id,ref.version_id))}" data-i18n="rbb.p3">${tx('rbb.p3')}</a><a href="${e(ui.versionLink(ref.ontology_id,ref.version_id))}" data-i18n="rbb.candidate">${tx('rbb.candidate')}</a>` : ''}
        ${['failed','interrupted'].includes(row.status) && state.enabled ? `<button type="button" data-retry data-i18n="rbb.retry">${tx('rbb.retry')}</button>` : ''}</div>
        ${ui.downloads(row.artifacts)}<div data-download-error role="alert" hidden></div>`;
      const retryButton = runPanel.querySelector('[data-retry]');
      if (retryButton) { retryButton.disabled = state.busy; retryButton.onclick = () => controller.retry(); }
      ui.bindDownloads(runPanel);
      // Admission already happened; recording a deep link never submits again.
      if (robotic && global.location.hash !== ui.runLink(row.run_id)) {
        routeKey = 'robotics:' + row.run_id;
        global.history.replaceState(null, '', ui.runLink(row.run_id));
      }
    }
    controller = createController({onChange:render}); active = controller;
    select.onchange = () => { global.location.hash = select.value === 'robotics' ? '#build?recipe=robotics' : '#build'; };
    const sync = () => controller.setDraft({description:doc.getElementById('rb_description').value,name:doc.getElementById('rb_name').value, profile:doc.getElementById('rb_profile').value,
      behavior_tree:doc.getElementById('rb_tree').files[0] || null, node_models:doc.getElementById('rb_models').files[0] || null});
    form.oninput = sync; form.onchange = sync;
    form.onsubmit = event => { event.preventDefault(); sync(); controller.submit(); };
    controller.init().then(async () => {
      if (active !== controller) return;
      select.disabled = false; form.hidden = false;
      doc.getElementById('rb_limits').textContent = controller.snapshot().enabled
        ? tx('rbb.limits',{n:Math.round(controller.snapshot().limits.file_bytes / 1024 / 1024)}) : tx('rbb.e_caps');
      if (runId) await controller.openRun(runId);
    });
  }
  global.RoboticsBuild = {createController, page};
})(window);
