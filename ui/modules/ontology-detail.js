/* Fixed-version ontology detail, bounded tables and independent status axes — DR-155. */
(function (global) {
  'use strict';
  const esc = value => global.RoboticsAssets.escape(value);
  const tx = (key, vars) => global.tx(key, vars);
  const tabNames = () => [tx('od.tab.overview'), tx('od.tab.terms'), tx('od.tab.facts'), tx('od.source')];
  const size = 25, TABS = 4;
  function applicationState(summary = {}) {
    if (!summary.status || summary.status === 'not_assessed') return tx('od.app.none');
    if (summary.freshness !== 'current') return tx('od.app.stale');
    return summary.status === 'supported' ? tx('od.app.ok') : tx('od.app.gaps');
  }
  function mount(host, detail, {icon = ''} = {}) {
    const A = global.RoboticsAssets, view = detail.detail_view;
    if (!view || ['ontology_id', 'version_id', 'payload_sha256'].some(key => view[key] !== detail[key]) ||
        ['classes', 'object_properties', 'data_properties', 'individuals', 'object_assertions', 'data_assertions'].some(key => !Array.isArray(view[key]))) {
      throw Error(tx('od.mismatch'));
    }
    const labels = new Map([...view.classes, ...view.object_properties, ...view.data_properties, ...view.individuals].map(row => [row.id, row.label || row.id]));
    const nameOf = id => labels.get(id) || (id.startsWith('_:') ? tx('od.anonymous') : id);
    const names = ids => (ids || []).map(nameOf).join('、');
    const sorted = [...view.individuals].sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
    const oid = encodeURIComponent(detail.ontology_id), vid = encodeURIComponent(detail.version_id);
    const base = '/api/ontology-assets/' + oid + '/versions/' + vid;
    const taskLink = global.RoboticsTask.link(detail.ontology_id, detail.version_id, detail.metadata?.mode || detail.publication_mode || 'real') + '&assess=1';
    const graphLink = global.RoboticsViews.link(detail.ontology_id, detail.version_id,
      'interactive-ontology-graph', detail.lifecycle?.state === 'deleted');
    const method = detail.metadata?.method || (detail.application_design ? 'application_adaptation' : detail.design ? 'llm_tbox_abox' : detail.build_run_id ? 'legacy_xml' : '');
    const methodText = ({llm_tbox_abox:tx('od.m.llm'), legacy_xml:tx('od.m.xml'), application_adaptation:tx('od.m.app')})[method] || tx('od.m.unknown');
    const report = detail.design?.report || detail.application_design?.coverage || {};
    const partial = ['missing_terms', 'omitted_information', 'skipped_assertions', 'skipped_instances'].some(key => report[key]?.length);
    const session = detail.design?.session_ref?.id;
    const designLink = session ? '#build?recipe=robotics&session=' + encodeURIComponent(session) : null;
    const historyLink = detail.metadata?.adaptation_id ? '#robotics-task?adaptation=' + encodeURIComponent(detail.metadata.adaptation_id) : designLink || A.runLink(detail.build_run_id);
    const historyLabel = detail.metadata?.adaptation_id ? tx('od.hist.app') : tx('od.hist.run');
    const classCount = sorted.reduce((total, row) => total + row.class_ids.length, 0);
    const counts = [[tx('od.n.classes'), view.classes.length], [tx('od.n.op'), view.object_properties.length],
      [tx('od.n.dp'), view.data_properties.length], [tx('od.n.ind'), sorted.length], [tx('od.n.ca'), classCount],
      [tx('od.n.oa'), view.object_assertions.length], [tx('od.n.da'), view.data_assertions.length]];
    let active = 0, page = 0, query = '', type = '', group = '';
    const positions = new Map();
    host.innerHTML = `<a class="ra-back" href="#library">${tx('od.back')}</a>
      <section class="card ra-overview"><div class="ra-detail-heading"><div class="ra-icon">${icon}</div><div class="ra-title"><span class="rt-eyebrow">${tx('od.eyebrow')}</span><h2>${esc(detail.asset?.name || tx('od.unnamed'))}</h2><p>${tx('od.version',{n:esc(detail.version_number),method:esc(methodText)})}</p></div><span class="rb-soft-tag">${esc(A.statusText(detail.publication_state))}</span></div>
      <div class="ra-detail-actions"><a class="ra-button ra-primary" href="${esc(taskLink)}">${tx('od.bt')} <span aria-hidden="true">→</span></a><a class="ra-button" href="${esc(graphLink)}">${tx('od.graph')}</a>
      <a href="${base}/exports/json" data-artifact-name="${esc(detail.version_id)}-complete.json">${tx('od.json')}</a><a href="${base}/payload" data-artifact-name="${esc(detail.version_id)}.owl">${tx('od.owl')}</a></div><div data-download-error role="alert" hidden></div></section>
      <section class="od-summary" aria-label="${tx('od.summary')}">${counts.map(([label, value]) => `<div class="card"><strong aria-label="${tx('od.count',{name:label})}">${value}</strong><span>${label}</span></div>`).join('')}</section>
      <div class="od-tabs" role="tablist" aria-label="${tx('od.detail')}">${tabNames().map((name, i) => `<button type="button" role="tab" id="od-tab-${i}" aria-controls="od-panel" aria-selected="${i === 0}" tabindex="${i === 0 ? 0 : -1}" data-tab="${i}">${name}</button>`).join('')}</div>
      <section id="od-panel" class="card ra-section od-panel" role="tabpanel" aria-labelledby="od-tab-0" tabindex="0"></section>`;
    const panel = host.querySelector('#od-panel');

    function table(name, heads, rows, key) {
      return `<div class="rd-table"><table aria-label="${esc(name)}"><thead><tr>${heads.map(head => `<th scope="col">${esc(head)}</th>`).join('')}</tr></thead><tbody>${rows.map(row => `<tr>${row.map((value, index) => `<td>${key === 'individuals' && index === 2 ? `<code tabindex="0" title="${esc(value)}">${esc(String(value).split(/[\/#]/).pop() || value)}</code>` : esc(value)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    }
    function paged(name, heads, rows, renderRow, key) {
      const index = Math.min(positions.get(key) || 0, Math.max(0, Math.ceil(rows.length / size) - 1));
      positions.set(key, index);
      return `<section class="od-list"><h3>${tx('od.titled',{name:esc(name),n:rows.length})}</h3>${rows.length ? table(name, heads, rows.slice(index * size, (index + 1) * size).map(renderRow)) : `<p class="ra-empty">${tx('od.empty')}</p>`}
        ${rows.length > size ? `<div class="od-pagination"><span>${tx('od.page',{n:index + 1,all:Math.ceil(rows.length / size)})}</span><button class="ghost" data-page-key="${key}" data-step="-1" ${index === 0 ? 'disabled' : ''} aria-label="${tx('od.prev.of',{name:esc(name)})}">${tx('od.prev')}</button><button class="ghost" data-page-key="${key}" data-step="1" ${(index + 1) * size >= rows.length ? 'disabled' : ''} aria-label="${tx('od.next.of',{name:esc(name)})}">${tx('od.next')}</button></div>` : ''}</section>`;
    }
    function states() {
      const conforms = detail.validation?.shacl_conforms ?? detail.result?.validation?.shacl_conforms;
      const structure = conforms === true ? tx('od.s.ok') : conforms === false ? tx('od.s.bad') : tx('od.s.none');
      return `<div class="od-states"><div><span>${tx('od.s.design')}</span><strong>${esc(structure)}</strong></div><div><span>${tx('od.s.app')}</span><strong>${esc(applicationState(detail.application_compatibility))}</strong></div><div><span>${tx('od.s.task')}</span><strong>${tx('od.s.unrated')}</strong><small>${tx('od.s.notask')}</small></div><div><span>${tx('od.s.run')}</span><strong>${tx('od.s.unrun')}</strong></div></div>`;
    }
    function advanced(label, raw = 'view') {
      return `<details class="od-advanced"><summary>${esc(label)}</summary><div data-raw="${raw}"></div></details>`;
    }
    function renderInstances() {
      const needle = query.trim().toLocaleLowerCase();
      const items = sorted.filter(row => (!group || row.group === group) && (!type || row.class_ids.includes(type)) &&
        (!needle || (row.label || '').toLocaleLowerCase().includes(needle) || row.id.toLocaleLowerCase().includes(needle)));
      const pages = Math.max(1, Math.ceil(items.length / size));
      page = Math.min(page, pages - 1);
      const results = panel.querySelector('[data-instance-results]');
      let empty = tx('od.e.nomatch');
      if (!sorted.length) empty = tx('od.e.noind');
      else if (group === 'business' && !sorted.some(row => row.group === 'business')) empty = tx('od.e.nobiz');
      results.innerHTML = `${items.length ? table(tx('od.list.ind'), [tx('od.h.name'), tx('od.h.class'), tx('od.h.id')], items.slice(page * size, (page + 1) * size).map(row => [row.label || row.id, names(row.class_ids), row.id]), 'individuals') : `<p class="ra-empty" role="status">${empty}</p>`}
        <div class="od-pagination"><span role="status">${tx('od.total',{n:items.length,p:page + 1,all:pages})}</span><button type="button" class="ghost" data-instance-step="-1" ${page === 0 ? 'disabled' : ''}>${tx('od.prev')}</button><button type="button" class="ghost" data-instance-step="1" ${page + 1 >= pages ? 'disabled' : ''}>${tx('od.next')}</button></div>`;
      results.querySelectorAll('[data-instance-step]').forEach(button => { button.onclick = () => { page += Number(button.dataset.instanceStep); renderInstances(); }; });
    }
    function render() {
      host.querySelectorAll('[role=tab]').forEach((button, i) => { button.setAttribute('aria-selected', String(i === active)); button.tabIndex = i === active ? 0 : -1; });
      panel.setAttribute('aria-labelledby', 'od-tab-' + active);
      if (active === 0) {
        const coverage = report.source_coverage;
        const coverageCount = key => coverage && Number.isSafeInteger(coverage[key + '_emitted']) && Number.isSafeInteger(coverage[key + '_total'])
          ? coverage[key + '_emitted'] + ' / ' + coverage[key + '_total'] : tx('od.unrecorded');
        const legacyCounts = !detail.design && !detail.application_design ? detail.result?.validation?.ontology_counts || {} : {};
        panel.innerHTML = `<section data-testid="design-overview"><h3>${tx('od.overview')}</h3>${states()}<p class="od-note">${tx('od.note')}</p></section>
          <section data-testid="design-coverage"><h3>${tx('od.coverage')}</h3><p>${partial ? tx('od.partial') : tx('od.nogap')}</p>${coverage ? `<p class="od-note">${tx('od.cov',{a:esc(coverageCount('calls')),b:esc(coverageCount('bindings')),c:esc(coverageCount('declared_ports'))})}</p>` : ''}${advanced(tx('od.full'), 'report')}</section>
          ${Object.keys(legacyCounts).length ? `<section class="od-list"><h3>${tx('od.skills')}</h3><div class="rb-counts">${Object.entries(legacyCounts).map(([kind, value]) => `<div><strong data-count-kind="${esc(kind)}">${esc(value)}</strong><span>${esc(labels.get('https://example.org/ur-skill#' + kind) || kind)}</span></div>`).join('')}</div></section>` : ''}
          ${A.sources(detail.sources, {expanded:false})}`;
      } else if (active === 1) {
        panel.innerHTML = `<div data-testid="design-schema">${paged(tx('od.l.classes'), [tx('od.h.name'), tx('od.h.def'), tx('od.h.parent')], view.classes, row => [row.label, row.definition || tx('od.unrecorded'), row.parent_text || names(row.parent_ids) || tx('od.undeclared')], 'classes')}
          ${paged(tx('od.l.op'), [tx('od.h.name'), tx('od.h.def'), tx('od.h.domain'), tx('od.h.range')], view.object_properties, row => [row.label, row.definition || tx('od.unrecorded'), row.domain_text || names(row.domain_ids) || tx('od.undeclared'), row.range_text || names(row.range_ids) || tx('od.undeclared')], 'relations')}
          ${paged(tx('od.l.dp'), [tx('od.h.name'), tx('od.h.def'), tx('od.h.domain'), tx('od.h.dtype')], view.data_properties, row => [row.label, row.definition || tx('od.unrecorded'), row.domain_text || names(row.domain_ids) || tx('od.undeclared'), row.range_text || row.datatype || tx('od.undeclared')], 'data')}</div>`;
      } else if (active === 2) {
        const typeIds = [...new Set(sorted.flatMap(row => row.class_ids))].sort();
        panel.innerHTML = `<section data-testid="design-instances"><h3>${tx('od.n.ind')}</h3><div class="od-filters"><label>${tx('od.search')}<input aria-label="${tx('od.search')}" type="text" placeholder="${tx('od.search.ph')}" value="${esc(query)}"></label><label>${tx('od.h.class')}<select data-filter="type" aria-label="${tx('od.h.class')}"><option value="">${tx('od.alltypes')}</option>${typeIds.map(id => `<option value="${esc(id)}" ${id === type ? 'selected' : ''}>${esc(nameOf(id))}</option>`).join('')}</select></label><label>${tx('od.scope')}<select data-filter="group" aria-label="${tx('od.scope')}">${[['', tx('od.g.all')], ['business', tx('od.g.biz')], ['skills', tx('od.g.skills')], ['other', tx('od.g.other')]].map(([value, label]) => `<option value="${value}" ${value === group ? 'selected' : ''}>${label}</option>`).join('')}</select></label></div><div data-instance-results></div>
          <details class="od-advanced"><summary>${tx('od.assertions')}</summary><div data-assertions></div></details></section>`;
        panel.querySelector('input').oninput = event => { query = event.target.value; page = 0; renderInstances(); };
        panel.querySelector('[data-filter=type]').onchange = event => { type = event.target.value; page = 0; renderInstances(); };
        panel.querySelector('[data-filter=group]').onchange = event => { group = event.target.value; page = 0; renderInstances(); };
        renderInstances();
        panel.querySelector('[data-assertions]').parentElement.ontoggle = event => {
          const body = event.currentTarget.querySelector('[data-assertions]');
          body.innerHTML = event.currentTarget.open ? paged(tx('od.n.ca'), [tx('od.h.ind'), tx('od.h.expr')],
            sorted.flatMap(row => row.class_ids.map(id => [row.label || row.id, nameOf(id)])), row => row, 'memberships') +
            paged(tx('od.n.oa'), [tx('od.h.subject'), tx('od.h.op'), tx('od.h.object')], view.object_assertions, row => [names([row.subject]), names([row.property]), names([row.object])], 'assertions') +
            paged(tx('od.n.da'), [tx('od.h.subject'), tx('od.h.dp'), tx('od.h.literal'), tx('od.h.type'), tx('od.h.lang')], view.data_assertions, row => [names([row.subject]), names([row.property]), typeof row.value === 'object' ? JSON.stringify(row.value) : row.value === '' ? '""' : row.value, row.datatype || '—', row.language || '—'], 'values') : '';
          bindPaging();
        };
      } else {
        panel.innerHTML = `<h3>${tx('od.source')}</h3><p>${tx('od.fixed',{n:esc(detail.version_number)})}</p>${A.sources(detail.sources, {expanded:false})}
          <div class="ra-secondary-links">${detail.build_run_id ? `<a href="${esc(historyLink)}">${esc(historyLabel)}</a>` : ''}${designLink ? `<a href="${esc(designLink)}">${tx('od.continue')}</a>` : ''}</div>${advanced(tx('od.raw'))}`;
      }
      panel.querySelectorAll('[data-raw]').forEach(body => { body.parentElement.ontoggle = event => { body.innerHTML = event.currentTarget.open ? '<pre>' + esc(JSON.stringify(body.dataset.raw === 'report' ? report : view, null, 2)) + '</pre>' : ''; }; });
      bindPaging();
    }
    function bindPaging() {
      panel.querySelectorAll('[data-page-key]').forEach(button => { button.onclick = () => {
        positions.set(button.dataset.pageKey, (positions.get(button.dataset.pageKey) || 0) + Number(button.dataset.step));
        if (active === 2) {
          const disclosure = panel.querySelector('[data-assertions]').parentElement;
          disclosure.ontoggle({currentTarget:disclosure});
        } else render();
      }; });
    }
    host.querySelectorAll('[role=tab]').forEach((button, i) => {
      button.onclick = () => { active = i; render(); };
      button.onkeydown = event => {
        const index = ({ArrowRight:(i + 1) % TABS, ArrowLeft:(i + TABS - 1) % TABS, Home:0, End:TABS - 1})[event.key];
        if (index === undefined) return;
        event.preventDefault(); active = index; render(); host.querySelector('[data-tab="' + active + '"]').focus();
      };
    });
    A.bindDownloads(host);
    global.OntologyLifecycle?.attach(host,{...detail,name:detail.asset?.name},()=>{global.location.hash='#library';});
    render();
  }
  global.OntologyDetail = {mount};
})(window);
