/* 深度问数 × 本体作用域：直接入口、可问数状态和会话级作用域。 */
let DQ_DS_BEFORE = null;

async function dqEnsureGraphs() {
  if (!Array.isArray(DQ_GRAPHS)) DQ_GRAPHS = await J('/api/graphs');
  return Array.isArray(DQ_GRAPHS) ? DQ_GRAPHS : [];
}

function dqGraphMeta(id) {
  return (DQ_GRAPHS || []).find(g => g.id === id) || null;
}

function dqScopeSnapshot() {
  return {
    graphs: [...(DQ_DS.graphs || [])],
    graphNames: dqScopeNames(DQ_DS),
    availableCount: dqScopeAvailable(DQ_DS),
    tables: [...(DQ_DS.tables || [])],
    allTables: DQ_DS.allTables !== false
  };
}

function dqScopeNames(scope) {
  const ids = (scope && scope.graphs) || [];
  const saved = (scope && scope.graphNames) || [];
  return ids.map((id, index) => (dqGraphMeta(id) || {}).name || saved[index] || id);
}

function dqScopeAvailable(scope) {
  const ids = (scope && scope.graphs) || [];
  if (!ids.length) return 0;
  const metas = ids.map(dqGraphMeta).filter(Boolean);
  if (ids.length && metas.length === ids.length)
    return metas.reduce((n, graph) => n + (Number(graph.available_table_count) || 0), 0);
  return Number.isFinite(scope && scope.availableCount) ? scope.availableCount : null;
}

function dqScopeReportName(scope) {
  const names = dqScopeNames(scope || dqScopeSnapshot());
  return names.length ? names.map(n => `「${n}」`).join(tx('qa.bar.sep')) : tx('qa.scope_sample');
}

function dqUpdateSourceLabel() {
  const ng = DQ_DS.graphs.length, nt = DQ_DS.tables.length;
  let label = tx('qa.source_all');
  if (ng === 1 && !nt) label = tx('qa.source_one', {name: dqScopeNames(DQ_DS)[0]});
  else if (ng && !nt) label = tx('qa.source_graphs', {n: ng});
  else if (nt && !ng) label = tx('qa.source_tables', {n: nt});
  else if (ng && nt) label = tx('qa.source_both', {g: ng, t: nt});
  const el = $('#dq_src_lbl');
  if (el) el.textContent = tx('qa.source', {label});
  const chip = $('#dq_src_chip');
  if (chip) chip.title = tx('qa.source', {label});           // 标签过长省略时,悬停可看全名
}

function dqRestoreScope(conv) {
  let scope = conv && conv.scope;
  const turns = (conv && conv.turns) || [];
  const anchor = turns.length && turns[turns.length - 1].d && turns[turns.length - 1].d.anchor;
  if (!scope) {
    const keys = anchor && anchor.ontology && anchor.ontology.keys;
    const names = anchor && anchor.ontology && anchor.ontology.names;
    scope = {graphs: (keys && keys[0] !== 'demo') ? keys : [], graphNames: names || [], tables: [], allTables: true};
  } else if (!(scope.graphNames || []).length && anchor && anchor.ontology) {
    scope = {...scope, graphNames: anchor.ontology.names || []};
  }
  if (!Number.isFinite(scope.availableCount) && anchor && anchor.ontology)
    scope = {...scope, availableCount: anchor.ontology.available_tables};
  DQ_DS = {
    graphs: [...(scope.graphs || [])],
    graphNames: [...(scope.graphNames || [])],
    availableCount: Number.isFinite(scope.availableCount) ? scope.availableCount : null,
    tables: [...(scope.tables || [])],
    allTables: scope.allTables !== false
  };
  dqUpdateSourceLabel();
}

function dqHeroScoped() {
  const graphs = (DQ_DS && DQ_DS.graphs) || [];
  if (!graphs.length && window.APP_DATA && APP_DATA.ready && APP_DATA.context && !APP_DATA.context.has_ontology) {
    return `<div class="dq-hero"><h1>${tx('qa.hero.title')}</h1><p>${tx('qa.hero.no_ontology', {name: esc(APP_DATA.context.source.name)})}</p><button class="ghost" onclick="goPage('build');location.hash='build'">${tx('qa.hero.build')}</button></div>`;
  }
  const names = dqScopeNames(DQ_DS);
  const title = names.length === 1 ? tx('qa.hero.title_one', {name: esc(names[0])}) : tx('qa.hero.title');
  const source = names.length ? names.map(esc).join(tx('qa.bar.sep')) : tx('qa.scope_sample');
  const usable = dqScopeAvailable(DQ_DS);
  const status = names.length
    ? `<div class="step" style="display:inline-block;text-align:left;margin:8px auto 14px"><b>${tx('qa.hero.current')}</b>${source}`
      + (usable == null ? tx('qa.hero.pending_tables') : tx('qa.hero.tables', {n: esc(String(usable))}))   // 数量可能来自浏览器里保存的会话,同样转义
      + `${tx('qa.hero.keep')}</div>`
    : '';
  const examples = egHTML();
  setTimeout(dqExamples);
  return `<div class="dq-hero"><h1>${title}</h1>`
    + `<p>${tx('qa.hero.lead')}</p>`
    + status + examples + `</div>`;
}

function gQaSync(id) {
  const button = $('#g_ask');
  if (!button) return;
  const graph = dqGraphMeta(id);
  const ok = !!(graph && graph.queryable);
  button.disabled = !ok;
  button.textContent = ok ? tx('graph.ask') : tx('graph.ask_none');
  button.title = !graph ? tx('graph.ask_wait') : ok ? tx('graph.ask_tables', {n: graph.available_table_count, total: graph.bound_table_count}) : graph.reason;
}

