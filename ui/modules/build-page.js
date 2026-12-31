/* 本体构建页:数据源、资料、已构建本体、继续构建、结果卡和构建对话历史(DR-257 从 index.html 移出)。 */
const BC={src:'demo',srcName:'',skills:new Set(['ontology-semi-auto','ontology-build-method','ontology-cross-check']),welcomed:false,def:{},turns:0,base:'',baseName:''};
function bcNew(){if(BC_BUSY){toast(tx('build.busy_new'));return;}
 bcSaveConv();                                             // 先把当前对话存入历史
 bcResetScope();
 (BC._viz||[]).forEach(gr=>{try{gr.destroy();}catch(_){}});BC._viz=[];   // 销毁本轮对话内 G6 预览实例，防泄漏
 BC_CONV=null;BC.welcomed=false;BC.turns=0;$('#bc_conv_n').textContent='';$('#bc_log').innerHTML='';
 bcIterClear();                                            // 新对话即新任务，不沿用上一轮的迭代基础本体
 if(window.bcRefsReset)bcRefsReset();                       // 新任务回到兼容默认；仍可显式改成两项都不选
 bcWelcome();
 if(BC.def&&BC.def.build_name&&!$('#bc_name').value)$('#bc_name').value=BC.def.build_name;
 if(BC.def&&BC.def.build_query&&!$('#bc_q').value)$('#bc_q').value=BC.def.build_query;
 $('#bc_q').focus();}
async function bcRenderViz(key,viewId){const g=await J('/api/graph/'+encodeURIComponent(key)).catch(()=>null);
 const cont=viewId;if(!g||!cont||!$('#'+cont))return;
 try{const gr=g6render(cont,g,'dagre',{onNode:n=>bcVizNode(key,n,viewId),onEdge:e=>bcVizEdge(key,e,viewId)});(BC._viz=BC._viz||[]).push(gr);}catch(_){}}
async function bcVizNode(key,n,viewId){const det=$('#'+viewId+'_detail');if(!det)return;const epoch=det._request=(det._request||0)+1;det.innerHTML='<span class="k">'+tx('build.loading')+'</span>';
 const d=await J('/api/ont/object/'+encodeURIComponent(key)+'/'+encodeURIComponent(n.id)).catch(()=>null);
 if(epoch!==det._request||!det.isConnected)return;
 if(!d||d.error){det.innerHTML='<span class="k">'+tx('build.no_detail')+'</span>';return;}
 const tb=d.table?`${tx('build.bound')} <code>${esc(d.table)}</code>`:'<span class="k">'+tx('build.unbound')+'</span>';
 const attrs=(d.attrs||[]).slice(0,8).map(a=>esc(a.col)).join(tx('build.sep'));
 const mets=(d.metrics||[]).slice(0,5).map(m=>esc(m.name)).join(tx('build.sep'));
 det.innerHTML=`<b>${esc(d.cn||d.name)}</b> <span class="k">${esc(KNM(d.kind))}</span> · ${tb}`
  +(attrs?`<div style="margin-top:3px"><span class="k">${tx('build.cols',{n:(d.attrs||[]).length})}</span>${attrs}${(d.attrs||[]).length>8?'…':''}</div>`:'')
  +(mets?`<div style="margin-top:3px"><span class="k">${tx('build.mets')}</span>${mets}</div>`:'')
  +(d.description?`<div style="margin-top:3px" class="k">${esc(d.description)}</div>`:'')
  +` <a href="#" onclick="event.preventDefault();bcView(${jsAttr(key)})" style="font-size:12px">${tx('build.expand')}</a>`;}
function bcVizEdge(key,e,viewId){const det=$('#'+viewId+'_detail');if(!det||!e)return;det._request=(det._request||0)+1;
 det.innerHTML=`<b>${esc(e.s)}</b> —<span class="k"> ${esc(e.verb||tx('build.related'))} </span>→ <b>${esc(e.t)}</b> `
  +`<span class="tag ${e.status==='verified'?'ok':'warn'}" style="font-size:12px">${esc(e.status?rvStatusName(e.status):tx('build.unrecorded'))}</span>`;}
// 默认诉求由服务端给中文;英文界面用词典里的同一句话。使用者改过的不动
function bcDefaultQuery(){const box=$('#bc_q'),old=BC.def.build_query;
 if(!BC._query)return;
 BC.def.build_query=I18N.lang==='en'?tx('build.default_query'):BC._query;
 if(old&&box.value===old)box.value=BC.def.build_query;}
