/* 问数评测(DR-134、DR-232、DR-241、DR-254)。答案和取数范围分开报告;没有参考查询的旧记录只按答案判分。 */
let QE_TIMER=null;
// qeVersion 管页面装载与进度轮询;qeViewVersion 只管「未完成评测」视图的请求,两者互不作废。
let qeVersion=0,qeCheckVersion=0,qeViewVersion=0;
const QE_RETRY_DELAYS=[4000,8000,16000,30000];

async function qeCheck(){
 const version=++qeCheckVersion,out=$('#qe_coverage');
 out.hidden=false;
 out.textContent=tx('qa.eval.checking');
 $('#qe_check').disabled=true;
 const data=await J('/api/eval/coverage').catch(()=>({error:tx('qa.eval.check_failed')}));
 if(version!==qeCheckVersion)return;
 $('#qe_check').disabled=false;
 if(data.error||!data.n){out.textContent=data.error||tx('qa.eval.nothing_to_check');return;}
 const keys=['A','B','C'];
 out.innerHTML=`<strong>${tx('qa.eval.coverage')}</strong><div class="qe-counts">${keys.map(k=>`<b>${tx('qa.eval.group_n',{k})} ${esc(data.counts[k])}/${esc(data.n)}</b>`).join('')}</div>
  <div class="muted">${tx('qa.eval.coverage_note')}</div><details><summary>${tx('qa.eval.by_question')}</summary><table><thead><tr><th>${tx('qa.eval.question')}</th>${keys.map(k=>`<th>${tx('qa.eval.group_n',{k})}</th>`).join('')}</tr></thead><tbody>`
  +data.items.map(it=>`<tr><td>${esc(it.q)}</td>${keys.map(k=>`<td>${it.covered[k]?tx('qa.eval.complete'):tx('qa.eval.missing')}</td>`).join('')}</tr>`).join('')+'</tbody></table></details>';
}
// 「查看未完成的评测」按钮的文字只由 dataset.open 决定,所有改动状态的地方都经这里刷新。
function qeAttemptLabel(){
 const button=$('#qe_attempt');
 button.textContent=button.dataset.open==='true'?tx('qa.eval.back'):tx('qa.eval.unfinished');
}
async function qeLoad(){
 ++qeCheckVersion;
 $('#qe_coverage').hidden=true;
 qeMode();qeSet();qeHistory();
 $('#qe_check').disabled=false;
 $('#qe_run').disabled=true;
 const version=++qeVersion;
 ++qeViewVersion;
 clearTimeout(QE_TIMER);
 $('#qe_attempt').dataset.open='';
 qeAttemptLabel();
 const data=await J('/api/eval/results').catch(()=>({error:tx('qa.eval.unreadable')}));
 if(version!==qeVersion)return;
 qeRender(data);
 qePoll(version);
}
async function qePoll(version=qeVersion, refresh=false, failures=0){
 clearTimeout(QE_TIMER);
 const st=await J('/api/eval/status').catch(()=>({error:tx('qa.eval.no_status')}));
 if(version!==qeVersion)return;
 if(st.error){
  // 状态读不到时不知道是否仍在评测:按钮保持原样,隔一会儿自动重读(4→8→16→30 秒),恢复后照常更新。
  const wait=QE_RETRY_DELAYS[Math.min(failures,QE_RETRY_DELAYS.length-1)];
  $('#qe_status').textContent=tx('qa.eval.retry_in',{error:st.error,s:wait/1000});
  QE_TIMER=setTimeout(()=>qePoll(version,refresh,failures+1),wait);
  return;
 }
 // 没有模型时只能做本地规则的评测;使用者还没有自己选过时直接切到这一项
 QE_READY=st.ready!==false;
 if(!QE_READY&&!$('#qe_groups').dataset.chosen)$('#qe_groups').value='L';
 qeMode();
 $('#qe_run').disabled=!!st.running||!qeCanRun();
 const toggle=$('#qe_attempt');
 toggle.hidden=!st.incomplete;
 if(!st.incomplete)toggle.dataset.open='';
 qeAttemptLabel();
 $('#qe_status').textContent=st.notice||(!st.running&&!qeCanRun()?tx('qa.eval.no_model'):st.running
  ?tx('qa.eval.running',{done:st.done,total:st.total,at:st.progress})
  :st.progress==='完成'?tx('qa.eval.started',{ts:st.started||''}):st.progress||'');
 if(refresh&&!st.running){
  const data=await J('/api/eval/results').catch(()=>({error:tx('qa.eval.unreadable')}));
  if(version!==qeVersion)return;
  ++qeViewVersion;
  toggle.dataset.open='';
  qeAttemptLabel();
  qeRender(data);
  qeHistory();
 }
 if(st.running)QE_TIMER=setTimeout(()=>qePoll(version,true),4000);
}
async function qeAttempt(){
 const button=$('#qe_attempt');
 if(button.dataset.open==='true'){button.dataset.open='';return qeLoad();}
 // 查看未完成记录只换下方的表格,不能动 qeVersion:否则正在进行的进度轮询会被判为过期而停住。
 const page=qeVersion,view=++qeViewVersion;
 const data=await J('/api/eval/results?attempt=incomplete').catch(()=>({error:tx('qa.eval.unreadable')}));
 if(page!==qeVersion||view!==qeViewVersion)return;
 button.dataset.open='true';
 qeAttemptLabel();
 qeRender(data);
}
async function qeRun(){
 const groups=[...($('#qe_groups').value||'D')],model=groups.some(k=>!'DL'.includes(k))?$('#qe_model').value.trim():'';
 const repeats=+$('#qe_repeats').value||1;
 const version=++qeVersion;
 ++qeViewVersion;
 clearTimeout(QE_TIMER);
 $('#qe_run').disabled=true;
 $('#qe_attempt').hidden=true;
 $('#qe_attempt').dataset.open='';
 qeAttemptLabel();
 const data=await J('/api/eval/run',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({groups,repeats,...(model?{model}:{})})}).catch(e=>({error:String(e)}));
 if(version!==qeVersion)return;
 if(data.error){
  toast(data.error,false);
  // 已有评测在跑:接着跟踪那一轮;其他错误(如模型标识不对)改正后可以直接重试
  if(data.job?.running)return qePoll(version,true);
  $('#qe_run').disabled=false;
  $('#qe_status').textContent=data.error;
  return;
 }
 toast(tx('qa.eval.begun'),true);
 qePoll(version,true);
}
function qeRuns(record){
 return record.runs?.length?record.runs:[record];
}
function qeMissing(x){
 return x.state==='not_run'||(!x.refused&&!x.sql&&x.err&&!x.exec&&x.correct!==true);
}
// 拒答包括模型说明缺少数据,以及本体约束拦下的查询。应当拒答的题没有参考表,只看有没有给出结果。
function qeRefused(x){return x.refused||x.gate_block;}
const QE_GROUPS=['D','L','A','B','C'];
let QE_READY=true;
const qeCanRun=()=>QE_READY||$('#qe_groups').value==='L';
const qeName=k=>({A:tx('qa.eval.arm_a'),B:tx('qa.eval.arm_b'),C:tx('qa.eval.arm_c'),D:tx('qa.eval.arm_d'),L:tx('qa.eval.arm_l')}[k]||k);
// 数值保留两位小数并加千分位,完整数值放在悬停提示里
function qeNum(v){
 const n=typeof v==='number'?v:/^-?\d+(\.\d+)?$/.test(String(v??''))?Number(v):NaN;
 return Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:2}):String(v??'');
}
// 选「实际问数」时用引擎设置里的模型,不能另行指定
function qeMode(){const own='DL'.includes($('#qe_groups').value||'D');$('#qe_model').hidden=own;$('#qe_model_label').hidden=own;}

