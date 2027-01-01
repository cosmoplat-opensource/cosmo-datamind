/* Independent ontology application and immutable generation history — DR-151 / DR-155. */
(function(global){
  'use strict';
  const esc=value=>global.RoboticsAssets.escape(value);
  const status=value=>({idle:tx('rta.st.idle'),running:tx('rta.st.running'),generated:tx('rta.st.generated'),needs_information:tx('rta.st.needs_information'),needs_clarification:tx('rta.st.needs_clarification'),unsupported:tx('rta.st.unsupported'),error:tx('rta.st.error')})[value]||value;
  const route=row=>global.RoboticsTask.link(row.ontology_id,row.version_id,row.mode)+'&session='+encodeURIComponent(row.session_id)+(row.kind==='generation'?'&run='+encodeURIComponent(row.run_id):'');
  const time=value=>value&&!Number.isNaN(Date.parse(value))?new Date(value).toLocaleString(I18N.lang==='en'?'en-GB':'zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):tx('rta.old');
  let active=null;
  async function read(url,signal){
    const response=await global.fetch(url,{signal});
    const body=await response.json();
    if(!response.ok)throw Error(body.error?.message||tx('rta.http',{s:response.status}));
    return body;
  }
  function page(name){
    active?.dispose();active=null;
    if(name!=='robotics-task')return;
    const root=global.document.getElementById('rt_application'),params=new URLSearchParams(global.location.hash.split('?')[1]||'');
    const abort=new AbortController();
    const view={rows:[],total:0,query:'',sequence:0,timer:null,lastState:'',selected:params.get('run')||params.get('session'),
      dispose(){abort.abort();clearTimeout(this.timer);}};active=view;
    root.innerHTML=`<div class="dq-tabbar"><button class="rta-toggle" type="button" aria-label="${tx('rta.a_toggle')}" data-i18n-aria-label="rta.a_toggle" aria-expanded="true">☰</button><span class="dq-tab" data-i18n="rta.title">${tx('rta.title')}</span></div>
      <div class="dq rta-layout"><section class="dq-side rta-side" aria-label="${tx('rta.a_side')}" data-i18n-aria-label="rta.a_side"><a class="dq-mode on" href="#robotics-task" data-i18n="rta.new">${tx('rta.new')}</a>
      <div class="dq-hist-hd"><span data-i18n="rta.records">${tx('rta.records')}</span><button type="button" class="ghost" data-history-refresh data-i18n="rta.refresh">${tx('rta.refresh')}</button></div>
      <input type="search" class="rta-search" aria-label="${tx('rta.a_search')}" data-i18n-aria-label="rta.a_search" placeholder="${tx('rta.a_find')}" data-i18n-placeholder="rta.a_find"><div class="dq-hist rta-history" data-testid="robotics-task-history" role="navigation" aria-label="${tx('rta.a_list')}" data-i18n-aria-label="rta.a_list"><p class="muted" data-i18n="rta.loading">${tx('rta.loading')}</p></div>
      <p class="rta-count" role="status"></p><button type="button" class="ghost" data-history-more hidden data-i18n="rta.more">${tx('rta.more')}</button></section>
      <div class="dq-main rta-main"><div id="rt_task"></div></div></div>`;
    const history=root.querySelector('[data-testid="robotics-task-history"]'),host=root.querySelector('#rt_task');
    const more=root.querySelector('[data-history-more]');
    function renderHistory(){
      history.innerHTML=view.rows.length?view.rows.map(row=>`<a class="it rta-record ${view.selected===(row.run_id||row.session_id)?'on':''}" href="${esc(route(row))}" ${row.kind==='generation'?`data-history-run="${esc(row.run_id)}"`:`data-history-session="${esc(row.session_id)}"`}>
        <span class="t"><strong>${esc(row.title)}</strong><span class="rta-record-asset">${esc(row.asset_name)} · ${tx('rta.version',{n:esc(row.version_number)})}</span><small>${esc(status(row.status))}${row.mode==='demo'?tx('rta.demo'):''} · ${esc(time(row.updated_at))}</small></span></a>`).join(''):
        `<p class="rta-empty">${view.query?tx('rta.no_match'):tx('rta.none')}</p>`;
      root.querySelector('.rta-count').textContent=tx('rta.count',{n:view.rows.length,total:view.total});
      more.hidden=view.rows.length>=view.total;
    }
    async function loadHistory(append=false){
      const sequence=++view.sequence,offset=append?view.rows.length:0;
      more.disabled=true;
      try{
        const data=await read('/api/robotics/tasks?limit=30&offset='+offset+'&q='+encodeURIComponent(view.query),abort.signal);
        if(active!==view||sequence!==view.sequence)return;
        view.rows=append?[...view.rows,...data.items]:data.items;view.total=data.total;renderHistory();
      }catch(e){if(active!==view||e.name==='AbortError'||sequence!==view.sequence)return;history.innerHTML=`<p role="alert" class="rt-error">${tx('rta.hist_failed',{error:esc(e.message)})}</p>`;}
      finally{if(active===view&&sequence===view.sequence)more.disabled=false;}
    }
    view.changed=session=>{
      const key=[session.session_id,session.revision,session.status,session.run_id].join(':');
      view.selected=session.status==='generated'?session.run_id:session.session_id;
      if(view.lastState===key)return;view.lastState=key;loadHistory();
    };
    root.querySelector('.rta-toggle').onclick=e=>{const hidden=root.classList.toggle('rta-history-hidden');e.currentTarget.setAttribute('aria-expanded',String(!hidden));};
    root.querySelector('.rta-search').oninput=e=>{view.query=e.target.value;clearTimeout(view.timer);view.timer=setTimeout(()=>loadHistory(),180);};
    root.querySelector('[data-history-refresh]').onclick=()=>loadHistory();more.onclick=()=>loadHistory(true);
    // 切换语言:固定文字由 data-i18n 换好,这里重画记录列表;进行中的任务不打断
    global.addEventListener?.('datamind:langchange',()=>{if(active===view)renderHistory();},{signal:abort.signal});
    loadHistory();
    const error=e=>{if(active===view&&e.name!=='AbortError')host.innerHTML=`<div class="rt-error" role="alert">${esc(e.message)}</div><a href="#robotics-task" data-i18n="rta.back">${tx('rta.back')}</a>`;};
    if(params.get('run')){
      host.innerHTML=`<p class="rta-empty" role="status" data-i18n="rta.reading">${tx('rta.reading')}</p>`;
      (async()=>{try{
        const sid=params.get('session'),rid=params.get('run');
        if(!sid)throw Error(tx('rta.no_id'));
        const endpoint='/api/robotics/tasks/'+encodeURIComponent(sid)+'/generations/'+encodeURIComponent(rid);
        const saved=await read(endpoint,abort.signal);if(active!==view)return;
        if(saved.session_id!==sid||saved.run_id!==rid)throw Error(tx('rta.mismatch'));
        host.innerHTML=`<section data-testid="robotics-generation-history" data-run-id="${esc(saved.run_id)}"><header class="rt-heading"><div><span class="rt-eyebrow" data-i18n="rta.res_eyebrow">${tx('rta.res_eyebrow')}</span><h3>${esc(saved.title)}</h3><p>${esc(saved.asset_name)} · ${tx('rta.version',{n:esc(saved.version_number)})} · ${esc(time(saved.created_at))}</p></div><a class="ra-button" href="${esc(global.RoboticsTask.link(saved.ontology_id,saved.version_id,saved.mode))}" data-i18n="rta.res_new">${tx('rta.res_new')}</a></header>
          <p class="rt-notice" data-i18n="rta.res_note">${tx('rta.res_note')}</p><p class="rt-safety">${tx('rta.safety')}${saved.mode==='demo'?tx('rta.demo_data'):''}</p>
          <section class="rt-result dq-card"><div class="rt-section-heading"><h3 data-i18n="rta.res_preview">${tx('rta.res_preview')}</h3><a class="dq-send rt-download" data-history-download href="${esc(endpoint+'/candidate')}" data-i18n="rta.res_download">${tx('rta.res_download')}</a></div><div role="alert" data-history-error hidden></div><div class="rt-tree" data-testid="task-tree" data-run-id="${esc(saved.run_id)}"><ul>${global.RoboticsTask.renderTree(saved.tree)}</ul></div></section>
          <a class="ra-back" href="${esc(global.RoboticsAssets.versionLink(saved.ontology_id,saved.version_id))}" data-i18n="rta.res_asset">${tx('rta.res_asset')}</a></section>`;
        host.querySelector('[data-history-download]').onclick=async e=>{e.preventDefault();const notice=host.querySelector('[data-history-error]');notice.hidden=true;try{
          const response=await global.fetch(endpoint+'/candidate',{signal:abort.signal});if(!response.ok){const body=await response.json();throw Error(body.error?.message||tx('rta.dl_failed'));}
          const blob=await response.blob();if(active!==view)return;const url=URL.createObjectURL(blob),a=global.document.createElement('a');a.href=url;a.download='behavior-tree.xml';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
        }catch(e){if(active===view&&e.name!=='AbortError'){notice.hidden=false;notice.className='rt-error';notice.textContent=e.message;}}};
      }catch(e){error(e);}})();return;
    }
    if(params.get('history')){
      host.innerHTML=`<section class="card ra-section"><h2 data-i18n="rta.records">${tx('rta.records')}</h2><p data-i18n="rta.hist_hint">${tx('rta.hist_hint')}</p><a href="${esc(global.RoboticsAssets.versionLink(params.get('asset'),params.get('version')))}" data-i18n="rta.hist_back">${tx('rta.hist_back')}</a></section>`;
      return;
    }
    if(params.get('session')||params.get('asset')||params.get('version')||params.get('adaptation')||params.get('check'))return;
    host.innerHTML=`<p class="rta-empty" role="status" data-i18n="rta.assets_loading">${tx('rta.assets_loading')}</p>`;
    (async()=>{try{
      const [catalog,cap]=await Promise.all([read('/api/ontology-assets?domain=robotics',abort.signal),read('/api/robotics/task-capabilities',abort.signal)]);
      if(active!==view)return;
      const items=catalog.items.filter(item=>item.domain==='robotics'&&item.version_id);
      host.innerHTML=`<div class="rt-welcome rta-welcome"><div class="rt-welcome-mark" aria-hidden="true">◇</div><h1 data-i18n="rta.hero">${tx('rta.hero')}</h1><p><span data-i18n="rta.hero1">${tx('rta.hero1')}</span><br><span data-i18n="rta.hero2">${tx('rta.hero2')}</span></p></div>
        <section class="dq-inputbar rta-start"><label for="rta_asset" data-i18n="rta.pick">${tx('rta.pick')}</label><select id="rta_asset"><option value="" data-i18n="rta.pick_opt">${tx('rta.pick_opt')}</option>${items.map(item=>`<option value="${esc(item.ontology_id)}">${esc(item.name)} · ${tx('rta.version',{n:esc(item.version_number)})}</option>`).join('')}</select>
        <p class="rv-help">${!cap.enabled?tx('rta.off'):!items.length?tx('rta.no_asset'):tx('rta.fixed')}</p><div class="rta-start-actions"><a href="#build" data-i18n="rta.build">${tx('rta.build')}</a><button type="button" class="dq-send" data-task-start disabled data-i18n="rta.start">${tx('rta.start')}</button></div></section>`;
      const select=host.querySelector('#rta_asset'),button=host.querySelector('[data-task-start]');
      select.onchange=()=>{button.disabled=!select.value||!cap.enabled;};
      button.onclick=()=>{const item=items.find(i=>i.ontology_id===select.value);if(item&&cap.enabled){const version=item.versions?.find(v=>v.version_id===item.version_id);global.location.hash=global.RoboticsTask.link(item.ontology_id,item.version_id,version?.metadata?.mode||version?.publication_mode||'real');}};
    }catch(e){error(e);}})();
  }
  global.RoboticsTaskApp={page,changed:session=>active?.changed?.(session)};
})(window);