async function bcInit(){
 await refreshRuntime();
 try{BC.def=await J('/api/build/defaults');}catch(_){BC.def={};}
 BC._query=BC.def.build_query;bcDefaultQuery();
 // 预填可用默认参数(可改)：命名、诉求、默认编排技能
 if(!$('#bc_name').value&&BC.def.build_name)$('#bc_name').value=BC.def.build_name;
 if(!$('#bc_q').value&&BC.def.build_query)$('#bc_q').value=BC.def.build_query;
 if(BC.def.default_skill&&!BC._skillSeeded){BC.skills.add(BC.def.default_skill);BC._skillSeeded=true;}
 $('#bc_cur_sk').textContent=BC.skills.size;
 if(window.bcRefsInit)await bcRefsInit();
 bcSources();bcSkills();bcBuilt();if($('#skc_modal').style.display!=='none')skcPoll().then(async()=>skcRender(await J('/api/build/skill_compare/results').catch(()=>({empty:true}))));bcWelcome();
 if(window.bcResume)bcResume();                       // 上次没看完的构建作业:接着看(DR-105)
 if(!bcInit._resize){bcInit._resize=1;addEventListener('resize',bcSyncHeight);}}
// 对话面板动态上限 = 左栏总高：面板随对话增长(height:auto+min-height)，但最多长到左栏高度，超出则内部滚动
function bcSyncHeight(){const grid=document.querySelector('.bc-grid'),main=document.querySelector('.bc-main');
 if(window.matchMedia&&window.matchMedia('(max-width:820px)').matches){if(main)main.style.maxHeight='none';return;}
 if(!grid||!main)return;const leftH=grid.children[0]&&grid.children[0].getBoundingClientRect().height;
 if(leftH>0)main.style.maxHeight=Math.round(leftH)+'px';}
async function bcBuilt(){const bs=await J('/api/build/built').catch(()=>[]);
 if(!Array.isArray(bs)){$('#bc_built_n').textContent='';$('#bc_built').innerHTML='<div class="muted" role="alert">'+esc(bs&&bs.error||tx('build.list_failed'))+'</div><button class="ghost" onclick="bcBuilt()">'+tx('build.reload')+'</button>';return;}
 $('#bc_built_n').textContent='('+bs.length+')';
 $('#bc_built').innerHTML=bs.length?bs.map(b=>`<div class="bc-srow bc-built-row" style="cursor:default"><div class="bc-built-info" style="flex:1;min-width:0">
   <div class="nm" style="cursor:pointer;color:var(--acc)" onclick="bcView(${jsAttr(b.key)})" title="${tx('build.in_graph')}">${esc(b.name)}</div>
   <div class="mt">${tx('build.built_row',{o:esc(b.objects),e:esc(b.events),l:esc(b.links),v:esc(b.verified),q:esc(qrText(b.quality_result||b.quality_gate||'legacy'))})}${b.rounds>1?tx('build.built_rounds',{n:esc(b.rounds)}):''} · ${esc(b.ts)}</div></div>
   <a href="#" style="font-size:12px;white-space:nowrap;align-self:center;margin-right:8px" title="${tx('build.ask_title')}" onclick="event.preventDefault();dqStartFromOntology(${jsAttr(b.key)})">${tx('build.ask')}</a>
   <a href="#" style="font-size:12px;white-space:nowrap;align-self:center;margin-right:8px" title="${tx('build.continue_title')}" onclick="event.preventDefault();bcIterate(${jsAttr(b.key)},${jsAttr(b.name)})">${tx('build.continue')}</a>
   <a href="#" style="font-size:12px;white-space:nowrap;align-self:center;margin-right:6px" title="${tx('build.distill_title')}" onclick="event.preventDefault();bcDistill(${jsAttr(b.key)},this)">${tx('build.distill')}</a>
   <span class="x" title="${tx('build.del_title')}" onclick="bcDelBuilt(${jsAttr(b.key)},this)">✕</span></div>`).join(''):'<div class="muted">'+tx('build.none_built')+'</div>';bcSyncHeight();}
async function bcIterate(key,name){   // 在已构建本体上继续构建：换上下文、示例与提示，不只是加一条细线
 if(BC_BUSY){toast(tx('build.busy_base'));return;}
 const epoch=BC.contextEpoch=(BC.contextEpoch||0)+1;BC.contextLoading=true;BC.contextError=false;$('#bc_send').disabled=true;
 BC.base=key;BC.baseName=name||key;bcIterSync();
 // 未开始对话时，把「新建本体」的欢迎页整体换成基础本体上下文卡——
 // 只在顶部加一条细线，用户在满屏「新建」文案里根本注意不到自己已切换到迭代模式。
 try{if(!BC.turns){BC.welcomed=true;await bcIterWelcome(key,name,epoch);}
 else{const d=await J('/api/build/history/'+encodeURIComponent(key)).catch(()=>null);
  if(epoch===BC.contextEpoch){if(!d||d.error){BC.contextError=true;toast(tx('build.ctx_retry'));}
   else if(d.references&&window.bcRefsApply)bcRefsApply(d.references);}}
 if(epoch!==BC.contextEpoch)return;
 const box=$('#bc_q');
 if(box){
  // 预填的是新建本体的诉求，迭代时会被原样发出去，等于用「重建一张图」的指令做增量。
  if(box.value.trim() && box.value.trim()===(BC.def&&BC.def.build_query||'').trim())box.value='';
  box.placeholder=tx('build.iter_ph');
  box.focus();}
 bcHintSync();}finally{if(epoch===BC.contextEpoch){BC.contextLoading=false;$('#bc_send').disabled=BC_BUSY||BC.contextError;}}}