function qeRefuseCell(runs,missing){
 const n=runs.length,ok=runs.filter(qeRefused).length,wrong=runs.filter(x=>x.exec).length;
 const label=ok===n?tx('qa.eval.refused_ok'):wrong?tx('qa.eval.made_up'):tx('qa.eval.exec_failed');
 const first=runs.find(x=>x.exec)||runs[0];
 const flags=[...(n>1?[tx('qa.eval.refused_n',{ok,n})]:[]),...(missing?[tx('qa.eval.not_run_n',{k:missing,n:n+missing})]:[])];
 return `<td><strong class="${ok===n?'qe-ok':'qe-bad'}">${label}</strong><div>${esc(first.exec?qeNum(first.value??tx('qa.eval.empty')):first.err||'')}</div><small>${flags.join(' · ')}</small></td>`;
}
function qeCell(r,refuse){
 const all=qeRuns(r),missing=all.filter(qeMissing);
 if(missing.length===all.length)return `<td><strong>${tx('qa.eval.not_run_n',{k:missing.length,n:all.length})}</strong><div>${esc(missing[0].err||tx('qa.eval.no_sql'))}</div></td>`;
 // 部分运行未执行:其余各次照常显示,未执行的次数单独注明(服务端同样不把它们计入分母)
 const runs=all.filter(x=>!qeMissing(x)),n=runs.length;
 if(refuse)return qeRefuseCell(runs,missing.length);
 const count=key=>runs.filter(x=>x[key]===true).length,ok=count('correct');
 const scoped=runs.some(x=>x.reference||x.scope_match!=null);
 const mismatch=runs.some(x=>x.correct&&x.scope_match!==true&&scoped);
 const flags=[];
 if(r.coverage===false)flags.push(tx('qa.eval.lacks_columns'));
 if(n>1){
  flags.push(tx('qa.eval.match_n',{ok,n}));
  if(scoped)flags.push(tx('qa.eval.scope_n',{ok:count('scope_match'),n}));
 }else if(r.scope_match===false&&!r.refused)flags.push(tx('qa.eval.scope_differs'));
 if(missing.length)flags.push(tx('qa.eval.not_run_n',{k:missing.length,n:all.length}));
 const label=mismatch?tx('qa.eval.check_scope'):ok===n?tx('qa.eval.right'):ok?tx('qa.eval.partly'):r.gate_block?tx('qa.eval.blocked'):r.refused?tx('qa.eval.refused'):r.exec?tx('qa.eval.wrong'):tx('qa.eval.exec_failed');
 const value=r.rows?tx('qa.eval.rows_n',{n:r.rows.total}):r.value!=null?qeNum(r.value):r.err||'';
 return `<td title="${esc(r.value??'')}"><strong class="${!mismatch&&ok===n?'qe-ok':'qe-bad'}">${label}</strong>${n>1?'':`<div>${esc(value)}</div>`}<small>${flags.join(' · ')}</small></td>`;
}
// 一题是否需要查看:任一组有答错、误拒、范围不一致或未执行
// 题目类型:自带题集标了类型;使用者自己的题没有时归入“其他”
const QE_TYPES=['total','filter','time','rank','group','ratio','none'];
const qeType=t=>QE_TYPES.includes(t)?tx('qa.eval.type.'+t):t||tx('qa.eval.type.other');
// 一道题一组的得分:未运行的次数不计入
function qeScore(it,k,scoped){const list=qeRuns(it.arms?.[k]||{}).filter(x=>!qeMissing(x));
 return list.length?list.filter(x=>x.correct&&(!scoped||x.scope_match===true||qeRefused(x))).length/list.length:null;}
