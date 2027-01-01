/* 问数质量:近期回答情况、没答成的原因、本体里没有的说法(DR-242)。只显示汇总,不显示问题原文。 */
const QH_STATE_COLOR={answered:'#15803d',partial:'#b45309',unanswered:'#b91c1c',awaiting_choice:'#4A5FF3',unconfirmed:'#7c3aed',error:'#5b6676',aborted:'#a3acb9',unrecorded:'#d5dae2'};
let QH_REQUEST=0,QH_TERMS=null;
const qhState=s=>({answered:tx('qa.state.answered'),partial:tx('qa.state.partial'),unanswered:tx('qa.state.unanswered'),
 awaiting_choice:tx('qa.state.awaiting_choice'),unconfirmed:tx('qa.state.unconfirmed'),error:tx('qa.health.error'),
 aborted:tx('qa.health.aborted'),unrecorded:tx('qa.health.unrecorded')}[s]||s);
const qhReason=r=>({tenant_scope:tx('qa.health.why.tenant_scope'),group_scope:tx('qa.health.why.group_scope'),
 soft_delete:tx('qa.health.why.soft_delete'),join_not_verified:tx('qa.health.why.join_not_verified'),
 unknown_table:tx('qa.health.why.unknown_table'),out_of_scope:tx('qa.health.why.out_of_scope'),
 fanout:tx('qa.health.why.fanout'),no_result:tx('qa.health.why.no_result'),other:tx('qa.health.why.other')}[r]||r);
const qhShare=(n,total)=>total?Math.round(100*n/total)+'%':'-';