async function bcIterWelcome(key,name,epoch=BC.contextEpoch){   // 基础本体上下文卡：规模、历次诉求、可点的增量示例
 const log=$('#bc_log');
 log.innerHTML='<div class="bc-welcome"><div class="muted">'+tx('build.reading_ctx')+'</div></div>';
 const d=await J('/api/build/history/'+encodeURIComponent(key)).catch(e=>({error:''+e}));
 if(epoch!==BC.contextEpoch||BC.base!==key)return;
 if(!d||d.error){BC.contextError=true;log.innerHTML='<div class="bc-welcome" role="alert">'+tx('build.ctx_failed',{why:esc(d&&d.error||tx('build.empty_reply'))})+'</div>';return;}
 if(d&&d.references&&window.bcRefsApply)bcRefsApply(d.references);  // 迭代继承基础本体最近一轮配置，之后仍可覆盖
 const rounds=(d&&d.rounds)||[];
 const hist=rounds.length
  ? rounds.slice(-3).map(r=>`<div class="bc-eg" style="cursor:default"><b>${tx('build.round_n',{n:r.round})} ›</b> ${esc(r.request||tx('build.no_request'))}</div>`).join('')
  : '<div class="muted" style="font-size:12px">'+tx('build.no_rounds')+'</div>';
 const egs=[tx('build.eg1'),
            tx('build.eg2'),
            tx('build.eg3')];
 log.innerHTML=`<div class="bc-welcome">
  <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="var(--acc)" stroke-width="1.4" style="margin:0 auto;display:block"><circle cx="6" cy="17.5" r="2.3"/><circle cx="18" cy="17.5" r="2.3"/><circle cx="12" cy="5.5" r="2.3"/><line x1="11" y1="7.5" x2="7" y2="15.4"/><line x1="13" y1="7.5" x2="17" y2="15.4"/><line x1="8.3" y1="17.5" x2="15.7" y2="17.5"/></svg>
  <div style="font-size:15px;color:var(--txt);font-weight:600;margin-top:6px">${tx('build.iter_title',{name:esc(name||key)})}</div>
  <div style="margin-top:6px;font-size:12.5px">${tx('build.iter_now',{o:d&&d.objects!=null?d.objects:'—',r:d&&d.relations!=null?d.relations:'—'})}${rounds.length?tx('build.iter_rounds',{n:rounds.length}):''}<br>
   ${tx('build.iter_basis',{refs:esc(window.bcRefsText?bcRefsText(d.references):'—')})}<br>
   ${tx('build.iter_merge')}</div>
  ${rounds.length?'<div style="margin-top:10px;font-size:12px;color:var(--sub);text-align:left">'+tx('build.iter_past')+'</div>':''}
  <div class="bc-egs">${hist}</div>
  <div style="margin-top:10px;font-size:12px;color:var(--sub);text-align:left">${tx('build.iter_egs')}</div>
  <div class="bc-egs">`+egs.map(q=>`<div class="bc-eg" onclick="bcPick(${jsAttr(q)},'')"><b>${tx('build.eg')}</b> ${esc(q)}</div>`).join('')+`</div></div>`;
 a11yScan();}
async function bcIterHist(){   // 展开/收起该本体的构建历程(存在产物里，换浏览器也还在)
 const box=$('#bc_iter_hist'),ar=$('#bc_iter_ar');
 if(box.style.display!=='none'){box.style.display='none';ar.textContent='▾';return;}
 box.style.display='block';ar.textContent='▴';box.innerHTML='<span class="muted">'+tx('build.reading')+'</span>';
 const epoch=BC.contextEpoch;const d=await J('/api/build/history/'+encodeURIComponent(BC.base)).catch(e=>({error:''+e}));
 if(epoch!==BC.contextEpoch||box.style.display==='none')return;
 if(d.error){box.innerHTML='<span class="muted">'+tx('build.read_failed',{why:esc(d.error)})+'</span>';return;}
 const rs=d.rounds||[];
 box.innerHTML=(rs.length?rs.map(r=>{
   const mg=r.merged?tx('build.merged',{o:r.merged.objects_added||0,l:r.merged.relations_added||0})
                      +(r.merged.relations_upgraded?tx('build.upgraded',{n:r.merged.relations_upgraded}):''):'';
   return `<div style="margin-bottom:5px"><b>${tx('build.round_n',{n:r.round})}</b> <span class="muted">${esc((r.at||'').slice(0,16).replace('T',' '))}</span>`
    +`<div style="margin-left:2px">${esc(r.request||tx('build.no_request'))}</div>`
    +`<div class="muted" style="font-size:12px">${tx('build.hist_src',{s:esc(r.source||'—'),n:r.tables??'—'})}`
    +(r.documents?tx('build.hist_docs',{n:r.documents}):'')+(r.skills&&r.skills.length?tx('build.hist_skills',{s:esc(r.skills.join(tx('build.sep')))}):'')
    +(r.references&&window.bcRefsText?tx('build.hist_refs',{s:esc(bcRefsText(r.references))}):'')
    +(r.cq_count?tx('build.hist_cq',{n:r.cq_count}):'')+esc(mg)+`</div></div>`;}).join('')
  :'<span class="muted">'+tx('build.no_rounds2')+'</span>')
  +`<div class="muted" style="font-size:12px;margin-top:4px">${tx('build.hist_now',{o:d.objects,r:d.relations})}</div>`;}