// 按类型列出各组答对多少,看出哪类问题答得不好
function qeByType(items,groups){
 const kinds=[...new Set(items.map(it=>it.type||''))];if(kinds.length<2)return '';
 kinds.sort((a,b)=>(QE_TYPES.indexOf(a)+1||99)-(QE_TYPES.indexOf(b)+1||99));
 const scoped=Object.fromEntries(groups.map(k=>[k,items.some(it=>qeRuns(it.arms?.[k]||{}).some(x=>x.reference||x.scope_match!=null))]));
 return `<h4 class="mt-12">${tx('qa.eval.by_type')}</h4><table class="qe-table qe-types"><tr><th>${tx('qa.eval.type')}</th>${groups.map(k=>`<th>${qeName(k)}</th>`).join('')}</tr>`
  +kinds.map(t=>{const own=items.filter(it=>(it.type||'')===t);
   return `<tr><td>${esc(qeType(t))} <small class="muted">${own.length}</small></td>`+groups.map(k=>{const v=own.map(it=>qeScore(it,k,scoped[k])).filter(x=>x!=null);
    if(!v.length)return '<td>—</td>';const share=v.reduce((a,b)=>a+b,0)/v.length;
    return `<td><span class="qe-bar" aria-hidden="true"><i style="width:${Math.round(100*share)}%"></i></span> ${Math.round(100*share)}%</td>`;}).join('')+'</tr>';}).join('')+'</table>';}
