/* 业务题同时报告题设判分和取数范围。旧记录没有参考查询时沿用题设判分。 */
let QE_TIMER=null;
// qeVersion 管页面装载与进度轮询;qeViewVersion 只管「未完成评测」视图的请求,两者互不作废。
let qeVersion=0,qeCheckVersion=0,qeViewVersion=0;
const QE_RETRY_DELAYS=[4000,8000,16000,30000];

async function qeCheck(){
 const version=++qeCheckVersion,out=$('#qe_coverage');
 out.hidden=false;
 out.textContent='正在核对每道题的参考表和字段…';
 $('#qe_check').disabled=true;
 const data=await J('/api/eval/coverage').catch(()=>({error:'无法核对参考表列，请稍后重试。'}));
 if(version!==qeCheckVersion)return;
 $('#qe_check').disabled=false;
 if(data.error||!data.n){out.textContent=data.error||'没有可检查的题目。';return;}
 const keys=['A','B','C'];
 const summary=keys.map(k=>'<b>'+k+' 组 '+esc(data.counts[k])+'/'+esc(data.n)+'</b>').join('');
 const rows=data.items.map(it=>'<tr><td>'+esc(it.q)+'</td>'+
  keys.map(k=>'<td>'+(it.covered[k]?'完整':'缺失')+'</td>').join('')+'</tr>').join('');
 out.innerHTML='<strong>当前参考表列覆盖情况</strong><div class="qe-counts">'+summary+'</div>'+
  '<div class="muted">按题核对检索结果，不调用模型，不计入问数成绩。</div>'+
  '<details><summary>逐题查看</summary><table><thead><tr><th>题目</th><th>A 组</th><th>B 组</th><th>C 组</th></tr></thead><tbody>'+rows+'</tbody></table></details>';
}
// 「查看未完成的评测」按钮的文字只由 dataset.open 决定,所有改动状态的地方都经这里刷新。
function qeAttemptLabel(){
 const button=$('#qe_attempt');
 button.textContent=button.dataset.open==='true'?'返回上次完整结果':'查看未完成的评测';
}
async function qeLoad(){
 ++qeCheckVersion;
 $('#qe_coverage').hidden=true;
 $('#qe_check').disabled=false;
 $('#qe_run').disabled=true;
 const version=++qeVersion;
 ++qeViewVersion;
 clearTimeout(QE_TIMER);
 $('#qe_attempt').dataset.open='';
 qeAttemptLabel();
 const data=await J('/api/eval/results').catch(()=>({error:'无法读取评测记录'}));
 if(version!==qeVersion)return;
 qeRender(data);
 qePoll(version);
}
async function qePoll(version=qeVersion, refresh=false, failures=0){
 clearTimeout(QE_TIMER);
 const st=await J('/api/eval/status').catch(()=>({error:'无法读取评测状态'}));
 if(version!==qeVersion)return;
 if(st.error){
  // 状态读不到时不知道是否仍在评测:按钮保持原样,隔一会儿自动重读(4→8→16→30 秒),恢复后照常更新。
  const wait=QE_RETRY_DELAYS[Math.min(failures,QE_RETRY_DELAYS.length-1)];
  $('#qe_status').textContent=`${st.error}，${wait/1000} 秒后自动重试。`;
  QE_TIMER=setTimeout(()=>qePoll(version,refresh,failures+1),wait);
  return;
 }
 $('#qe_run').disabled=!!st.running||st.ready===false;
 const toggle=$('#qe_attempt');
 toggle.hidden=!st.incomplete;
 if(!st.incomplete)toggle.dataset.open='';
 qeAttemptLabel();
 $('#qe_status').textContent=st.notice||(st.ready===false?'当前没有可用模型，请先在引擎设置中配置。':st.running
  ?`运行中 · ${st.done}/${st.total} · ${st.progress}`
  :st.progress==='完成'?'上轮开始时间　'+(st.started||''):st.progress||'');
 if(refresh&&!st.running){
  const data=await J('/api/eval/results').catch(()=>({error:'无法读取评测记录'}));
  if(version!==qeVersion)return;
  ++qeViewVersion;
  toggle.dataset.open='';
  qeAttemptLabel();
  qeRender(data);
 }
 if(st.running)QE_TIMER=setTimeout(()=>qePoll(version,true),4000);
}
async function qeAttempt(){
 const button=$('#qe_attempt');
 if(button.dataset.open==='true'){button.dataset.open='';return qeLoad();}
 // 查看未完成记录只换下方的表格,不能动 qeVersion:否则正在进行的进度轮询会被判为过期而停住。
 const page=qeVersion,view=++qeViewVersion;
 const data=await J('/api/eval/results?attempt=incomplete').catch(()=>({error:'无法读取评测记录'}));
 if(page!==qeVersion||view!==qeViewVersion)return;
 button.dataset.open='true';
 qeAttemptLabel();
 qeRender(data);
}
async function qeRun(){
 const model=$('#qe_model').value.trim();
 const repeats=+$('#qe_repeats').value||1;
 const version=++qeVersion;
 ++qeViewVersion;
 clearTimeout(QE_TIMER);
 $('#qe_run').disabled=true;
 $('#qe_attempt').hidden=true;
 $('#qe_attempt').dataset.open='';
 qeAttemptLabel();
 const data=await J('/api/eval/run',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(model?{model,repeats}:{repeats})}).catch(e=>({error:String(e)}));
 if(version!==qeVersion)return;
 if(data.error){
  toast(data.error,false);
  // 已有评测在跑:接着跟踪那一轮;其他错误(如模型标识不对)改正后可以直接重试
  if(data.job?.running)return qePoll(version,true);
  $('#qe_run').disabled=false;
  $('#qe_status').textContent=data.error;
  return;
 }
 toast('已开始评测，完成后更新结果。',true);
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
function qeRefuseCell(runs,missing){
 const n=runs.length,ok=runs.filter(qeRefused).length,wrong=runs.filter(x=>x.exec).length;
 const label=ok===n?'正确拒答':wrong?'缺少数据仍给出结果':'执行失败';
 const first=runs.find(x=>x.exec)||runs[0];
 const flags=[...(n>1?[`拒答 ${ok}/${n}`]:[]),...(missing?[`未执行 ${missing}/${n+missing}`]:[])];
 return `<td title="${esc(first.sql||first.err||'')}"><strong style="color:${ok===n?'#08735d':'#a44305'}">${label}</strong>
  <div>${esc(first.exec?String(first.value??'空'):first.err||'')}</div><small>${flags.join(' · ')}</small></td>`;
}
function qeCell(r,refuse){
 const all=qeRuns(r);
 const missing=all.filter(qeMissing);
 if(missing.length===all.length)return '<td><strong>未执行 '+missing.length+'/'+all.length+'</strong><div>'+esc(missing[0].err||'未生成 SQL')+'</div></td>';
 // 部分运行未执行:其余各次照常显示,未执行的次数单独注明(服务端同样不把它们计入分母)
 const runs=all.filter(x=>!qeMissing(x)), n=runs.length;
 if(refuse)return qeRefuseCell(runs,missing.length);
 const count=key=>runs.filter(x=>x[key]===true).length;
 const ok=count('correct');
 const scoped=runs.some(x=>x.reference||x.scope_match!=null);
 const mismatch=runs.some(x=>x.correct&&x.scope_match!==true&&scoped);
 const value=r.value!=null?String(r.value):r.err||'';
 const flags=[];
 if(r.coverage!=null)flags.push(r.coverage?'表列齐全':'缺少表列');
 if(n>1){
  flags.push(`答案相符 ${ok}/${n}`);
  if(scoped)flags.push(`范围一致 ${count('scope_match')}/${n}`);
  if(r.strict!=null)flags.push(`结果一致 ${count('strict')}/${n}`);
 }else{
  if(r.strict!=null&&!r.refused)flags.push(r.strict?'结果集一致':'结果集有差异');
  if(r.scope_match!=null)flags.push(r.scope_match?'范围一致':'取数范围有差异');
  if(!r.cite&&!r.refused)flags.push('未引用全部参考表');
 }
 if(missing.length)flags.push(`未执行 ${missing.length}/${all.length}`);
 const label=mismatch?'范围待核对':ok===n?'符合题设':ok?'部分符合':r.gate_block?'已拦截':r.refused?'拒答':'不符合题设';
 const detail=n>1?'':`<div>${esc(value)}</div>`;
 return `<td title="${esc(r.sql||r.err||'')}"><strong style="color:${!mismatch&&ok===n?'#08735d':'#a44305'}">${label}</strong>
  ${detail}<small>${flags.join(' · ')}</small></td>`;
}
function qeRender(d){
 const kpis=$('#qe_kpis'),body=$('#qe_body');
 kpis.textContent='';
 if(d?.error){body.textContent='加载失败，请刷新重试。'+d.error;return;}
 if(!d||d.empty||!d.items?.length){
  body.textContent=appSourceId()!=='demo'?'当前数据源仅支持简单的计数测试。':'尚未运行评测。点击“开始评测”后可查看逐题结果。';
  return;
 }
 const n=d.items.length;
 const pct=v=>v==null?'—':(v*100).toFixed(1)+'%';
 const pp=v=>(v>=0?'+':'')+(v*100).toFixed(1);
 const groups={A:'表结构',B:'图谱增强',C:'本体约束'};
 const repeats=d.repeats||1;
 // 只有服务端明确标为不可引用时才提示;旧记录没有这个字段,照旧显示。
 const unfit=d.summary?.healthy===false;
 const note=(d.incomplete?d.health?.note:unfit?d.summary.note:'')||'';
 kpis.innerHTML=Object.entries(groups).map(([k,title])=>{
  const a=d.arms?.[k]||{},s=d.summary?.arms?.[k]||{};
  const all=d.items.map(it=>qeRuns(it.arms?.[k]||{}));
  const scoped=all.some(list=>list.some(x=>x.reference||x.scope_match!=null));
  if(d.incomplete)
   return '<div class="kpi"><div class="n">未计分</div><div class="l">'+k+' 组 · '+title+'<br>本轮评测未完成</div></div>';
  // 服务端只在未执行次数很少时出分,且不把它们计入分母;这里按同样口径计算
  const notRun=all.reduce((v,list)=>v+list.filter(qeMissing).length,0);
  const runs=all.map(list=>list.filter(x=>!qeMissing(x))).filter(list=>list.length);
  const scoredN=runs.length;
  // 先对每题的各次运行求平均，再按题求平均。不要用四舍五入后的题数计算比例。
  const match=runs.reduce((v,list)=>v+list.filter(x=>x.correct&&(!scoped||x.scope_match===true||qeRefused(x))).length/list.length,0);
  const score=!scoredN?'—':repeats===1?`${match}/${scoredN}`:pct(match/scoredN);
  return `<div class="kpi"><div class="n" style="color:${unfit?'#a44305':'#1d5286'}">${score}</div>
   <div class="l">${k} 组 · ${title} · ${scoped?'答案与取数范围均相符':'符合题设'}<br>
   符合题设 ${pct(s.accuracy)} · 结果集一致 ${pct(s.strict)}<br>
   参考表列覆盖率 ${pct(s.ceiling)} · 覆盖时答对 ${pct(s.accuracy_given_ceiling)}<br>
   允许增加列时一致 ${pct(s.columns)}${s.wrong_rate==null?'':`<br>答错 ${pct(s.wrong_rate)} · 能答却拒答 ${pct(s.over_refusal)}${s.unanswerable?` · 应拒答时拒答 ${pct(s.refusal_hit)}`:''}`}${k==='C'&&a.gate_block?` · 约束拦截 ${esc(a.gate_block)}`:''}${notRun?`<br>${notRun} 次未生成 SQL，不计分`:''}${unfit?'<br><b>本次结果不可引用</b>':''}</div></div>`;
 }).join('');
 const named=ids=>ids.length+' 题'+(ids.length?'（'+ids.map(esc).join('、')+'）':'');
 const changes=v=>v.fixed&&v.broke?` · 变好 ${named(v.fixed)} · 变坏 ${named(v.broke)}`:'';
 const compared=Object.values(d.summary?.pairs||{}).some(v=>v.fixed&&v.broke);
 const pairs=n<2||d.incomplete?'':Object.entries(d.summary?.pairs||{}).map(([k,v])=>`<div>${esc(k.replace('-',' 对 '))}　${pp(v.diff)} 个百分点 [${pp(v.lo)}, ${pp(v.hi)}]（${esc(v.n)} 题）${changes(v)}</div>`).join('');
 const method=d.model==='offline'?'固定 SQL 测试（未调用模型）':d.model||'未记录';
 body.innerHTML=`<div class="muted" style="font-size:13px;margin-bottom:6px">题集　${d.dataset_type==='source_count_smoke'?'当前库简单计数检查':'业务参考题集'} · 运行方式　${esc(method)} · 每题 ${esc(repeats)} 次 · ${esc(d.ts||'')}</div>`
  +(d.incomplete?'<p role="status">本轮评测未完成，仅列出逐题记录，不计入成绩。</p>':'')
  +(note?`<p role="status"><b>${esc(note)}</b></p>`:'')
  +(pairs?`<div style="font-size:13px;margin-bottom:6px"><b>题设正确率之差（按题配对的 95% 置信区间）</b>${pairs}${compared?'<div class="muted">变好、变坏按题判断：重复运行中过半数符合题设，才算这道题答对。</div>':''}</div>`:'')
  +'<div class="muted" style="font-size:13px;margin-bottom:8px">答案按题设的数值容差或文本规则判断。取数范围按参考查询的结构核对，等价写法也可能提示差异。</div>'
  +'<table style="table-layout:fixed"><tr><th>题目</th><th>参考答案</th><th>A 表结构</th><th>B 图谱增强</th><th>C 本体约束</th></tr>'
  +d.items.map(it=>`<tr><td>${it.id==null?'':`<small class="muted">${esc(it.id)}</small> `}${esc(it.q)}</td><td>${it.refuse?`应拒答<div class="muted">${esc(it.why||'')}</div>`:`<code>${esc(String(it.gold??'—'))}</code>`}</td>`+
   Object.keys(groups).map(k=>qeCell(it.arms?.[k]||{},it.refuse)).join('')+'</tr>').join('')+'</table>';
}