function bcIterClear(){if(BC_BUSY){toast(tx('build.busy_base'));return;}
 BC.contextEpoch=(BC.contextEpoch||0)+1;BC.contextLoading=false;BC.contextError=false;$('#bc_send').disabled=false;
 BC.base='';BC.baseName='';bcIterSync();
 const hb=$('#bc_iter_hist');if(hb){hb.style.display='none';hb.innerHTML='';}
 const ar=$('#bc_iter_ar');if(ar)ar.textContent='▾';
 const box=$('#bc_q');if(box)box.placeholder=tx('build.ask_ph');
 if(!BC.turns){BC.welcomed=false;bcWelcome();}}
function bcHintSync(){   // 底部「产出去向」与构建按钮文案随模式同步
 const dest=$('#bc_cur_dest'), btn=$('#bc_send');
 if(dest)dest.innerHTML=BC.base
   ? tx('build.dest_merge',{name:esc(BC.baseName)})
   : tx('build.dest_new');
 if(btn&&!BC_BUSY)btn.textContent=BC.base?tx('build.go_more'):tx('build.go');}
function bcIterSync(){const bar=$('#bc_iter_bar');if(!bar)return;
 // 迭代目标只对「本体名称」输入框有约束：迭代时名称由基础本体决定，填了也不会生效，故禁用避免误解
 const nm=$('#bc_name');
 if(BC.base){bar.style.display='flex';$('#bc_iter_nm').textContent=BC.baseName;
  if(nm){nm.disabled=true;nm.dataset.ph=nm.dataset.ph||nm.placeholder;
   nm.dataset.val=nm.dataset.val!==undefined?nm.dataset.val:nm.value;
   nm.value=BC.baseName;                    // 留着上一个新建名会被读成「要建这张图」
   nm.placeholder=tx('build.name_fixed');}}
 else{bar.style.display='none';
  if(nm){nm.disabled=false;if(nm.dataset.ph)nm.placeholder=nm.dataset.ph;
   if(nm.dataset.val!==undefined){nm.value=nm.dataset.val;delete nm.dataset.val;}}}
 bcHintSync();}
async function bcDistill(key,el){el.textContent=tx('build.saving');   // 从已构建图谱归纳可复用技能。
 const d=await J('/api/build/skill/from_graph',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:key})}).catch(e=>({error:''+e}));
 el.textContent=tx('build.distill');
 if(d.error){toast(d.error,false);return;}
 toast(tx('build.distilled',{name:d.name,n:Object.keys(d.verbs||{}).length}),true);bcSkills();}
let BC_DEL_ARM={};
async function bcDelBuilt(key,el){if(BC_BUSY&&BC.base===key){toast(tx('build.del_busy'));return;}
 if(BC_DEL_ARM[key]==='pending')return;
 if(!BC_DEL_ARM[key]){BC_DEL_ARM[key]=1;toast(tx('build.del_again'),false);
  setTimeout(()=>{if(BC_DEL_ARM[key]!=='pending')delete BC_DEL_ARM[key];},4000);return;}
 BC_DEL_ARM[key]='pending';if(window.OntologyLifecycle){try{await OntologyLifecycle.legacy(key,()=>{if(BC.base===key)bcIterClear();bcBuilt();});}catch(error){toast(error.message,false);}finally{delete BC_DEL_ARM[key];}return;}
 const d=await J('/api/build/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key})});delete BC_DEL_ARM[key];
 if(!d||d.error){toast(d&&d.error||tx('build.del_failed'),false);return;}
 if(BC.base===key)bcIterClear();          // 基础本体被删就解除选定，不留一个指向已不存在图谱的目标
 loaded.graph=0;bcBuilt();}
function bcWelcome(){if(BC.welcomed)return;BC.welcomed=true;
 const egs=[[tx('build.weg1'),''],
  [tx('build.weg2'),'uploads']];
 $('#bc_log').innerHTML=`<div class="bc-welcome">
  <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="var(--acc)" stroke-width="1.4" style="margin:0 auto;display:block"><circle cx="6" cy="17.5" r="2.3"/><circle cx="18" cy="17.5" r="2.3"/><circle cx="12" cy="5.5" r="2.3"/><line x1="11" y1="7.5" x2="7" y2="15.4"/><line x1="13" y1="7.5" x2="17" y2="15.4"/><line x1="8.3" y1="17.5" x2="15.7" y2="17.5"/></svg>
  <div style="font-size:15px;color:var(--txt);font-weight:600;margin-top:6px">${tx('build.w_title')}</div>
  <div style="margin-top:6px;font-size:12.5px">${tx('build.w_text')}</div>
  <div class="bc-egs">`+egs.map(e=>`<div class="bc-eg" onclick="bcPick(${jsAttr(e[0])},${jsAttr(e[1])})"><b>${tx('build.eg')}</b> ${esc(e[0])}</div>`).join('')+`</div></div>`;a11yScan();}
function bcPick(q,src){if(src){const s=(BC._sources||[]).find(x=>x.id===src);
  if(s&&s.ready)bcSelectSrc(src);                       // 仅切到就绪源；空的上传库不切，提示先上传
  else if(src==='uploads')toast(tx('build.no_upload'));}
 $('#bc_q').value=q;$('#bc_q').focus();}
async function bcFullTable(id,enabled){const d=await J('/api/build/connect/full_table',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,enabled})}).catch(()=>({error:tx('build.ft_failed')}));
 toast(d.error||(enabled?tx('build.ft_on'):tx('build.ft_off')),!d.error);if(!d.error)bcSources();}