function qeProblem(it,groups){
 return groups.some(k=>qeRuns(it.arms?.[k]||{}).some(x=>qeMissing(x)||(it.refuse?!qeRefused(x):x.correct!==true||x.scope_match===false)));
}
function qeDetail(it,groups){
 const block=(title,sql,note)=>`<h4>${esc(title)}</h4>${sql?`<pre>${esc(sql)}</pre>`:''}${note?`<div class="muted">${esc(note)}</div>`:''}`;
 const table=d=>d?`<div class="scroll"><table><tr>${d.columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr>${d.rows.map(r=>`<tr>${(Array.isArray(r)?r:d.columns.map(c=>r[c])).map(v=>`<td>${esc(qeNum(v))}</td>`).join('')}</tr>`).join('')}</table></div>`:'';
 return (it.gold_rows?`<h4>${tx('qa.eval.reference')}</h4>${table(it.gold_rows)}`:'')
  +groups.map(k=>{const r=qeRuns(it.arms?.[k]||{})[0]||{};return block(qeName(k),r.sql,[r.err,r.strict?tx('qa.eval.identical'):''].filter(Boolean).join(' · '))+table(r.rows);}).join('');
}
let QE_DATA=null,QE_ONLY_PROBLEMS=false;
function qeRender(d){
 QE_DATA=d;
 const kpis=$('#qe_kpis'),body=$('#qe_body');
 kpis.textContent='';
 if(d?.error){body.textContent=tx('qa.eval.load_failed',{error:d.error});return;}
 if(!d||d.empty||!d.items?.length){body.textContent=tx('qa.eval.none');return;}
 const pct=v=>v==null?'—':(v*100).toFixed(1)+'%',pp=v=>(v>=0?'+':'')+(v*100).toFixed(1);
 const groups=QE_GROUPS.filter(k=>d.arms?.[k]||d.items.some(it=>it.arms?.[k])),repeats=d.repeats||1,n=d.items.length;
 // 只有服务端明确标为不可引用时才提示;旧记录没有这个字段,照旧显示。
 const unfit=d.summary?.healthy===false;
 const note=(d.incomplete?d.health?.note:unfit?d.summary.note:'')||'';
 kpis.style.gridTemplateColumns=`repeat(${Math.min(groups.length,4)||1},minmax(0,1fr))`;
 kpis.innerHTML=groups.map(k=>{
  const s=d.summary?.arms?.[k]||{},name=groups.length>1?`${tx('qa.eval.group_n',{k})} · ${qeName(k)}`:qeName(k);
  if(d.incomplete)return `<div class="kpi"><div class="l">${name}</div><div class="n">${tx('qa.eval.unscored')}</div><div class="l">${tx('qa.eval.run_unfinished')}</div></div>`;
  const all=d.items.map(it=>qeRuns(it.arms?.[k]||{}));
  const scoped=all.some(list=>list.some(x=>x.reference||x.scope_match!=null));
  // 服务端只在未执行次数很少时出分,且不把它们计入分母;这里按同样口径计算
  const notRun=all.reduce((v,list)=>v+list.filter(qeMissing).length,0);
  const runs=all.map(list=>list.filter(x=>!qeMissing(x))).filter(list=>list.length),scored=runs.length;
  // 先对每题的各次运行求平均，再按题求平均。不要用四舍五入后的题数计算比例。
  const match=runs.reduce((v,list)=>v+list.filter(x=>x.correct&&(!scoped||x.scope_match===true||qeRefused(x))).length/list.length,0);
  const score=!scored?'—':repeats===1?`${match}/${scored}`:pct(match/scored);
  const lines=[[tx('qa.eval.k_right'),s.accuracy],[tx('qa.eval.k_wrong'),s.wrong_rate],[tx('qa.eval.k_over'),s.over_refusal],
   ...(s.unanswerable?[[tx('qa.eval.k_hit'),s.refusal_hit]]:[]),[tx('qa.eval.k_ceiling'),s.ceiling]].filter(([,v])=>v!=null);
  return `<div class="kpi"><div class="l">${name}</div><div class="n${unfit?' qe-bad':''}">${score}</div><div class="l">${scoped?tx('qa.eval.score_scope'):tx('qa.eval.score_answer')}</div>
   ${lines.length?`<dl>${lines.map(([t,v])=>`<div><dt>${t}</dt><dd>${pct(v)}</dd></div>`).join('')}</dl>`:''}${notRun?`<div class="l">${tx('qa.eval.not_scored',{n:notRun})}</div>`:''}${unfit?`<b class="qe-bad">${tx('qa.eval.unfit')}</b>`:''}</div>`;
 }).join('');
 const named=ids=>tx('qa.eval.n_questions',{n:ids.length})+(ids.length?`（${ids.map(esc).join('、')}）`:'');
 const pairs=n<2||d.incomplete?[]:Object.entries(d.summary?.pairs||{});
 const changed=pairs.some(([,v])=>v.fixed&&v.broke);
 const pairText=pairs.map(([k,v])=>{const [x,y]=k.split('-');
  return `<div>${tx('qa.eval.pair',{x:esc(x),y:esc(y),d:pp(v.diff),lo:pp(v.lo),hi:pp(v.hi),n:esc(v.n)})}${v.fixed&&v.broke?` · ${tx('qa.eval.better')} ${named(v.fixed)} · ${tx('qa.eval.worse')} ${named(v.broke)}`:''}</div>`;}).join('');
 const used=[...new Set(Object.values(d.ledger?.models||{}))].join('、');
 const method=d.model==='offline'?tx('qa.eval.offline'):used.split('、').map(m=>m==='local-rules'?tx('qa.eval.local_model'):m).join('、')||d.model||tx('qa.eval.unrecorded');
 const shown=d.items.map((it,i)=>[it,i]).filter(([it])=>!QE_ONLY_PROBLEMS||qeProblem(it,groups));
 const old=d.set_now?.changed?`<div class="qe-old" role="status">${tx('qa.eval.old_set',{n,now:esc(d.set_now.n)})}</div>`:'';
 body.innerHTML=old+`<div class="qe-meta muted">${tx('qa.eval.meta',{n,model:esc(method),r:esc(repeats),ts:esc(d.ts||'')})}${d.dataset_type==='source_count_smoke'?' · '+tx('qa.eval.count_only'):''}</div>`
  +(d.incomplete?`<p role="status">${tx('qa.eval.unfinished_note')}</p>`:'')
  +(note?`<p role="status"><b>${esc(note)}</b></p>`:'')
  +(pairText?`<div class="qe-pairs"><b>${tx('qa.eval.pairs')}</b>${pairText}${changed?`<div class="muted">${tx('qa.eval.pairs_note')}</div>`:''}</div>`:'')
  +(d.incomplete?'':qeByType(d.items,groups))
  +`<label class="qe-filter"><input type="checkbox" ${QE_ONLY_PROBLEMS?'checked':''} onchange="qeOnly(this.checked)">${tx('qa.eval.only_problems')}</label>`
  +(shown.length?`<table class="qe-table"><tr><th>${tx('qa.eval.question')}</th><th>${tx('qa.eval.reference')}</th>${groups.map(k=>`<th>${groups.length>1?k+' ':''}${qeName(k)}</th>`).join('')}</tr>`
  +shown.map(([it,i])=>`<tr><td>${it.id==null?'':`<small class="muted">${esc(it.id)}</small> `}${esc(it.q)}<div><button type="button" class="qe-more" aria-expanded="false" aria-controls="qe_d${i}" onclick="qeToggle(${i},this)">${tx('qa.eval.detail')}</button></div></td>
   <td>${it.refuse?`${tx('qa.eval.should_refuse')}<div class="muted">${esc(it.why||'')}</div>`:it.gold_rows?tx('qa.eval.rows_n',{n:it.gold_rows.total}):`<span title="${esc(it.gold??'')}">${esc(qeNum(it.gold??'—'))}</span>`}</td>`
   +groups.map(k=>qeCell(it.arms?.[k]||{},it.refuse)).join('')+`</tr>`+`<tr id="qe_d${i}" class="qe-detail" hidden><td colspan="${groups.length+2}"></td></tr>`).join('')+'</table>'
   :`<div class="muted">${tx('qa.eval.no_problems')}</div>`)
  +`<div class="muted qe-meta">${tx('qa.eval.rules')}</div>`;
}
function qeOnly(on){QE_ONLY_PROBLEMS=on;qeRender(QE_DATA);}
function qeToggle(i,button){
 const row=document.getElementById('qe_d'+i),open=row.hidden,d=QE_DATA;
 if(open)row.firstElementChild.innerHTML=qeDetail(d.items[i],QE_GROUPS.filter(k=>d.items[i].arms?.[k]));
 row.hidden=!open;button.setAttribute('aria-expanded',String(open));
}