async function dqStartFromOntology(id) {
  let graph = (await dqEnsureGraphs()).find(g => g.id === id);
  if (!graph) {                                  // 刚建好的本体不在先前取回的列表里,重新取一次
    DQ_GRAPHS = null;
    graph = (await dqEnsureGraphs()).find(g => g.id === id);
  }
  if (!graph) {
    toast(tx('qa.ds.missing'), false);
    return false;
  }
  if (!graph.queryable) {
    toast(graph.reason || tx('qa.ds.unbound'), false);
    return false;
  }
  DQ_DS = {graphs: [id], graphNames: [graph.name], availableCount: graph.available_table_count || 0,
    tables: [], allTables: true};
  dqUpdateSourceLabel();
  dqNew();
  goPage('chat');
  if (location.hash.slice(1) !== 'chat') location.hash = 'chat';
  setTimeout(() => { const input = $('#chat_q'); if (input) input.focus(); }, 80);
  toast(tx('qa.ds.started',{name:graph.name}), true);
  return true;
}

function dqDsToggleG(id){const g=(DQ_GRAPHS||[]).find(x=>x.id===id);if(g&&!g.queryable){toast(g.reason||tx('qa.ds.no_tables'),false);return;}const i=DQ_DS.graphs.indexOf(id);if(i<0)DQ_DS.graphs.push(id);else DQ_DS.graphs.splice(i,1);
 const c=$('#dq_ds_body').querySelector(`.ds-card[data-g="${CSS.escape(id)}"]`);if(c)c.classList.toggle('sel');   // 原地切换，不重建(避免闪烁)
 const gc=$('#ds_gcount');if(gc)gc.textContent=DQ_DS.graphs.length;const all=$('#ds_all_g');if(all)all.checked=DQ_GRAPHS&&DQ_DS.graphs.length===DQ_GRAPHS.length;}
function dqDsAllG(on){DQ_DS.graphs=on?DQ_GRAPHS.filter(g=>g.queryable).map(g=>g.id):[];$('#dq_ds_body').querySelectorAll('.ds-card[data-g]').forEach(c=>{const g=DQ_GRAPHS.find(x=>x.id===c.dataset.g);c.classList.toggle('sel',on&&g&&g.queryable)});const gc=$('#ds_gcount');if(gc)gc.textContent=DQ_DS.graphs.length;}
function dqDsSetAllTables(on){
 DQ_DS.allTables=on;
 if(on){
  DQ_DS.tables=[];
  $('#ds_tgrid').querySelectorAll('.sel').forEach(card=>{card.classList.remove('sel');card.setAttribute('aria-pressed','false');});
 }
}
function dqDsToggleT(nm){
 const i=DQ_DS.tables.indexOf(nm),selected=i<0;
 if(selected){DQ_DS.tables.push(nm);DQ_DS.allTables=false;}else DQ_DS.tables.splice(i,1);
 $('#ds_notable').checked=DQ_DS.allTables;
 const card=$('#ds_tgrid').querySelector(`[data-t="${CSS.escape(nm)}"]`);
 card.classList.toggle('sel',selected);card.setAttribute('aria-pressed',String(selected));
}
function dqDsTblFilter(){const q=($('#ds_tsearch').value||'').toLowerCase();$('#ds_tgrid').querySelectorAll('.ds-card').forEach(c=>{c.style.display=c.getAttribute('data-t').toLowerCase().includes(q)?'':'none';});}

function dqDsBegin() {
  DQ_DS_BEFORE = dqScopeSnapshot();
}

function dqDsCancel() {
  if (DQ_DS_BEFORE) {
    DQ_DS = {
      graphs: [...DQ_DS_BEFORE.graphs], graphNames: [...(DQ_DS_BEFORE.graphNames || [])],
      availableCount: DQ_DS_BEFORE.availableCount,
      tables: [...DQ_DS_BEFORE.tables],
      allTables: DQ_DS_BEFORE.allTables
    };
  }
  DQ_DS_BEFORE = null;
  dqUpdateSourceLabel();
  dqCloseModal('dq_dsmodal');
}

function dqDsCommit() {
  const valid = new Set((DQ_GRAPHS || []).filter(g => g.queryable).map(g => g.id));
  DQ_DS.graphs = DQ_DS.graphs.filter(id => valid.has(id));
  // 勾选“不指定表”即放弃逐表选择:请求、标签与快照都不再带先前选中的表
  if (DQ_DS.allTables) DQ_DS.tables = [];
  DQ_DS.availableCount = dqScopeAvailable(DQ_DS);
  const before = JSON.stringify(DQ_DS_BEFORE || {});
  const after = JSON.stringify(dqScopeSnapshot());
  DQ_DS_BEFORE = null;
  dqUpdateSourceLabel();
  dqCloseModal('dq_dsmodal');
  if (before !== after && DQ_CONV && (DQ_CONV.turns || []).length) {
    dqNew();
    toast(tx('qa.ds.changed'), true);
  } else if (!DQ_CONV) {
    const stream = $('#dq_stream');
    if (stream && stream.querySelector('.dq-hero')) stream.innerHTML = dqHero();
  }
}

Object.assign(window, {
  dqScopeSnapshot, dqScopeReportName, dqRestoreScope, dqHeroScoped,
  dqStartFromOntology, gQaSync, dqDsBegin, dqDsCancel, dqDsCommit
});
