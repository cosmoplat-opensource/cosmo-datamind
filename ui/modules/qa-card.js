/* 问数结果卡片:表格、图表、保存和反馈。 */
function dqMD(t){return esc(t||'').replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/`([^`]+)`/g,'<code>$1</code>');}
function dqColumn(name){
 return String(name).replace(/_pct$/,tx('qa.unit.pct')).replace(/_万元?$/,tx('qa.unit.wan')).replace(/_亿元$/,tx('qa.unit.yi')).replace(/_元$/,tx('qa.unit.yuan')).replace(/_(CNY|USD|EUR|GBP|JPY)$/," ($1)");
}
function dqTable(data,showAll=false){const cols=data.columns||[];const all=data.rows||[];
 // 保留查询顺序。超过 12 行时只预览首尾各 5 行。
 const rows=showAll||all.length<=12?all.map(r=>({r})):[...all.slice(0,5).map(r=>({r})),{gap:all.length-10},...all.slice(-5).map(r=>({r}))];
 return `<div class="dq-prev"><table><tr>${cols.map(c=>`<th>${esc(dqColumn(c))}</th>`).join('')}</tr>`+
  rows.map(x=>x.gap?`<tr><td colspan="${cols.length}" class="muted ta-center">${tx('qa.card.gap',{n:x.gap})}</td></tr>`:`<tr>${cols.map(c=>`<td>${cell(x.r[c])}</td>`).join('')}</tr>`).join('')+`</table></div>`;}
function dqChart(el,r){if(!r||!dqData(r).rows.length)return;r={...r,data:dqData(r)};const ch=r.chart||{};const x=ch.x||r.data.columns[0];const ys=(ch.y&&ch.y.length?ch.y:r.data.columns.slice(1));r={...r,chart:ch};
 if((r.chart.type||'line')==='pie'){mk(el,{tooltip:{},series:[{type:'pie',radius:['35%','65%'],data:r.data.rows.map(row=>({name:String(row[x]),value:row[ys[0]]})),label:{color:'#334155'}}]});}
 else if(ys.some(y=>/_pct$/.test(y))&&ys.some(y=>/_元$|_万元?$|_(CNY|USD|EUR|GBP|JPY)$/.test(y))){
  const cs=chartSeries(r.data,ch);
  const code=(ys.map(y=>/_(CNY|USD|EUR|GBP|JPY)$/.exec(y)).find(Boolean)||[])[1],moneyUnit=code||(ys.some(y=>/_万元?$/.test(y))?'万元':'元');
  const axis={type:"value",...AX,nameTextStyle:{color:"#475569",fontSize:13}};
  const compact=cs.cats.length<=5;
  mk(el,{baseOption:{animation:false,grid:{top:70,left:14,right:16,bottom:12,containLabel:true},
   legend:{type:'scroll',textStyle:{color:"#425570",fontSize:13}},tooltip:{trigger:"axis",confine:true},
   xAxis:{type:"category",data:cs.cats,...AX,axisLabel:{...AX.axisLabel,hideOverlap:true}},
   yAxis:[{...axis,name:tx('qa.card.amount')+(code?' ('+code+')':(moneyUnit==='万元'?tx('qa.unit.wan'):tx('qa.unit.yuan'))),nameTextStyle:{...axis.nameTextStyle,align:'left'}},
          {...axis,name:dqColumn(ys.find(y=>/_pct$/.test(y))),nameTextStyle:{...axis.nameTextStyle,align:'right'},splitLine:{show:false}}],
   series:cs.series.map(z=>{const rate=/_pct$/.test(z.name);
    return {...z,name:dqColumn(z.name),type:rate?"line":"bar",yAxisIndex:rate?1:0,
     itemStyle:{color:rate?"#b9500d":"#2362aa"},symbolSize:9,connectNulls:false};})},
   media:[{query:{maxWidth:470},option:{
    grid:{left:5,right:8,top:87,bottom:10},
    legend:{orient:'vertical',left:'center',top:0,itemGap:6,textStyle:{fontSize:12}},
    yAxis:[{nameTextStyle:{align:'center',fontSize:12}},{nameTextStyle:{align:'right',fontSize:12}}],
    xAxis:{axisLabel:compact?{interval:0,rotate:60,hideOverlap:false,fontSize:12}:{hideOverlap:true}}
   }},{option:{
    legend:{orient:'horizontal',left:'center',itemGap:10,textStyle:{fontSize:13}},
    grid:{left:14,right:16,top:70,bottom:12},
    yAxis:[{nameTextStyle:{align:'left',fontSize:13}},{nameTextStyle:{align:'right',fontSize:13}}],
    xAxis:{axisLabel:{interval:'auto',rotate:0,hideOverlap:true}}
   }}]});}
 else if(ys.length===1&&/_pct$/.test(ys[0])){
  const cs=chartSeries(r.data,ch);
  const labels=cs.series.length===1 && cs.cats.length<=Math.floor(el.clientWidth/100);
  mk(el,{animation:false,grid:{top:62,left:12,right:16,bottom:10,containLabel:true},
   legend:{type:'scroll',textStyle:{color:'#334155',fontSize:14}},tooltip:{trigger:'axis',confine:true,valueFormatter:v=>v==null?tx('qa.card.no_value'):v+'%'},
   xAxis:{type:'category',data:cs.cats,...AX,axisLabel:{...AX.axisLabel,fontSize:13,hideOverlap:true}},
   yAxis:{type:'value',...AX,axisLabel:{...AX.axisLabel,fontSize:13,formatter:'{value}%'}},
   series:cs.series.map(z=>({...z,name:dqColumn(z.name),type:ch.type==='bar'?'bar':'line',
    symbolSize:8,connectNulls:false,labelLayout:{hideOverlap:true},
    data:z.data.map((value,i)=>labels&&ch.type!=='bar'&&value!=null&&value>0&&z.data[i+1]>0&&z.data[i-1]-value>Math.abs(value-z.data[i+1])?
     {value,label:{position:'bottom'}}:value),
    label:{show:labels,position:'top',fontSize:14,color:'#1e3a67',backgroundColor:'#fff',padding:[2,3],
     formatter:p=>typeof p.value==='number'?p.value.toFixed(2)+'%':''}}))});}
 else{
  const cs=chartSeries(r.data,ch);
  mk(el,{grid:{top:36,left:12,right:18,bottom:12,containLabel:true},legend:{type:'scroll',textStyle:{color:'#475569',fontSize:13}},
   tooltip:{trigger:'axis',confine:true},xAxis:{type:'category',data:cs.cats,...AX,axisLabel:{...AX.axisLabel,hideOverlap:true}},
   yAxis:{type:'value',...AX},series:cs.series.map(z=>({...z,name:dqColumn(z.name),type:ch.type||'line',connectNulls:false}))});}}
function dqRenderCard(card,q,d,origin='live'){const uid=DQ_UID++;const steps=d.steps||[];const nres=(d.results||[]).length;
 if(d.anchor)d.anchor=dqAnchorWithResults(d.anchor,d.results); // 旧记录只沿用已保存的读表清单
 const coverage=d.answer_status;
 const stateLabel=Object.fromEntries(['answered','partial','unanswered','unconfirmed','awaiting_choice'].map(k=>[k,tx('qa.state.'+k)]));
 let html='';
 if(coverage){
  const label=coverage.basis==='plan'&&coverage.state==='answered'?tx('qa.state.executed'):(stateLabel[coverage.state]||tx('qa.state.pending'));
  const parts=[`<b>${esc(label)}</b>`];
  if(coverage.requested?.length)parts.push(tx(coverage.basis==='plan'?'qa.cov.plan':'qa.cov.requested')+esc(coverage.requested.join(tx('qa.bar.sep'))));
  if(coverage.computed?.length)parts.push(tx('qa.cov.computed')+esc(coverage.computed.join(tx('qa.bar.sep'))));
  if(coverage.reason&&!d.narrative?.includes(coverage.reason))parts.push(esc(coverage.reason));
  html=`<div class="step">${parts.join(' · ')}</div>`;
 }
 html+=`<div class="dq-tags"><span class="dq-t def">${d.note?.includes('内置模板')?tx('qa.card.template'):'demo-deep-qa'}</span>
   <span class="dq-t ${origin==='history'?'warn':'idx'}">${tx(origin==='history'?'qa.card.replay':'qa.card.live')}</span>
   <span class="dq-t idx">${dqStepSummary(steps)}</span>
   ${d.cached?`<span class="dq-t ok">${tx('qa.card.cached')}</span>`:''}${d.degraded?`<span class="dq-t warn" title="${tx('qa.card.fallback_title')}">${tx('qa.card.fallback')}</span>`:''}
   ${nres?`<span class="dq-t ok">${tx('qa.card.results',{n:nres})}</span>`:''}</div>`;
 html+=`<details class="dq-exec"${nres||coverage?.reason?'':' open'}><summary>${tx('qa.run.exec_log_n',{n:steps.length})}</summary><div class="dq-log">`+steps.map(dqStepHTML).join('')+`</div></details>`;
 if(d.narrative)html+=`<div class="dq-insight">${dqMD(d.narrative)}</div>`;
 if(d.evidence_card && window.renderEvidenceCard){
  (window.EVC_HOSTS=window.EVC_HOSTS||{}).dq=dqAskEg;
  // 摘要与依据卡的结论相同时，只显示一次，保留原始记录供历史对话使用。
  const repeated=d.evidence_card.conclusion && d.narrative?.includes(d.evidence_card.conclusion);
  html+=repeated
   ? renderEvidenceCard({...d.evidence_card,conclusion:''},'dq')
   : renderEvidenceCard(d.evidence_card,'dq');
 }
 if(d.anchor)html+=dqAnchorHTML(d.anchor);        // DR-032 本体锚定可视化(含 SQL 实际命中)
 if((d.metric_cards||[]).length)   // A3 计算规则卡：命中指标的计算规则与出处，随答案可见
  html+=`<div style="display:flex;flex-wrap:wrap;gap:8px;margin:8px 0">`+d.metric_cards.map(m=>
   `<div style="border:1px solid #E5E9F2;border-left:3px solid #4A5FF3;border-radius:6px;padding:8px 12px;font-size:12px;background:#FAFBFF;max-width:min(340px,100%);min-width:0;overflow-wrap:anywhere">
    <b>${esc(m.name)}</b> <span class="tag" style="font-size:12px;background:#EEF2FF;color:#4A5FF3">${esc(dqLayer(m.layer))}</span>${m.status?mstTag(m.status,dqMetricStatus(m.status)):''}
    ${m.caliber?`<div class="mt-3">${tx('qa.anc.rule')}<code class="fs-12">${esc(m.caliber)}</code></div>`:''}
    ${m.desc?`<div class="muted mt-3">${tx('qa.anc.desc')}${esc(m.desc)}</div>`:''}
    ${m.status==='candidate'?`<div class="muted" style="margin-top:3px;color:var(--warn)">${tx('qa.anc.rule_unverified')}</div>`:''}
    <div class="muted mt-3">${tx('qa.anc.source')}${m.table?`<code>${esc(dqMetricSource(m))}</code>`:tx('qa.anc.derived_source')}${m.unit?`${tx('qa.anc.unit')}${esc(m.unit)}`:''}
     <a href="#" onclick="event.preventDefault();document.querySelector('[data-p=metrics]').click()" class="fs-12">${tx('qa.anc.lineage')}</a></div></div>`).join('')+`</div>`;
 (d.results||[]).forEach((r,i)=>{const data=dqData(r),cols=data.columns,rows=data.rows;
  html+=`<div class="dq-res"><h4>${esc(r.title)}</h4>${cols.length>1?`<div class="chart" id="dqc_${uid}_${i}"></div>`:''}${atBar(r,uid,i)}
   <div class="dq-overview"><div class="ov-hd">${tx('qa.card.overview')}</div>
    <div class="ov-row"><span class="ov-l">${tx('qa.card.rows')}</span>${esc(dqRowSummary(data))}</div>
    <div class="ov-row"><span class="ov-l">${tx('qa.card.cols')}</span>${cols.length}</div>
    <div class="ov-row"><span class="ov-l">${tx('qa.card.colnames')}</span>${cols.map(c=>esc(dqColumn(c))).join(tx('qa.bar.sep'))||'-'}</div></div>
   <details ${cols.length===1?'open':''}><summary class="muted">${tx('qa.card.preview')}${rows.length>12&&(cols.length!==1||rows.length>50)?tx('qa.card.preview_ends'):''}</summary>${dqTable(data,cols.length===1&&rows.length<=50)}</details>
   ${govCheckSummary(r)}<details><summary class="muted">${tx('qa.card.view_sql')}</summary>${dqCopySqlButton(i)}<pre>${esc(r.sql)}</pre></details>${dqCsvButton(data,i)}</div>`;});
 html+=`<div class="at-next" id="dqnext_${uid}"></div><div id="dqact_${uid}" class="mt-8"></div>`;
 html+=`<div class="dq-foot"><span>${tx(d.cached?'qa.card.hit_cache':'qa.card.local')}</span>
   ${d.elapsed!=null?`<span>${tx('qa.card.elapsed',{s:d.elapsed})}</span>`:''}${d.session?`<span>${tx('qa.card.session',{id:esc(d.session)})}</span>`:''}
   <span class="grow"></span>
   ${nres?`<a href="#" onclick="dqSaveSkill(this,${esc(JSON.stringify(q))});return false">${tx('qa.card.save_skill')}</a><a href="#" onclick="qeFromAnswer(this,${esc(JSON.stringify(q))});return false">${tx('qa.eval.from_answer')}</a>`:''}
   <span class="dq-react"><button type="button" title="${tx('qa.card.copy_title')}" onclick="dqCopyInsight(this)">${tx('qa.card.copy')}</button><span title="${tx('qa.card.useful_title')}" onclick="dqFb(this,${jsAttr(q)},'useful','chat')">${tx('qa.card.useful')}</span><span title="${tx('qa.card.needs_work')}" onclick="dqFb(this,${jsAttr(q)},'needs_work','chat')">${tx('qa.card.needs_work')}</span></span></div>`;
 card.innerHTML=html;card._d=d;aoAttach(card,d.results);atFollow(card.querySelector('#dqnext_'+uid),d,q);
 (d.results||[]).forEach((r,i)=>{const el=card.querySelector('#dqc_'+uid+'_'+i);if(el)dqChart(el,r);});
 // DR-020 问数→动作：若答案使用的表关联动作类型，则提供发起入口。
 (async()=>{try{await acTypes();const tset=new Set();
  (d.results||[]).forEach(r=>{(String(r.sql||'').match(/(?:from|join)\s+([A-Za-z_][A-Za-z0-9_]*)/gi)||[])
   .forEach(m=>tset.add(m.split(/\s+/).pop().toLowerCase()));});
  const rel=(AC_TYPES||[]).filter(t=>t.enabled!==false&&t.object_table&&tset.has(t.object_table.toLowerCase()));
  const el=card.querySelector('#dqact_'+uid);
  if(el&&rel.length)el.innerHTML='<span class="muted fs-12">'+tx('qa.anc.actions')+'</span> '
   +rel.slice(0,4).map(t=>`<button class="ghost" style="font-size:12px;padding:2px 10px" onclick="acOpen(${jsAttr(t.id)})">${esc(t.cn)}${t.risk==='high'?tx('qa.anc.approval'):''}</button>`).join(' ');
 }catch(_){}})();}
function dqCopyInsight(el){const t=el.closest('.dq-card').querySelector('.dq-insight');return t?copyText(t.innerText,tx('qa.card.copy_what')):toast(tx('qa.card.copy_none'),false);}
async function dqSaveSkill(a,q){const card=a.closest('.dq-card');const d=card&&card._d;if(!d||!(d.results||[]).length){toast(tx('qa.card.skill_none'),false);return;}
 a.textContent=tx('qa.card.skill_saving');try{const r=await J('/api/chat/save_skill',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,results:d.results})});
  a.textContent=r.ok?tx('qa.card.skill_saved',{n:r.count}):tx('qa.card.skill_failed');}catch(e){a.textContent=tx('qa.card.skill_failed');}}
// ── 反馈落库：有用直接上报；待改进附意见 → 评审页的问数反馈待处理列表──
// DR-137 反馈时带上所用的本体和答案的数据,之后可按当前本体回放比对
function dqFbAnswer(el){const d=(el.closest('.dq-card')||{})._d||{};
 const graphs=(d.answer_record||{}).graphs||(d.anchor||{}).graphs||[];
 const results=(d.results||[]).slice(0,8).map(r=>({title:r.title,sql:r.sql,data:{columns:(r.data||{}).columns||[],rows:(r.data||{}).rows||[]}}));
 return {graphs,results};}
async function dqFb(el,q,verdict,mode){const on=!el.classList.contains('on');
 el.classList.toggle('on');const sib=verdict==='useful'?el.nextElementSibling:el.previousElementSibling;if(sib)sib.classList.remove('on');
 if(!on)return;
 if(verdict==='needs_work'){const card=el.closest('.dq-card');let box=card.querySelector('.dq-fbbox');
  if(!box){box=document.createElement('div');box.className='dq-fbbox';box.style.cssText='margin-top:8px;display:flex;gap:6px;align-items:center';
   box.innerHTML=`<input placeholder="${tx('qa.fb.placeholder')}" aria-label="${tx('qa.fb.placeholder')}" class="grow"><button class="ghost">${tx('qa.fb.send')}</button>`;
   card.appendChild(box);
   box.querySelector('button').onclick=async()=>{const c=box.querySelector('input').value.trim();
    const r=await J('/api/chat/feedback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,verdict:'needs_work',comment:c,mode:mode||'chat',...dqFbAnswer(el)})}).catch(e=>({error:''+e}));
    if(r.error){toast(r.error,false);return;}
    box.innerHTML=`<span class="muted fs-12">${tx('qa.fb.sent')}</span>`;toast(tx('qa.fb.sent'),true);};}
  return;}
 const r=await J('/api/chat/feedback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,verdict:'useful',mode:mode||'chat',...dqFbAnswer(el)})}).catch(e=>({error:''+e}));
 if(r.error){toast(r.error,false);return;}toast(tx('qa.fb.useful'),true);}