const bcSrcName=s=>window.sourceLabel?sourceLabel(s,BC._sources):s.name;   // 与左上角数据源下拉同名
async function bcSources(){const d=await J('/api/build/sources').catch(()=>({sources:[],assets:[]}));
 if(!d||d.error||!Array.isArray(d.sources)){$('#bc_sources').innerHTML='<div class="muted" role="alert">'+esc(d&&d.error||tx('build.src_failed'))+'</div><button class="ghost" onclick="bcSources()">'+tx('build.reload')+'</button>';return;}
 BC._sources=d.sources||[];
 // 若当前选中源不可用(如空的上传库)，自动切到首个就绪源，避免构建时报"无可读表"
 if(!(d.sources||[]).some(s=>s.id===BC.src&&s.ready)){const rdy=(d.sources||[]).find(s=>s.ready);if(rdy){BC.src=rdy.id;BC.srcName=bcSrcName(rdy);}}
 $('#bc_src_n').textContent='('+(d.sources||[]).length+')';
 $('#bc_sources').innerHTML=(d.sources||[]).map(s=>{
  const on=s.id===BC.src?' on':'';const dot=s.ready?'ok':(s.builtin?'':'off');
  const del=s.builtin?'':`<span class="x" title="${tx('build.remove')}" onclick="event.stopPropagation();bcDelConn(${jsAttr(s.id)})">✕</span>`;
  // meta 一律是已转义的 HTML：只有抽样入口是固定标记，数据源自身的字段都经 esc
  const meta=s.kind==='sqlite'?esc(`${tx('build.src_tables',{n:s.tables})} · ${s.ready?tx('build.ready'):(s.builtin?tx('build.empty'):tx('build.unreadable'))}${s.sampled_at?tx('build.sampled',{at:s.sampled_at}):''}`)+(s.can_full_table?` · <a href="#" title="${tx('build.ft_title')}" onclick="event.stopPropagation();event.preventDefault();bcFullTable(${jsAttr(s.id)},${!s.full_table})">${s.full_table?tx('build.ft_is_on'):tx('build.ft_turn_on')}</a>`:'')
   :s.kind==='api'?esc(`${tx('build.api_src')}${s.ready?tx('build.fetched'):tx('build.not_fetched')}`)
   :(window.bcSampleable&&bcSampleable(s))?`${tx('build.ext')}<a href="#" onclick="event.stopPropagation();event.preventDefault();bcSampleDlg(${jsAttr(s.id)})">${tx('build.sample_link')}</a>${tx('build.sample_then')}`
   :esc(tx('build.ext')+tx('build.sample_kinds'));
  return `<div class="bc-srow${on}" onclick="bcSelectSrc(${jsAttr(s.id)})"><span class="dot ${dot}" aria-hidden="true"></span>
   <div style="flex:1;min-width:0"><div class="nm">${esc(bcSrcName(s))}</div><div class="mt">${meta}</div></div>${del}</div>`;}).join('');
 // 辅助资料；未解析格式只登记来源。
 const as=d.assets||[];$('#bc_asset_n').textContent='('+as.length+')';
 $('#bc_assets').innerHTML=as.length?as.map(a=>`<span class="bc-chip bc-mod-${esc(a.modality)}" title="${a.usable?tx('build.asset_use'):tx('build.asset_list')}"><b>${esc(a.modality)}</b>${esc(a.name)} <span class="muted">${a.kb}KB</span><span class="use">${a.usable?tx('build.evidence'):tx('build.listed')}</span><span class="x" title="${tx('build.del_asset')}" onclick="bcDelAsset(${jsAttr(a.name)})">✕</span></span>`).join(''):'<span class="muted">'+tx('build.no_assets')+'</span>';
 const cur=(d.sources||[]).find(s=>s.id===BC.src);if(cur){BC.srcName=bcSrcName(cur);$('#bc_cur_src').textContent=BC.srcName;}a11yScan();bcSyncHeight();}
