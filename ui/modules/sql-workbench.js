/* SQL 工作台。 */
// SQL 工作台(C7：可选外部库实连数据源)
async function sdInit(){try{const d=await J('/api/build/sources');const ss=(d.sources||[]).filter(s=>s.kind!=='api');
 $('#sd_src').innerHTML=ss.map(s=>`<option value="${esc(s.id)}">${esc(sourceLabel(s,ss))}${s.kind!=='sqlite'?' · '+esc((s.kind||'').toUpperCase())+' 实连':''}</option>`).join('')||'<option value="demo">主库</option>';const selected=APP_DATA.draft?.sqlSource||appSourceId();if(ss.some(x=>x.id===selected))$('#sd_src').value=selected;starterFill('sd_q',$('#sd_src').value);}catch(_){}}
async function sqlDevRun(){const sql=$('#sd_q').value.trim();if(!sql)return;$('#sd_info').textContent='执行中…';
 const src=($('#sd_src')&&$('#sd_src').value)||'demo',srcName=($('#sd_src')?.selectedOptions[0]?.textContent||src).trim();   // 结果注明出自哪个库:切换数据源后旧结果不会被误认成新库的
 const d=await J('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sql,src})});
 if(d.error){$('#sd_info').textContent='';$('#sd_out').innerHTML=`<div class="tag warn">${esc(d.error)}</div>`;return}
 $('#sd_info').textContent=`来源 ${srcName} · ${d.rows.length} 行 × ${d.columns.length} 列${d.live?' · 外部库实连':''}${d.truncated?` · 结果超过上限，仅显示前 ${d.rows.length} 行`:''}`;
 $('#sd_out').innerHTML='<table><tr>'+d.columns.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+
  d.rows.map(r=>'<tr>'+d.columns.map(c=>`<td>${cell(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';}
