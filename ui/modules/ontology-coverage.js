/* 元数据覆盖页(DR-256 从主页面移出)。 */
async function ontQualityLoad(){const gs=await graphList('ontquality',ontQualityLoad);if(!gs)return;const cur=$('#oq_sel').value;
 $('#oq_sel').innerHTML=graphOptions(gs,g=>g.name);if(cur&&gs.some(g=>g.id===cur))$('#oq_sel').value=cur;
 $('#oq_sel').onchange=ontQualityRender;ontQualityRender();}
// DR-187: only the latest read for the selected graph may update coverage.
let OQ_REQUEST=0;
async function ontQualityRender(){
 const select=$('#oq_sel'), k=select.value, request=++OQ_REQUEST, kpis=$('#oq_kpis');
 $('#oq_sem')?.remove();
 for(const id of ['#oq_bfo','#oq_mat','#oq_gaps','#oq_rel_gaps'])$(id).replaceChildren();
 kpis.innerHTML=k?'<div class="muted" role="status">'+tx('cover.reading')+'</div>':'';
 if(!k)return;
 const d=await J('/api/ont/completeness/'+encodeURIComponent(k),{timeoutMs:30000});
 if(request!==OQ_REQUEST||select.value!==k)return;
 if(!d||d.error){kpis.innerHTML='<div class="muted" role="alert">'+tx('cover.failed')+'</div>';return;}
 const o=d.objects,r=d.relations,sc=d.score,scol=sc>=70?'#15803d':sc>=40?'#b45309':'#b91c1c';
 kpis.innerHTML=[[tx('cover.score'),sc+'%',scol],[tx('cover.definition'),o.withDefinition+'/'+o.total,'#4A5FF3'],[tx('cover.counter'),o.withCounterExample+'/'+o.total,'#4A5FF3'],[tx('cover.maturity'),o.withMaturity+'/'+o.total,'#4A5FF3'],[tx('cover.mapped'),r.grounded+'/'+r.total,'#4A5FF3']].map(([l,n,c])=>`<div class="kpi"><div class="n" style="color:${c}">${esc(''+n)}</div><div class="l">${esc(l)}</div></div>`).join('');
 const bar=(obj)=>{const ent=Object.entries(obj||{});const tot=ent.reduce((a,b)=>a+b[1],0)||1;return ent.sort((a,b)=>b[1]-a[1]).map(([kk,v])=>`<div class="step"><b>${esc(kk)}</b> ${v} <span class="muted">(${Math.round(100*v/tot)}%)</span><div style="height:6px;background:#eef2ff;border-radius:3px;margin-top:3px"><div style="height:6px;width:${Math.round(100*v/tot)}%;background:#4A5FF3;border-radius:3px"></div></div></div>`).join('')||'<div class="muted">—</div>';};
 $('#oq_bfo').innerHTML=bar(o.byBFO);$('#oq_mat').innerHTML=bar(o.byMaturity);
 if(r.semanticReviewed>0){const el=document.createElement('div');el.id='oq_sem';el.className='muted';el.style.cssText='margin-top:6px;font-size:12px';el.textContent=tx('cover.semantic',{n:r.semanticReviewed,d:r.semanticDisputed||0});kpis.after(el);}
 $('#oq_gaps').innerHTML=(d.gaps&&d.gaps.length)?d.gaps.map(g=>`<div class="step">${esc(g)}</div>`).join(''):(o.total?'<div class="muted">'+tx('cover.all_defined')+'</div>':'<div class="muted">'+tx('cover.no_objects')+'</div>');
 $('#oq_rel_gaps').innerHTML=(d.relation_gaps||[]).map(g=>`<div class="step">${esc(g.source)} → ${esc(g.target)} ${g.verb?`<span class="muted">· ${esc(g.verb)}</span>`:''}</div>`).join('')||`<div class="muted">${r.total?tx('cover.rel_all'):tx('cover.rel_none')}</div>`;}
async function oqUpgrade(btn){const k=$('#oq_sel').value;if(!k)return;const t0=btn.textContent;btn.disabled=true;btn.textContent=tx('cover.filling');
 const P=(p)=>appFetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:k})}).then(x=>x.json());
 try{const a=await P('/api/ont/enrich');btn.textContent=tx('cover.mapping');const b=await P('/api/ont/reground');
  (window.toast||alert)(tx('cover.done')+[a.note,b.note].filter(Boolean).join(' · '));ontQualityRender();
 }catch(e){(window.toast||alert)(tx('cover.error')+e);}finally{btn.disabled=false;btn.textContent=t0;}}