function bcSelectSrc(id){if(window.APP_DATA&&APP_DATA.ready&&id!==appSourceId()){appSourceChange(id);return;}if(id!==BC.src)bcResetScope();BC.src=id;const s=(BC._sources||[]).find(x=>x.id===id);BC.srcName=s?bcSrcName(s):id;
 $('#bc_cur_src').textContent=BC.srcName;
 document.querySelectorAll('#bc_sources .bc-srow').forEach(r=>r.classList.remove('on'));
 bcSources();}
async function bcUpload(){const fs=$('#bc_files').files;if(!fs.length)return;
 const fd=new FormData();for(const f of fs)fd.append('files',f);
 toast(tx('build.uploading'));const d=await J('/api/build/upload',{method:'POST',body:fd}).catch(e=>({error:''+e}));
 $('#bc_files').value='';if(d.error){toast(d.error);return}
 const failed=(d.tables||[]).filter(t=>t.error),made=(d.tables||[]).filter(t=>!t.error);
 if(failed.length){toast(tx('build.up_failed',{why:failed.map(t=>t.table+' · '+t.error).join('; ')})+(made.length?tx('build.up_made',{t:made.map(t=>t.table).join('/')}):'')+((d.saved||[]).length?tx('build.up_saved',{n:d.saved.length}):''),false);bcSources();return;}
 toast(tx('build.up_ok',{n:(d.saved||[]).length})+(made.length?tx('build.up_tables',{t:made.map(t=>t.table).join('/')}):'')+((d.notes||[]).length?' · '+d.notes.map(n=>(n.sheet?'':n.file+' ')+n.note).join('; '):''));bcSources();}
async function bcSkillUpload(){const fs=$('#bc_skfile').files;if(!fs.length)return;
 const fd=new FormData();for(const f of fs)fd.append('files',f);
 const d=await J('/api/build/skill/upload',{method:'POST',body:fd}).catch(e=>({error:''+e}));
 $('#bc_skfile').value='';if(d.error){toast(d.error);return}toast(tx('build.sk_added',{s:(d.saved||[]).join(', ')}));bcSkills();}
function bcConnectDlg(){$('#bcc_msg').textContent='';const d=BC.def||{};
 if(!$('#bcc_name').value)$('#bcc_name').value=d.conn_name||'';
 if(!$('#bcc_path').value)$('#bcc_path').value=d.sqlite_path||'';   // 预填真实可用的 SQLite 路径(可改)
 $('#bc_conn_modal').style.display='flex';}
function bccKind(){const k=$('#bcc_kind').value;$('#bcc_path').style.display=k==='sqlite'?'block':'none';
 $('#bcc_dsn').style.display=k==='sqlite'?'none':'block';$('#bcc_cred').style.display=k==='sqlite'?'none':'flex';
 $('#bcc_hint').textContent=k==='sqlite'?tx('build.hint_sqlite'):tx('build.hint_ext');}
