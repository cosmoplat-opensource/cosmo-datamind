/* 本体评审页:选择本体、对象与业务语义复核、问数反馈回放、评审表单(DR-256 从主页面移出)。关系表在 review.js。 */
// ── 本体评审(人机协同)：机器提议 → 人逐条裁决；通过→asserted / 否决→剔除；白名单op可撤销 ──
let RV_KEY=null;
async function reviewInit(){const gs=await JL('/api/graphs')||[];
 $('#rv_sel').innerHTML=gs.map(g=>`<option value="${esc(g.id)}">${esc(tx('claw.graph_option',{name:g.name,n:g.nodes,e:g.edges}))}</option>`).join('');
 if(RV_KEY&&gs.some(g=>g.id===RV_KEY))$('#rv_sel').value=RV_KEY;
 rvLoad();}
async function rvFbLoad(){const d=await J('/api/chat/feedback').catch(()=>null);const el=$('#rv_fb');if(!el)return;
 if(!d||!d.items||!d.items.length){el.hidden=true;return;}
 const open=d.items.filter(x=>x.verdict==='needs_work'&&!x.resolved);
 el.hidden=false;
 const outcomes={same:['ok',tx('review.fb.same')],changed:['warn',tx('review.fb.changed')],no_answer:['warn',tx('review.fb.no_answer')],no_baseline:['',tx('review.fb.no_baseline')],unstable:['',tx('review.fb.unstable')],
  edit_effect:['ok',tx('review.fb.edit_effect')],no_effect:['',tx('review.fb.no_effect')],reverse:['warn',tx('review.fb.reverse')],regressed:['warn',tx('review.fb.regressed')],improved:['ok',tx('review.fb.improved')]};
 el.innerHTML=`<h3 style="margin:0 0 8px;display:flex;flex-wrap:wrap;align-items:center;gap:8px">${tx('review.fb.title')}<span class="muted" style="font-weight:400;font-size:12px">${tx('review.fb.counts',{n:open.length,u:d.useful})}</span>
   <span style="flex:1"></span><button class="ghost" onclick="rvFbRegression(this)" title="${tx('review.fb.replay_tip')}">${tx('review.fb.replay_useful')}</button>
   <button class="ghost" onclick="rvFbRegression(this,true)" title="${tx('review.fb.paired_tip')}">${tx('review.fb.paired_btn')}</button></h3>
   <div class="muted" style="font-size:12px;margin-bottom:6px">${tx('review.fb.note')}</div><div id="rv_fb_reg"></div>`
  +(open.length?'<table><tr><th>'+tx('review.col.time')+'</th><th>'+tx('review.col.question')+'</th><th>'+tx('review.col.comment')+'</th><th>'+tx('review.col.from')+'</th><th>'+tx('review.col.last_replay')+'</th><th>'+tx('review.col.act')+'</th></tr>'+open.map(x=>{const rp=(x.replays||[])[0];const oc=rp?outcomes[rp.outcome]||['',rp.outcome]:null;
   return `<tr style="background:#FFFBEB"><td class="muted" style="font-size:12px;white-space:nowrap">${esc(x.ts)}</td><td>${esc(x.question)}</td>
    <td>${esc(x.comment)||'<span class=muted>-</span>'}</td><td class="muted">${x.mode==='diagnose'?tx('review.fb.diagnose'):tx('review.fb.qa')}</td>
    <td>${rp?`<span class="tag ${oc[0]}">${esc(oc[1])}</span> <span class="muted" style="font-size:12px" title="${esc(rp.explain||'')}">${esc(rp.ts)}</span>`:(x.snapshot&&x.snapshot.length?'<span class="muted">'+tx('review.fb.not_replayed')+'</span>':'<span class="muted">'+tx('review.fb.no_snapshot')+'</span>')}</td>
    <td style="white-space:nowrap"><button class="ghost" onclick="rvFbReplay(${jsAttr(x.id)},this)">${tx('review.fb.replay')}</button> ${x.versions&&x.versions.length&&x.snapshot&&x.snapshot.length?`<button class="ghost" onclick="rvFbReplay(${jsAttr(x.id)},this,true)" title="${tx('review.fb.compare_tip')}">${tx('review.fb.compare')}</button> `:''}<button class="ghost" onclick="rvFbResolve(${jsAttr(x.id)})">${tx('review.fb.resolve')}</button></td></tr>`;}).join('')+'</table>'
   :'<div class="muted">'+tx('review.fb.none')+'</div>');}