async function qhLoad(){
 const request=++QH_REQUEST,days=$('#qh_days').value;
 const [data,terms]=await Promise.all(['/api/qa/health?days='+days,'/api/qa/terms'].map(url=>J(url).catch(()=>({error:tx('qa.health.failed')}))));
 if(request!==QH_REQUEST)return;
 qhRender(data);
 QH_TERMS=terms;
 qhTerms();
}
function qhRender(d){
 const note=$('#qh_note'),chart=$('#qh_chart');
 const old=typeof echarts!=='undefined'&&echarts.getInstanceByDom(chart);if(old)old.dispose();
 $('#qh_kpis').innerHTML=$('#qh_reasons').innerHTML='';chart.hidden=true;$('#qh_reasons').hidden=!d.total;
 if(d.error){note.textContent=d.error;return;}
 if(!d.total){note.textContent=tx('qa.health.empty');return;}
 const s=d.states,known=d.total-s.unrecorded-s.aborted;
 note.textContent=tx('qa.health.note',{total:d.total,cached:d.cached,partial:d.partial_data})+(s.unrecorded?tx('qa.health.note_old',{n:s.unrecorded}):'');
 $('#qh_kpis').innerHTML=[[tx('qa.state.answered'),qhShare(s.answered,known),s.answered+' / '+known],
  [tx('qa.health.not_answered'),qhShare(s.unanswered+s.partial,known),(s.unanswered+s.partial)+' / '+known],
  [tx('qa.state.awaiting_choice'),qhShare(s.awaiting_choice,known),s.awaiting_choice+' / '+known],
  [tx('qa.health.seconds'),d.seconds.p50??'-',tx('qa.health.p95',{n:d.seconds.p95??'-'})],
  [tx('qa.health.feedback'),d.feedback.needs_work,tx('qa.health.feedback_note',{useful:d.feedback.useful,open:d.feedback.open})]]
  .map(([l,n,sub])=>`<div class="kpi"><div class="n">${esc(n)}</div><div class="l">${esc(l)}<br>${esc(sub)}</div></div>`).join('');
 chart.hidden=false;
 mk(chart,{grid:{left:40,right:16,top:36,bottom:28},tooltip:{trigger:'axis'},legend:{top:0},
  xAxis:{type:'category',data:d.days.map(x=>x.date.slice(5))},yAxis:{type:'value',minInterval:1},
  series:Object.keys(QH_STATE_COLOR).filter(k=>s[k]).map(k=>({name:qhState(k),type:'bar',stack:'all',barMaxWidth:28,data:d.days.map(x=>x[k]),itemStyle:{color:QH_STATE_COLOR[k]}}))});
 $('#qh_reasons').innerHTML=`<h4>${tx('qa.health.reasons')}</h4>`+(d.reasons.length
  ?`<table><thead><tr><th>${tx('qa.health.reason')}</th><th>${tx('qa.health.times')}</th></tr></thead><tbody>`+
   d.reasons.map(r=>`<tr><td>${esc(qhReason(r.reason))}</td><td>${esc(r.n)}</td></tr>`).join('')+'</tbody></table>'
  :`<div class="muted">${tx('qa.health.no_reasons')}</div>`);
}
function qhTerms(){
 const out=$('#qh_terms'),d=QH_TERMS;if(!d)return;
 const head=`<h4>${tx('qa.health.terms')}</h4><div class="muted">${tx('qa.health.terms_note',{n:d.min_times||2})}</div>`;
 if(d.error){out.innerHTML=head+`<div class="muted" role="alert">${esc(d.error)}</div>`;return;}
 if(!d.terms.length){out.innerHTML=head+`<div class="muted">${tx('qa.health.terms_empty')}</div>`;return;}
 const options=g=>`<option value="">${esc(tx('qa.health.choose'))}</option>`+(d.graphs[g]?.objects||[]).map(o=>`<option value="${esc(o.id)}">${esc(o.name)}</option>`).join('');
 out.innerHTML=head+`<div class="row gap-8 items-center my-8"><label for="qh_who">${tx('qa.health.who')}</label>
  <input id="qh_who" value="${esc(rvWho())}" placeholder="${esc(tx('qa.health.who_hint'))}" style="width:180px"></div>
  <table><thead><tr><th>${tx('qa.health.term')}</th><th>${tx('qa.health.times')}</th><th>${tx('qa.health.last')}</th><th>${tx('qa.health.graph')}</th><th>${tx('qa.health.means')}</th><th></th></tr></thead><tbody>`+
  d.terms.map((t,i)=>`<tr><td><b>${esc(t.term)}</b></td><td>${esc(t.n)}</td><td>${esc(t.last)}</td><td>${esc(d.graphs[t.graph]?.name||t.graph)}</td>
   <td><select id="qh_obj_${i}" aria-label="${esc(tx('qa.health.means'))}">${options(t.graph)}</select></td>
   <td><button type="button" onclick="qhAlias(${i})">${tx('qa.health.add')}</button> <button type="button" class="ghost" onclick="qhIgnore(${i})">${tx('qa.health.ignore')}</button></td></tr>`).join('')+'</tbody></table>';
}
const qhPost=(url,body)=>J(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(()=>({error:tx('qa.health.failed')}));
async function qhAlias(i){
 const t=QH_TERMS.terms[i],target=$('#qh_obj_'+i).value,reviewer=$('#qh_who').value.trim();
 if(!target)return toast(tx('qa.health.need_object'),false);
 if(!reviewer)return toast(tx('qa.health.need_who'),false);
 try{localStorage.setItem('rv_reviewer',reviewer);}catch(_){}
 const r=await qhPost('/api/ont/apply',{graph:t.graph,reviewer,source:'review',op:{op:'add_alias',target:'obj:'+target,params:{alias:t.term},reason:tx('qa.health.alias_reason',{n:t.n})}});
 if(r.error)return toast(r.error,false);
 toast(tx('qa.health.added',{term:t.term}),true);qhLoad();
}
async function qhIgnore(i){
 const t=QH_TERMS.terms[i],r=await qhPost('/api/qa/terms/ignore',{term:t.term,graph:t.graph});
 if(r.error)return toast(r.error,false);
 qhLoad();
}