async function bcConnect(){const kind=$('#bcc_kind').value;
 const body={kind,name:$('#bcc_name').value,path:$('#bcc_path').value,dsn:$('#bcc_dsn').value};
 if(kind!=='sqlite'){body.user=$('#bcc_user').value;body.password=$('#bcc_pwd').value;}
 $('#bcc_msg').textContent=tx('build.connecting');
 const d=await J('/api/build/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(e=>({error:''+e}));
 if(d.error){$('#bcc_msg').textContent=d.error;return}
 $('#bc_conn_modal').style.display='none';$('#bcc_name').value='';$('#bcc_path').value='';$('#bcc_dsn').value='';$('#bcc_user').value='';$('#bcc_pwd').value='';
 toast(tx('build.connected',{name:d.conn.name}));bcSources();}
async function bcDelConn(id){if(!confirm(tx('build.conn_del')))return;
 await J('/api/build/connect/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
 if(BC.src===id){BC.src='uploads';}bcSources();}
async function bcDelAsset(name){
 if(!confirm(tx('build.asset_del_ask',{name})))return;
 const d=await J('/api/build/asset/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return}
 toast(tx('build.asset_deleted',{name})+(d.dropped_table?tx('build.asset_table',{t:d.dropped_table}):''),true);bcSources();}
async function bcView(key){loaded.graph=1;document.querySelector('[data-p=graph]').click();await graphs(key);}
// 构建结果卡渲染(live 与历史回放共用)
const QR=['pass','review','fail','legacy'];   // 验收结果的取值，名称在词典里
function qrText(v){return QR.includes(v)?tx('build.qr.'+v):v||'—';}
let BC_VIZ_SEQ=0;
function bcResultHTML(done,viewId='bcpreview_'+(++BC_VIZ_SEQ)){const s=done.stats||{};const e=done.evidence||{};
 const evtxt=[tx('build.r_tables',{n:e.tables??0}),e.docs?tx('build.r_docs',{n:e.docs}):'',(e.refs&&e.refs.length)?tx('build.r_refs',{n:e.refs.length}):''].filter(Boolean).join(' · ');
 const isllm=(done.method||'').indexOf('LLM 离线')<0;
 const result=(done.quality&&(done.quality.result||done.quality.gate))||s.quality_result||s.quality_gate||'review';
 const cq=done.quality&&done.quality.cq, cc=(cq&&cq.counts)||{};
 const cqtxt=(cq&&cq.provided)?tx('build.r_cq',{a:cc.answerable||0,n:cq.total||0,p:cc.partial||0,u:cc.unanswerable||0}):'';
 const reftxt=window.bcRefsText?bcRefsText(done.references):'';
 return `<div class="bc-result">
   <div class="hd"><span><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#22a058;margin-right:7px;vertical-align:middle"></span>${done.iterated?`${tx('build.r_merged',{name:esc(done.name)})}${done.iterations?tx('build.r_round',{n:esc(done.iterations)}):''}`:tx('build.r_done',{name:esc(done.name)})}</span><span class="muted" style="font-size:12px">${esc(done.elapsed)}s</span></div>
   ${done.iterated&&done.merge?`<div style="margin:8px 14px 0;padding:7px 10px;border:1px solid #cfe0ff;background:#f2f7ff;border-radius:6px;font-size:12px;color:#24406e">
    ${tx('build.r_added',{o:esc(done.merge.objects_added||0),l:esc(done.merge.relations_added||0),u:esc(done.merge.relations_upgraded||0),c:esc(done.merge.objects_enriched||0)})}<br>
    <span class="muted">${tx('build.r_kept',{n:esc(done.merge.relations_kept||0)})}</span></div>`:''}
   <div style="padding:8px 14px 0;display:flex;gap:6px;flex-wrap:wrap">
    <span class="tag ${isllm?'':'warn'}" style="${isllm?'background:#F0EBFB;color:#7c50e6':''}">${esc(done.method||tx('build.r_method'))}</span>
    ${evtxt?`<span class="tag" style="background:#F4F6FB;color:#606a7b">${tx('build.r_evidence',{t:esc(evtxt)})}</span>`:''}
    ${reftxt?`<span class="tag" style="background:#eef6ff;color:#315d8f">${tx('build.r_ref',{t:esc(reftxt)})}</span>`:''}
    <span class="tag ${result==='pass'?'ok':'warn'}">${tx('build.r_check',{t:esc(qrText(result))})}</span>
    ${cqtxt?`<span class="tag ${(cc.partial||cc.unanswerable)?'warn':'ok'}">${esc(cqtxt)}</span>`:''}</div>
   <div class="bc-stats" style="margin-top:8px">
    <div><b>${esc(s.objects??0)}</b><span>${tx('build.r_nodes')}</span></div><div><b>${esc(s.events??0)}</b><span>${tx('build.r_events')}</span></div><div><b>${esc(s.actions??0)}</b><span>${tx('build.r_actions')}</span></div>
    <div><b>${esc(s.links??0)}</b><span>${tx('build.r_links')}</span></div><div><b>${esc(s.verified??0)}</b><span>${tx('build.r_verified')}</span></div>
    <div><b>${esc(s.candidate??0)}</b><span>${tx('build.r_candidate')}</span></div></div>
   ${(s.concepts||s.themes||s.derived||s.caveats)?`<div class="muted" style="padding:8px 14px">${tx('build.r_extra',{c:esc(s.concepts||0),t:esc(s.themes||0),d:esc(s.derived||0),q:esc(s.caveats||0)})}</div>`:''}
   <div class="bc-summary">${esc(done.summary||'').replace(/\n/g,'<br>')}${done.note?`<div class="muted" style="margin-top:6px;font-size:12px">${tx('build.r_note',{t:esc(done.note)})}</div>`:''}</div>
   <div class="bc-viz-wrap"><div class="bc-viz-hd">${tx('build.r_preview')} <span class="muted" style="font-weight:400">${tx('build.r_hint')}</span></div>
    <div class="bc-viz" id="${esc(viewId)}"></div>
    <div class="bc-vizdet" id="${esc(viewId)}_detail"><span class="k">${tx('build.r_pick')}</span></div></div>
   <div class="bc-acts"><button onclick="bcView(${jsAttr(done.graph_key)})">${tx('build.r_open')}</button>
    <button onclick="dqStartFromOntology(${jsAttr(done.graph_key)})">${tx('build.r_ask')}</button>
    <button class="ghost" onclick="goReview(${jsAttr(done.graph_key)})">${tx('build.r_review')}</button></div></div>`;}
function bcRenderResult(log,done){const viewId='bcpreview_'+(++BC_VIZ_SEQ);log.insertAdjacentHTML('beforeend',bcResultHTML(done,viewId));bcRenderViz(done.graph_key,viewId);}
// ── 构建对话历史(localStorage，类比深度问数)──
let BC_CONV=null;
function bcAllConv(){try{const all=JSON.parse(localStorage.getItem('bc_convs')||'[]');return Array.isArray(all)?all.filter(c=>c&&typeof c.id==='string'&&Array.isArray(c.turns)&&c.turns.every(t=>t&&t.done&&typeof t.done.graph_key==='string')):[]}catch(e){return[]}}
function bcSaveConv(){if(!BC_CONV||!BC_CONV.turns.length)return;let all=bcAllConv().filter(c=>c.id!==BC_CONV.id);all.unshift(BC_CONV);all=all.slice(0,20);
 try{localStorage.setItem('bc_convs',JSON.stringify(all))}catch(e){}}
function bcHistToggle(){const p=$('#bc_hist_pop');const show=p.style.display==='none';p.style.display=show?'block':'none';if(show)bcRenderHist();}
function bcRenderHist(){const all=bcAllConv();
 $('#bc_hist_pop').innerHTML=all.length?all.map(c=>`<div class="it ${BC_CONV&&c.id===BC_CONV.id?'on':''}" onclick="bcOpen(${esc(JSON.stringify(c.id))})"><span class="t">${esc(c.title||tx('build.untitled'))}</span><span class="muted" style="font-size:12px">${tx('build.times',{n:(c.turns||[]).length})}</span><span class="del" title="${tx('build.delete')}" onclick="event.stopPropagation();bcDelConv(${esc(JSON.stringify(c.id))})">✕</span></div>`).join(''):'<div class="muted" style="padding:8px 6px">'+tx('build.no_conv')+'</div>';}
function bcDelConv(id){if(BC_BUSY){toast(tx('build.busy_hist'));return;}let all=bcAllConv().filter(c=>c.id!==id);try{localStorage.setItem('bc_convs',JSON.stringify(all))}catch(e){}
 if(BC_CONV&&BC_CONV.id===id){BC_CONV=null;bcNew();}bcRenderHist();}
function bcOpen(id){if(BC_BUSY){toast(tx('build.busy'));return;}const c=bcAllConv().find(x=>x.id===id);if(!c)return;
 bcSaveConv();                                               // 先存当前
 bcIterClear();                                              // 历史回放不沿用另一对话的合并目标
 (BC._viz||[]).forEach(gr=>{try{gr.destroy();}catch(_){}});BC._viz=[];
 BC_CONV=c;BC.welcomed=true;$('#bc_hist_pop').style.display='none';
 const last=(c.turns||[]).slice(-1)[0];if(last&&last.done&&last.done.references&&window.bcRefsApply)bcRefsApply(last.done.references);
 const log=$('#bc_log');log.innerHTML='';
 (c.turns||[]).forEach(t=>{log.insertAdjacentHTML('beforeend',`<div class="bc-user">${esc(t.q)}</div>`);bcRenderResult(log,t.done);});
 BC.turns=(c.turns||[]).length;$('#bc_conv_n').textContent=tx('build.turn',{n:BC.turns});log.scrollTop=0;}
// 切换语言:列表按新语言重画,正在输入的内容保留;构建进行中不动对话区,避免打断过程输出
async function bcRefreshLang(){
 bcDefaultQuery();
 const nm=$('#bc_name');if(nm&&BC.base)nm.dataset.ph=tx('build.name_ph');
 if(window.bcRefsLang)bcRefsLang();
 $('#bc_cur_src').textContent=BC.srcName;$('#bc_cur_sk').textContent=BC.skills.size;
 bcIterSync();if(BC.base)$('#bc_q').placeholder=tx('build.iter_ph');
 if(BC_BUSY)$('#bc_send').textContent=tx('build.building');
 if(BC.turns)$('#bc_conv_n').textContent=tx('build.turn',{n:BC.turns});
 const hist=$('#bc_iter_hist');if(hist.style.display!=='none'){hist.style.display='none';await bcIterHist();}
 bcSources();bcSkills();bcBuilt();if($('#skc_modal').style.display!=='none')skcPoll().then(async()=>skcRender(await J('/api/build/skill_compare/results').catch(()=>({empty:true}))));if($('#bc_hist_pop').style.display!=='none')bcRenderHist();
 if(BC_BUSY)return;
 if(!BC.turns&&$('#bc_log').querySelector('.bc-welcome')){if(BC.base)await bcIterWelcome(BC.base,BC.baseName);else{BC.welcomed=false;bcWelcome();}}
 else if(BC_CONV&&BC_CONV.turns.length&&!$('#bc_log').querySelector('.bc-prep')){
  (BC._viz||[]).forEach(g=>{try{g.destroy();}catch(_){}});BC._viz=[];const log=$('#bc_log');log.innerHTML='';
  BC_CONV.turns.forEach(t=>{log.insertAdjacentHTML('beforeend',`<div class="bc-user">${esc(t.q)}</div>`);bcRenderResult(log,t.done);});
 }
}