async function rvFbReplay(id,btn,paired){toast(paired?tx('review.fb.asking_pair'):tx('review.fb.asking'),true);
 const d=await J('/api/chat/feedback/replay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(paired?{id,runs:2,paired:true}:{id,runs:2})});
 if(d.error){toast(tx('review.fb.failed')+d.error,false);return;}
 if(paired&&d.paired===false){toast(tx('review.fb.cannot')+(d.reason||''),false);return;}
 toast(d.explain||tx('review.fb.done'),['changed','edit_effect','improved'].includes(d.outcome));rvFbLoad();}
async function rvFbRegression(btn,paired){const st=await J('/api/chat/feedback/regression',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(paired?{paired:true}:{})});
 if(st.error){toast(st.error,false);return;}const box=$('#rv_fb_reg');if(box)box.innerHTML='<div class="muted" style="font-size:12px">'+tx('review.fb.running')+'</div>';
 const poll=async()=>{const j=await J('/api/chat/feedback/regression');if(j.running){setTimeout(poll,3000);return;}const b=$('#rv_fb_reg');if(!b)return;
  if(j.error||!j.result){b.innerHTML=`<div style="color:#b91c1c;font-size:12px">${tx('review.fb.read_failed')}${esc(j.error||tx('review.fb.no_result'))}</div>`;return;}const r=j.result;
  if(r.error){b.innerHTML=`<div style="color:#b91c1c;font-size:12px">${tx('review.fb.failed')}${esc(r.error)}</div>`;return;}
  if(r.paired){const p=r.paired,pc=v=>v==null?'-':(v*100).toFixed(0)+'%',sk=Object.entries(p.skipped||{});
   b.innerHTML=`<div class="step" style="font-size:13px;margin-bottom:8px">${tx('review.fb.paired',{n:p.n,a:pc(p.before_mean),b:pc(p.after_mean),d:p.n?(p.diff*100).toFixed(1):'-'})}`
    +(p.n?tx('review.fb.interval',{a:(p.lo*100).toFixed(1),b:(p.hi*100).toFixed(1)}):'')+`<div style="margin-top:4px">${esc(p.verdict)}</div>`
    +((p.worse||[]).length?'<div style="margin-top:4px">'+tx('review.fb.fewer')+p.worse.map(c=>esc(c.question)).join(tx('metric.sep'))+'</div>':'')
    +(sk.length?'<div class="muted" style="margin-top:4px">'+tx('review.fb.unpaired')+sk.map(([k,v])=>esc(k)+' '+v).join('; ')+'</div>':'')+'</div>';return;}
  b.innerHTML=`<div class="step" style="font-size:13px;margin-bottom:8px">${tx('review.fb.summary',{n:r.replayed,s:r.same,c:(r.changed||[]).length,x:r.no_answer,u:r.unstable||0,k:r.skipped})}`
   +((r.changed||[]).length?'<div style="margin-top:4px">'+tx('review.fb.changed_list')+r.changed.map(c=>esc(c.question)).join(tx('metric.sep'))+'</div>':'')+'</div>';};
 setTimeout(poll,1500);}
