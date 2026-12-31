/* Fixed asset versions, catalog and safe artifact presentation — DR-145 / DR-146 / DR-155. */
(function (global) {
  'use strict';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const errorText = error => [error.status ? `HTTP ${error.status}` : '', error.code, error.message].filter(Boolean).join(' · ');
  // 已删除本体的版本只能在 state=deleted 的历史视图里打开
  const versionLink = (oid, vid, deleted) => '#library?asset=' + encodeURIComponent(oid) + '&version=' + encodeURIComponent(vid) + (deleted ? '&state=deleted' : '');
  const runLink = rid => '#build?recipe=robotics&run=' + encodeURIComponent(rid);
  const assetIcon = '<svg aria-hidden="true" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></svg>';
  const domainIcon = domain => '<svg aria-hidden="true" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' + (domain === 'robotics'
    ? '<rect x="4" y="7" width="16" height="13" rx="3"/><path d="M12 7V4M2 12v4m20-4v4M9 16h6"/><circle cx="12" cy="3" r="1"/><circle cx="8.5" cy="12" r="1"/><circle cx="15.5" cy="12" r="1"/>'
    : '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>') + '</svg>';
  const statusText = status => ({queued:tx('lib.st.queued'), running:tx('lib.st.running'), completed:tx('lib.st.completed'), failed:tx('lib.st.failed'), interrupted:tx('lib.st.interrupted'),
    computing:tx('lib.st.computing'), committing:tx('lib.st.committing'), candidate:tx('lib.st.candidate'), published:tx('lib.st.published'), retired:tx('lib.st.retired')})[status] || status || tx('lib.st.none');
  async function readJSON(fetcher,url,options={}) {
    const abort=new AbortController(),parent=options.signal;
    let timer,onAbort;
    const cancelled=new Promise((_resolve,reject)=>{
      onAbort=()=>{abort.abort();reject(Object.assign(new Error(tx('lib.cancelled')),{name:'AbortError'}));};
      if(parent?.aborted){onAbort();return;}
      parent?.addEventListener('abort',onAbort,{once:true});
      timer=global.setTimeout(()=>{abort.abort();reject(Object.assign(new Error(tx('lib.timeout')),{name:'TimeoutError',code:'request_timeout'}));},30000);
    });
    try {
      return await Promise.race([cancelled,(async()=>{
        if(abort.signal.aborted)throw Object.assign(new Error(tx('lib.cancelled')),{name:'AbortError'});
        const response=await fetcher(url,{...options,signal:abort.signal});
        let body;
        try{body=await response.json();}catch(error){if(abort.signal.aborted)throw error;throw Object.assign(new Error(tx('lib.http_json',{n:response.status})),{status:response.status});}
        if(!response.ok)throw Object.assign(new Error(body.error?.message||body.error||tx('lib.http',{n:response.status})),{status:response.status,code:body.error?.code});
        return body;
      })()]);
    } finally {
      if(timer!==undefined)global.clearTimeout(timer);
      parent?.removeEventListener('abort',onAbort);
    }
  }
  const json = (fetcher,url) => readJSON(fetcher,url);
  function createController(options = {}) {
    const fetcher = options.fetch || global.fetch.bind(global), emit = options.onChange || (() => {});
    let state = {items:[], detail:null, error:null, loading:false, catalogLoaded:false}, dead = false, catalogToken = 0, detailToken = 0;
    const snapshot = () => ({...state, items:[...state.items]});
    const notify = () => { if (!dead) emit(snapshot()); };
    const failure = e => ({message:e.message || String(e), status:e.status, code:e.code});
    return {
      snapshot,
      async loadCatalog({domain,state:filter} = {}) {
        const token = ++catalogToken;
        state.error = null; state.loading=true; notify();
        try {
          const query=[];if(domain)query.push('domain='+encodeURIComponent(domain));if(filter&&filter!=='active')query.push('state='+encodeURIComponent(filter));
          const body = await json(fetcher, '/api/ontology-assets' + (query.length?'?'+query.join('&'):''));
          if (dead || token !== catalogToken) return;
          state.items = body.items || []; state.error = null; state.loading=false; state.catalogLoaded=true;
        } catch (e) { if (dead || token !== catalogToken) return; state.items = []; state.error = failure(e); state.loading=false; state.catalogLoaded=true; }
        notify();
      },
      async openVersion(oid, vid, deleted) {
        const token = ++detailToken;
        state.detail = null; state.error = null; notify();
        try {
          const body = await json(fetcher, '/api/ontology-assets/' + encodeURIComponent(oid) + '/versions/' + encodeURIComponent(vid) + (deleted ? '?state=deleted' : ''));
          if (dead || token !== detailToken) return;
          if (body.ontology_id !== oid || body.version_id !== vid) throw new Error(tx('lib.mismatch'));
          state.detail = body; state.error = null;
        } catch (e) { if (dead || token !== detailToken) return; state.error = failure(e); }
        notify();
      },
      dispose() { dead = true; catalogToken++; detailToken++; }
    };
  }
  function readiness(result = {}) {
    if(result.status==='designed'&&result.contract?.id==='robotics-design')return '<div class="rb-readiness"><span>'+tx('lib.r.design')+'</span><span>'+tx('lib.r.bt')+(result.task_readiness==='supported'?tx('lib.r.yes'):tx('lib.r.no'))+'</span><span>'+tx('lib.r.exec_no')+'</span></div>';
    const structure = result.validation?.shacl_conforms === true && result.status === 'built' ? tx('lib.r.pass') : result.status === 'error' ? tx('lib.r.fail') : tx('lib.st.none');
    return `<div class="rb-readiness"><span>${tx('lib.r.structure')}${structure}</span><span>${tx('lib.r.task')}${result.task_readiness === 'not_assessed' ? tx('lib.r.not_assessed') : escape(result.task_readiness || tx('lib.r.not_assessed'))}</span><span>${tx('lib.r.exec')}${result.execution_readiness === 'not_verified' ? tx('lib.r.unverified') : escape(result.execution_readiness || tx('lib.r.unverified'))}</span></div>`;
  }
  function issues(rows = []) {
    return rows?.length ? '<h4>'+tx('lib.issues')+'</h4>' + rows.map(issue => `<div class="rb-issue"><b>${escape(issue.code)}</b><p>${escape(issue.message)}</p><p>${escape(issue.source_role)} · ${escape(issue.source_asset_id)}</p><pre>${escape(JSON.stringify(issue.location || {}, null, 2))}</pre></div>`).join('') : '';
  }
  function sourceSize(bytes) {
    if (!Number.isSafeInteger(bytes) || bytes < 0) return tx('lib.no_size');
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }
  function sources(rows = [], {expanded = true} = {}) {
    const labels = {behavior_tree:tx('lib.src.bt'),node_models:tx('lib.src.nodes'),imported_ontology:tx('lib.src.owl'),demo_supplement:tx('lib.src.demo'),evidence:tx('lib.src.evidence'),data_snapshot:tx('lib.src.data')};
    return rows?.length ? `<details class="rb-sources"${expanded ? ' open' : ''}><summary>${tx('lib.sources')}</summary><p class="rb-source-note">${tx('lib.sources_note')}</p>` + rows.map(source => `<div class="rb-source-file"><svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6Z"/><path d="M14 3v6h6M8 13h8M8 17h5"/></svg><div><b>${escape(labels[source.role] || tx('lib.src.file'))}</b><p>${escape(sourceSize(source.byte_size))}</p></div></div>`).join('') + '</details>' : '';
  }
  function downloads(rows = []) {
    return '<div class="rb-actions rb-downloads">' + (rows || []).filter(a => ['ontology','data_ontology','validation','manifest'].includes(a.kind)).map(a =>
      `<a href="${escape(a.download_url)}" data-artifact-name="${escape(a.name || a.version_id + '-' + a.kind + (a.kind === 'ontology' ? '.owl' : '.json'))}">${({ontology:tx('lib.dl.owl'),data_ontology:tx('lib.dl.json'),validation:tx('lib.dl.report'),manifest:tx('lib.dl.manifest')})[a.kind]}</a>`).join('') + '</div>';
  }
  function bindDownloads(container) {
    container.querySelectorAll('[data-artifact-name]').forEach(link => { link.onclick = async event => {
      event.preventDefault();
      const message = container.querySelector('[data-download-error]');
      message.hidden = true; message.textContent = '';
      try {
        const url = new URL(link.getAttribute('href'), global.location.origin);
        if (url.origin !== global.location.origin || !(/^\/api\/domain-runs\/[^/]+\/artifacts\/[^/]+$/.test(url.pathname) || /^\/api\/ontology-assets\/[^/]+\/versions\/[^/]+\/(payload|data-payload|exports\/json|artifacts\/[^/]+)$/.test(url.pathname))) throw new Error(tx('lib.dl.bad'));
        const response = await global.fetch(url.href);
        if (!response.ok) {
          let body; try { body = await response.json(); } catch (_) { body = {}; }
          throw new Error(errorText({status:response.status, code:body.error?.code, message:body.error?.message || tx('lib.dl.failed')}));
        }
        const blob = await response.blob(), objectUrl = URL.createObjectURL(blob), anchor = global.document.createElement('a');
        anchor.href = objectUrl; anchor.download = link.dataset.artifactName; anchor.hidden = true;
        global.document.body.append(anchor); anchor.click(); anchor.remove();
        global.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
      } catch (e) { message.textContent = e.message; message.hidden = false; }
    }; });
  }
  // 切换语言时重画当前页面
  function redraw(){routeKey=null;page('library');}
  let active = null, routeKey = null, jobsGeneration = 0, jobsActive = false;
  function page(pageName) {
    if (pageName !== 'jobs') { jobsGeneration++; jobsActive = false; }
    else if (!jobsActive) { jobsActive = true; loadJobs(); }
    if (pageName !== 'library' || new URLSearchParams(global.location.hash.split('?')[1] || '').get('tab') === 'knowledge') { active?.dispose(); active = null; routeKey = null; return; }
    const params = new URLSearchParams(global.location.hash.startsWith('#library?') ? global.location.hash.split('?')[1] : '');
    const oid = params.get('asset'), vid = params.get('version'), key = (oid || '') + ':' + (vid || '')+':'+params.get('domain')+':'+params.get('state');
    if (active && routeKey === key) return;
    active?.dispose(); routeKey = key;
    const doc = global.document, host = doc.getElementById('ra_host'), version = !!(oid || vid);
    host.innerHTML = version ? '<section class="ra-detail" data-testid="robotics-version"><p class="ra-empty" role="status">'+tx('lib.reading')+'</p></section>' :
      `<div class="ra-toolbar card"><label for="ra_domain">${tx('lib.domain')}</label><select id="ra_domain" aria-label="${tx('lib.domain')}"><option value="">${tx('lib.all_domains')}</option><option value="data">${tx('lib.data')}</option><option value="robotics">${tx('lib.robotics')}</option></select><label for="ra_state">${tx('lib.show')}</label><select id="ra_state" aria-label="${tx('lib.state')}"><option value="active">${tx('lib.catalog')}</option><option value="deleted">${tx('lib.trash')}</option></select><div class="ra-import-host"></div><a class="ra-button ra-hero-action" href="#build">${tx('lib.build')}</a></div><div data-testid="ontology-catalog" class="rb-catalog ra-catalog"></div>`;
    if(!version)global.RoboticsTask?.importButton(host.querySelector('.ra-import-host'));
    const legacy = doc.getElementById('lib_legacy'); if (legacy) legacy.hidden = version;
    const graphs = {};
    const draw = state => {
      if (version) {
        const panel = host.querySelector('[data-testid="robotics-version"]'), d = state.detail;
        for (const key of ['ontologyId','versionId','publicationState']) delete panel.dataset[key];
        if (state.error) { panel.innerHTML = `<div role="alert">${escape(errorText(state.error))}</div>`; return; }
        if (!d) { panel.innerHTML = '<p class="ra-empty" role="status">'+tx('lib.reading')+'</p>'; return; }
        panel.dataset.ontologyId = d.ontology_id; panel.dataset.versionId = d.version_id; panel.dataset.publicationState = d.publication_state;
        if (d.asset?.domain === 'robotics') {
          try { global.OntologyDetail.mount(panel, d, {icon:domainIcon('robotics')}); }
          catch (error) { panel.innerHTML = `<div role="alert">${escape(error.message)}</div>`; }
          return;
        }
        const counts = d.result?.validation?.ontology_counts || {};
        const session=d.design?.session_ref?.id;
        const designLink=session?'#build?recipe=robotics&session='+encodeURIComponent(session):null;
        panel.innerHTML = `<a class="ra-back" href="#library"><span aria-hidden="true">← </span>${tx('lib.back')}</a>
          <section class="card ra-overview"><div class="ra-detail-heading"><div class="ra-icon">${domainIcon(d.asset?.domain)}</div><div class="ra-title"><span class="rt-eyebrow">${d.asset?.domain === 'robotics' ? tx('lib.robotics') : tx('lib.data')} · ${tx('lib.detail')}</span><h2>${escape(d.asset?.name || tx('lib.untitled'))}</h2><p>${tx('lib.now')}${escape(d.version_number)}</p></div><span class="rb-soft-tag">${escape(statusText(d.publication_state))}</span></div>
          <div class="ra-detail-actions">${d.asset?.domain === 'robotics' ? `<a class="ra-button ra-primary" href="${escape(global.RoboticsTask.link(d.ontology_id,d.version_id,d.metadata?.mode||d.publication_mode||'real')+'&assess=1')}">${tx('lib.make_bt')}<span aria-hidden="true">→</span></a><a class="ra-button" href="${escape(global.RoboticsViews.link(d.ontology_id,d.version_id))}">${tx('lib.open')}</a>` : ''}${d.design||d.application_design?`<a href="/api/ontology-assets/${escape(d.ontology_id)}/versions/${escape(d.version_id)}/exports/json">${tx('lib.dl.full')}</a><a href="${escape(d.payload_url)}">${tx('lib.dl.owl')}</a><a href="${escape(global.RoboticsViews.link(d.ontology_id,d.version_id))}">${tx('lib.open')}</a><p>${escape((d.application_compatibility?.reasons||[tx('lib.not_checked')]).join('; '))}</p>`:downloads(d.artifacts)}</div><div data-download-error role="alert" hidden></div></section>
          ${d.asset?.domain === 'robotics' ? `<section class="card ra-section"><div class="ra-section-heading"><h3>${tx('lib.validation')}</h3><span>${tx('lib.validation_note')}</span></div>${readiness(d.result || {status:d.validation?.shacl_conforms ? 'built' : undefined, validation:d.validation})}</section>` : ''}
          ${Object.keys(counts).length ? `<section class="card ra-section"><div class="ra-section-heading"><h3>${tx('lib.overview')}</h3><span>${tx('lib.overview_note')}</span></div><div class="rb-counts">${Object.entries(counts).map(([kind,n]) => `<div><strong data-count-kind="${escape(kind)}">${escape(n)}</strong><span>${escape(({AtomicSkill:tx('lib.k.atomic'),CompositeSkill:tx('lib.k.composite'),SkillInvocation:tx('lib.k.call'),DataReference:tx('lib.k.data'),ImplementationConfiguration:tx('lib.k.impl'),ParameterBinding:tx('lib.k.binding'),SkillParameter:tx('lib.k.parameter')})[kind] || kind)}</span></div>`).join('')}</div></section>` : ''}
          ${d.sources?.length || d.build_run_id || d.asset?.domain === 'robotics' ? `<section class="card ra-section ra-provenance"><div class="ra-section-heading"><h3>${tx('lib.origin')}</h3><span>${tx('lib.origin_note')}</span></div>${sources(d.sources,{expanded:false})}<div class="ra-secondary-links">${d.build_run_id ? `<a href="${escape(designLink||runLink(d.build_run_id))}">${tx('lib.view_run')}</a>` : ''}${d.design ? (designLink?`<a href="${escape(designLink)}">${tx('lib.edit_design')}</a>`:'') : d.asset?.domain === 'robotics' ? `<a aria-label="${tx('lib.keep_up')}" href="${escape(versionLink(d.ontology_id,d.version_id) + '&tab=knowledge')}">${tx('lib.keep_up')} →</a>` : ''}</div></section>` : ''}${issues(d.result?.issues)}`;
        bindDownloads(panel);
        global.OntologyLifecycle?.attach(panel,{...d,name:d.asset?.name},()=>{global.location.hash='#library';});
      } else {
        const list = host.querySelector('[data-testid="ontology-catalog"]');
        if (state.error) { list.innerHTML = `<div role="alert">${escape(errorText(state.error))}</div>`; return; }
        if(state.loading||!state.catalogLoaded){list.innerHTML='<div class="card ra-empty" role="status">'+tx('lib.loading')+'</div>';return;}
        list.innerHTML = state.items.map(item => {
          const legacy = item.entry_kind === 'legacy_reference';
          const title = escape(item.name || item.legacy_key || tx('lib.untitled'));
          const link = item.lifecycle?.state==='deleted'&&item.version_id ? `<a href="${escape(versionLink(item.ontology_id,item.version_id,true))}">${tx('lib.fixed')}</a>` : legacy || (item.domain === 'data' && item.legacy_key)
            ? `<a href="#graph=${escape(encodeURIComponent(item.legacy_key))}">${tx('lib.open_data')}</a>`
            : item.domain==='robotics'&&item.version_id ? `<a href="${escape(global.RoboticsViews.link(item.ontology_id,item.version_id))}">${tx('lib.open')}</a>`
            : item.version_id ? `<a href="${escape(versionLink(item.ontology_id,item.version_id))}">${tx('lib.fixed')}</a>` : '<span class="muted">'+tx('lib.no_version')+'</span>';
          // 数据本体的登记状态固定是候选,不代表还有待审内容,所以不显示;机器人本体按版本发布,照常显示(DR-256)
          const tag = item.lifecycle?.state==='deleted' ? tx('lib.deleted') : legacy ? tx('lib.unregistered') : item.domain==='data'&&item.publication_state==='candidate' ? '' : statusText(item.publication_state);
          const graph = graphs[item.legacy_key], size = graph ? tx('lib.size',{n:graph.nodes,m:graph.edges}) : '';
          return `<article class="card ra-asset" ${legacy ? `data-legacy-key="${escape(item.legacy_key)}"` : `data-ontology-id="${escape(item.ontology_id)}"`}><div class="ra-card-top"><span class="ra-icon">${domainIcon(legacy ? 'data' : item.domain)}</span>${tag?`<span class="rb-soft-tag"${item.lifecycle?.state==='deleted'?' role="status"':''}>${escape(tag)}</span>`:''}</div><span class="rt-eyebrow">${legacy ? tx('lib.legacy') : item.domain === 'robotics' ? tx('lib.robotics') : tx('lib.data')}</span><h3>${title}</h3><p class="ra-version">${escape(size || (item.version_number ? tx('lib.version')+item.version_number : tx('lib.keep')))}</p><div class="ra-card-actions">${link}${graph?.queryable&&global.dqStartFromOntology ? `<button type="button" class="ghost" data-ask="${escape(item.legacy_key)}">${tx('lib.ask')}</button>` : ''}</div></article>`;
        }).join('') || '<div class="card ra-empty"><div class="rb-empty-mark" aria-hidden="true">◇</div><h3>'+tx('lib.none_title')+'</h3><p>'+tx('lib.none_note')+'</p></div>';
        list.querySelectorAll('[data-ask]').forEach(button=>{button.onclick=()=>global.dqStartFromOntology(button.dataset.ask);});
        state.items.forEach(item=>{if(!item.ontology_id)return;const card=list.querySelector('[data-ontology-id="'+CSS.escape(item.ontology_id)+'"]');if(card)global.OntologyLifecycle?.attach(card,item,()=>controller.loadCatalog({domain:doc.getElementById('ra_domain').value,state:doc.getElementById('ra_state').value}));});
      }
    };
    const controller = createController({onChange:draw});
    active = controller;
    if (!version) json(global.fetch.bind(global),'/api/graphs').then(rows=>{for(const g of rows||[])graphs[g.id]=g;if(active===controller)draw(controller.snapshot());}).catch(()=>{});   // 取不到规模时卡片只显示版本
    if (version) controller.openVersion(oid || '', vid || '', params.get('state') === 'deleted');
    else {
      doc.getElementById('ra_domain').onchange = event => {
        if (legacy) legacy.hidden = event.target.value === 'robotics'||doc.getElementById('ra_state').value==='deleted';
        controller.loadCatalog({domain:event.target.value,state:doc.getElementById('ra_state')?.value});
      };
      doc.getElementById('ra_state').onchange=()=>{if(legacy)legacy.hidden=doc.getElementById('ra_domain').value==='robotics'||doc.getElementById('ra_state').value==='deleted';controller.loadCatalog({domain:doc.getElementById('ra_domain').value,state:doc.getElementById('ra_state').value});};
      const domain=params.get('domain')||'',filter=params.get('state')==='deleted'?'deleted':'active';
      doc.getElementById('ra_domain').value=['data','robotics'].includes(domain)?domain:'';doc.getElementById('ra_state').value=filter;
      if(legacy)legacy.hidden=domain==='robotics'||filter==='deleted';
      controller.loadCatalog({domain:doc.getElementById('ra_domain').value,state:filter});
    }
  }
  async function loadJobs(offset = 0) {
    const token = ++jobsGeneration, host = global.document.getElementById('ra_jobs');
    host.innerHTML = '<p>'+tx('lib.jobs_loading')+'</p>';
    try {
      const body = await json(global.fetch.bind(global), '/api/domain-runs?operation=build_ontology&limit=20&offset=' + offset);
      if (token !== jobsGeneration) return;
      host.innerHTML = '<h3>'+tx('lib.jobs_title')+'</h3>' + body.items.map(row => `<article class="rb-history"><a href="${escape(runLink(row.run_id))}">${escape(row.build_input?.name || row.run_id)}</a><span>${escape(statusText(row.status))}</span><small>${escape(row.run_id)}</small></article>`).join('') +
        (!body.items.length ? '<p class="muted">'+tx('lib.jobs_none')+'</p>' : '') + '<div class="rb-actions">' + (offset ? '<button data-prev>'+tx('lib.prev')+'</button>' : '') + (body.items.length === 20 ? '<button data-next>'+tx('lib.next')+'</button>' : '') + '</div>';
      host.querySelector('[data-prev]')?.addEventListener('click', () => loadJobs(offset - 20));
      host.querySelector('[data-next]')?.addEventListener('click', () => loadJobs(offset + 20));
    } catch (e) { if (token === jobsGeneration) host.innerHTML = `<div role="alert">${escape(e.message)}</div>`; }
  }
  global.RoboticsAssets = {readJSON, createController, page, redraw, escape, errorText, statusText, runLink, versionLink, readiness, issues, sources, downloads, bindDownloads};
})(window);