// ── 题集:随仓的示例题只读,自己添加的题可以删除 ──
let QE_SET=null,QE_SIDE=0;
async function qeSet(){
 const seq=++QE_SIDE,d=await J('/api/eval/set').catch(()=>({error:tx('qa.eval.unreadable')}));
 if(seq!==QE_SIDE)return;
 QE_SET=d;qeSetDraw();
}
function qeSetDraw(){
 const d=QE_SET,out=$('#qe_set');if(!d)return;
 if(d.error){out.innerHTML=`<div role="alert">${esc(d.error)}</div>`;return;}
 const items=d.items||[];
 $('#qe_set_n').textContent=tx('qa.eval.n_questions',{n:items.length});
 out.innerHTML=(d.origin==='tables'?`<p>${tx('qa.eval.set_tables')}</p>`:'')+`<table class="qe-table"><tr><th>${tx('qa.eval.question')}</th><th>${tx('qa.eval.type')}</th><th>${tx('qa.eval.reference')}</th><th></th></tr>`
  +items.map(it=>`<tr><td>${esc(it.q)}</td><td class="nowrap">${esc(qeType(it.type))}</td><td>${it.refuse?`${tx('qa.eval.should_refuse')}<div class="muted">${esc(it.why||'')}</div>`:it.gold_sql?`<code>${esc(it.gold_sql)}</code>`:esc(qeNum(it.gold??it.gold_str??'—'))}</td>
   <td>${it.own?`<button type="button" class="ghost" onclick="qeRemove(${jsAttr(it.id)})">${tx('qa.eval.remove')}</button>`:''}</td></tr>`).join('')+'</table>';
}
function qeRefuseToggle(){const on=$('#qe_add_refuse').checked;$('#qe_add_sql').hidden=on;$('#qe_add_why').hidden=!on;}
async function qeAdd(){
 const refuse=$('#qe_add_refuse').checked,body={q:$('#qe_add_q').value,...(refuse?{refuse,why:$('#qe_add_why').value}:{gold_sql:$('#qe_add_sql').value})};
 const d=await qePost('/api/eval/set',body);
 $('#qe_add_msg').textContent=d.error||'';
 if(d.error)return;
 for(const id of ['#qe_add_q','#qe_add_sql','#qe_add_why'])$(id).value='';
 toast(tx('qa.eval.added'),true);qeSet();
}
async function qeRemove(id){
 const d=await qePost('/api/eval/set/delete',{id});
 if(d.error)return toast(d.error,false);
 qeSet();
}
const qePost=(url,body)=>J(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(()=>({error:tx('qa.eval.save_failed')}));
// 问数页「加入评测」:用这次回答的第一条查询作参考 SQL,由使用者确认答案正确后再点
async function qeFromAnswer(button,q){
 const sql=(button.closest('.dq-card')?._d?.results||[])[0]?.sql;
 if(!sql)return toast(tx('qa.eval.no_answer_sql'),false);
 const d=await qePost('/api/eval/set',{q,gold_sql:sql});
 toast(d.error||tx('qa.eval.added'),!d.error);
}

// ── 历次成绩:题集或判分规则变过的两次不能直接比较,用题集编号标出 ──
let QE_RUNS=null,QE_HIST=0;
async function qeHistory(){
 const seq=++QE_HIST,d=await J('/api/eval/history').catch(()=>({error:tx('qa.eval.unreadable')}));
 if(seq!==QE_HIST)return;
 QE_RUNS=d;qeHistoryDraw();
}
function qeHistoryDraw(){
 const d=QE_RUNS,out=$('#qe_history');if(!d)return;
 if(d.error){out.innerHTML=`<div role="alert">${esc(d.error)}</div>`;return;}
 const runs=d.runs||[];
 if(!runs.length){out.innerHTML=`<div class="muted">${tx('qa.eval.history_none')}</div>`;return;}
 const groups=QE_GROUPS.filter(k=>runs.some(r=>r.arms?.[k])),pct=v=>v==null?'—':(v*100).toFixed(1)+'%';
 out.innerHTML=`<table class="qe-table"><tr><th>${tx('qa.eval.h_time')}</th><th>${tx('qa.eval.h_model')}</th><th>${tx('qa.eval.h_set')}</th>${groups.map(k=>`<th>${groups.length>1?k+' ':''}${qeName(k)}</th>`).join('')}</tr>`
  +runs.map(r=>`<tr><td>${esc(r.ts)}</td><td>${esc([...new Set(Object.values(r.models||{}))].join('、'))}</td><td>${tx('qa.eval.h_set_n',{n:esc(r.n),r:esc(r.repeats)})}<div class="muted">${esc((r.set||'').slice(0,8))}</div></td>
   ${groups.map(k=>`<td>${pct(r.arms?.[k]?.accuracy)}${r.healthy===false&&r.arms?.[k]?`<div class="qe-bad">${tx('qa.eval.unfit')}</div>`:''}</td>`).join('')}</tr>`).join('')+`</table><div class="muted qe-meta">${tx('qa.eval.history_note')}</div>`;
}
function qeTab(name){
 for(const k of ['results','set','history']){$('#qe_t_'+k).setAttribute('aria-selected',String(k===name));$('#qe_p_'+k).hidden=k!==name;}
}
function qeRefreshLang(){qeAttemptLabel();if(QE_DATA)qeRender(QE_DATA);qeSetDraw();qeHistoryDraw();qePoll();}