async function rvFbResolve(id){const d=await J('/api/chat/feedback/resolve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}toast(tx('review.fb.resolved'),true);rvFbLoad();}
async function rvLoad(){RV_KEY=$('#rv_sel').value;if(!RV_KEY)return;
 rvFbLoad();
 if($('#rv_who')&&!$('#rv_who').value)$('#rv_who').value=localStorage.getItem('rv_reviewer')||'';
 const graph=RV_KEY,seq=++RV_LOAD_SEQ,d=await J('/api/ont/review?graph='+encodeURIComponent(graph)).catch(e=>({error:''+e}));
 if(seq!==RV_LOAD_SEQ||RV_KEY!==graph)return;
 if(d.error){$('#rv_body').innerHTML=`<div class="muted">${esc(d.error)}</div>`;return;}
 const semanticEl=$('#rv_semantic');if(semanticEl){semanticEl.hidden=!(d.semantic||[]).length;semanticEl.innerHTML=rvSemanticHTML(d.semantic||[]);}
 const c=d.counts;$('#rv_kpis').innerHTML=`<span class="tag warn">${tx('review.kpi.pending',{n:c.pending})}</span> <span class="tag ok">${tx('review.kpi.approved',{n:c.approved})}</span> <span class="tag evt">${tx('review.kpi.rejected',{n:c.rejected})}</span> <span class="muted" style="margin-left:6px">${tx('review.kpi.total',{n:c.total})}${c.disputed?tx('review.kpi.disputed',{n:c.disputed}):''}</span>`+((d.replay_failed||[]).length?` <span class="tag warn" title="${esc(d.replay_failed.map(f=>f.op+' '+f.target+': '+f.error).join('\n'))}">${tx('review.replay_failed',{n:d.replay_failed.length})}</span>`:'');
 rvRender(d);                       // 关系表、证据、筛选与批量操作在 modules/review.js
 $('#rv_undo').disabled=!(d.undoable>0);$('#rv_undo').title=d.undoable>0?tx('review.undoable',{n:d.undoable}):tx('review.nothing_to_undo');
 const ob=$('#rv_objs');if(ob){ob.hidden=false;
  ob.innerHTML=`<details${d.counts.obj_candidate?' open':''}><summary style="cursor:pointer;font-weight:600">${tx('review.objects',{n:d.counts.objects,c:d.counts.obj_candidate})}<span class="muted" style="font-weight:400;font-size:12px;margin-left:8px">${tx('review.objects_hint')}</span></summary>`+
  '<table style="margin-top:8px"><tr><th>'+tx('review.col.object')+'</th><th>'+tx('review.col.kind')+'</th><th>'+tx('review.col.state')+'</th><th>'+tx('review.col.tables')+'</th><th>'+tx('review.col.record')+'</th><th>'+tx('review.col.act')+'</th></tr>'+(d.objects||[]).map(o=>
   `<tr style="${o.candidate?'background:#FFFBEB':''}"><td>${esc(o.name)}<div class="muted" style="font-size:12px">${esc(o.id)}</div></td>
    <td>${esc(KNM(o.kind))}</td><td>${rvObjectStatus(o)}</td>
    <td class="muted" style="font-size:12px">${esc((o.tables||[]).join(tx('metric.sep')))||'-'}</td>
    <td>${o.by?`<div class="muted" style="font-size:12px">${esc(o.by)}${o.time?' · '+esc(o.time):''}</div>`:''}${o.reason?`<div class="muted" style="font-size:12px">${esc(o.reason)}</div>`:'<span class="muted" style="font-size:12px">-</span>'}</td>
    <td>${o.candidate?`<button class="ghost" onclick="rvObjConfirm(${jsAttr(o.id)})">${tx('review.confirm')}</button> `:''}<button class="ghost" onclick="rvObjDel(${jsAttr(o.id)})">${tx('review.delete')}</button></td></tr>`).join('')+'</table></details>';}}
function rvSemanticHTML(items){
 const labels={concepts:tx('review.sem.concepts'),themes:tx('review.sem.themes'),derived:tx('review.sem.derived'),caveats:tx('review.sem.caveats')};
 return '<h3>'+tx('review.sem.title')+'</h3><div class="muted">'+tx('review.sem.note')+'</div>'+
 '<table><tr><th>'+tx('review.col.proposal')+'</th><th>'+tx('review.col.meaning')+'</th><th>'+tx('review.col.basis')+'</th><th>'+tx('review.col.act')+'</th></tr>'+items.map(c=>{
  const title=c.name||c.statement||tx('review.sem.unnamed'),state=c.status==='asserted'?tx('review.sem.confirmed'):c.status==='rejected'?tx('review.sem.rejected'):tx('review.sem.waiting');
  const binding=c.table?`${c.table}.${c.column||c.name_col||''}${c.filter?' WHERE '+c.filter:''}`:(c.formula||'');
  return `<tr><td>${esc(title)}<div class="muted">${esc(labels[c.kind]||c.kind)}</div></td><td>${esc(c.definition||c.statement||'')}<div style="overflow-wrap:anywhere">${esc(binding)}</div></td>
   <td>${esc(state)}${c.binding_status==='stale'?'<div class="tag warn">'+tx('review.sem.stale')+'</div>':c.binding_status==='unresolved'?'<div class="tag warn">'+tx('review.sem.unresolved')+'</div>':''}${c.review_by?`<div class="muted">${esc(c.review_by)} · ${esc(c.review_time||'')} · ${esc(c.review_reason||'')}</div>`:''}
   <details><summary>${tx('review.sem.show')}${c.kind==='derived'?tx('review.sem.formula_note'):''}</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(JSON.stringify({evidence:c.evidence,codes:c.codes,uses:c.uses},null,2))}</pre></details></td>
   <td><button class="ghost" onclick="rvmOpen('confirm_semantic',${jsAttr(c.target)},${jsAttr(title)})">${tx('review.sem.confirm')}</button> <button class="ghost" onclick="rvmOpen('reject_semantic',${jsAttr(c.target)},${jsAttr(title)})">${tx('review.sem.reject')}</button></td></tr>`;
 }).join('')+'</table>';}
function rvWho(){return ($('#rv_who')&&$('#rv_who').value.trim())||localStorage.getItem('rv_reviewer')||'';}
function rvSaveWho(){try{localStorage.setItem('rv_reviewer',$('#rv_who').value.trim());}catch(e){}}
// ── 页面内评审表单(评审人 + 评审意见 可见输入；不依赖浏览器原生弹窗，防被"阻止对话框"设置吞掉)──
let RVM=null;   // {op,target,params,needReason,graphPage}
// 每次打开时取当前语言的文字
const rvmMeta=()=>({confirm_relation:[tx('review.m.approve'),tx('review.m.comment_opt'),false],reject_relation:[tx('review.m.rejecting'),tx('review.m.why_reject'),true],
 confirm_semantic:[tx('review.m.sem'),tx('review.m.sem_hint'),false],
 reject_semantic:[tx('review.m.sem_reject'),tx('review.m.why_reject'),true],
 remove_relation:[tx('review.m.del_rel'),tx('review.m.why_delete'),true],verb:[tx('review.m.verb'),tx('review.m.verb_note'),false],
 add_relation:[tx('review.m.reconfirm'),tx('review.m.basis'),true],
 confirm:[tx('review.m.obj'),tx('review.m.comment_opt'),false],remove_object:[tx('review.m.del_obj'),tx('review.m.why_delete'),true]});
function rvmOpen(op,target,sub,params,graphPage){const[title,clabel,need]=rvmMeta()[op]||[op,tx('review.m.comment'),false];
 RVM={op,target,params:params||{},needReason:need,graphPage:!!graphPage,graph:graphPage?GRAPH_CUR.key:RV.data?.graph||RV_KEY};
 $('#rvm_ok').disabled=false;$('#rvm_title').textContent=title;$('#rvm_sub').textContent=sub||target;
 $('#rvm_clabel').textContent=clabel;$('#rvm_comment').value='';
 $('#rvm_who').value=rvWho()||localStorage.getItem('rv_reviewer')||'';
 $('#rvm_verb_w').hidden=(op!=='verb');if(op==='verb')$('#rvm_verb').value=(params&&params.verb)||'';
 $('#rv_modal').style.display='flex';($('#rvm_who').value?$('#rvm_comment'):$('#rvm_who')).focus();}
function rvmClose(){$('#rv_modal').style.display='none';RVM=null;}
async function rvmSubmit(){if(!RVM)return;
 const who=$('#rvm_who').value.trim();if(!who){toast(tx('review.need_who'),false);$('#rvm_who').focus();return;}
 const reason=$('#rvm_comment').value.trim();
 if(RVM.needReason&&!reason){toast(tx('review.need_reason'),false);$('#rvm_comment').focus();return;}
 let params=RVM.params;
 if(RVM.op==='verb'){const v=$('#rvm_verb').value.trim();if(!v||v.length>12){toast(tx('review.verb_len'),false);$('#rvm_verb').focus();return;}params={verb:v};}
 try{localStorage.setItem('rv_reviewer',who);}catch(e){}
 if($('#rv_who'))$('#rv_who').value=who;
 const review=RVM,graph=review.graph,source=review.graphPage?'graph':'review';
 if(graph!==(review.graphPage?GRAPH_CUR.key:RV.data?.graph||RV_KEY)){rvmClose();toast(tx('review.switched'),false);return;}
 if(review.busy)return;review.busy=true;$('#rvm_ok').disabled=true;
 const payload=RVM.batch?{graph,reviewer:who,source,ops:RVM.batch.map(target=>({op:RVM.op,target,reason}))}
  :{graph,reviewer:who,source,op:{op:RVM.op,target:RVM.target,params,reason}};
 const d=await J('/api/ont/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}).catch(e=>({error:''+e}));
 if(RVM!==review)return;$('#rvm_ok').disabled=false;review.busy=false;
 if(d.error){toast(d.error,false);return;}
 const gp=RVM.graphPage,n=RVM.batch?RVM.batch.length:1;rvmClose();toast(n>1?tx('review.saved_n',{n,who}):tx('review.saved',{who}),true);
 if(gp){$('#g_detail').style.display='none';drawGraph(GRAPH_CUR.key);}else rvLoad();}
function rvOp(op,tgt){rvmOpen(op,'rel:'+tgt,tx('review.rel_name')+tgt);}
function rvDelRel(tgt){rvmOpen('remove_relation','rel:'+tgt,tx('review.rel_name')+tgt);}
function rvVerb(tgt,cur){rvmOpen('verb','rel:'+tgt,tx('review.rel_name')+tgt,{verb:cur});}
function rvObjConfirm(id){rvmOpen('confirm','obj:'+id,tx('review.obj_name')+id);}
function rvObjDel(id){rvmOpen('remove_object','obj:'+id,tx('review.obj_name')+id+tx('review.with_rels'));}
async function rvUndo(){const d=await J('/api/ont/undo',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:RV_KEY})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}toast(tx('review.undone'),true);rvLoad();}
// 切换语言:重取一次评审数据并重画,已填的评审人和筛选条件保留
async function rvRefreshLang(){const key=RV_KEY;await reviewInit();if(key&&$('#rv_sel').value!==key){$('#rv_sel').value=key;rvLoad();}}
