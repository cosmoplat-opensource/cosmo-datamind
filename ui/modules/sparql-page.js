/* SPARQL 查询页:选本体和示例,直接查看结果。 */
let SQ_RESULT=null,SQ_SEQ=0;
async function sparqlInit(){const gs=await graphList('sparql',sparqlInit);if(!gs)return;
 const sel=$('#sq_graph'),keep=sel.value||(APP_DATA.context||{}).default_graph;sel.innerHTML=graphOptions(gs,g=>g.name);
 if(gs.some(g=>g.id===keep))sel.value=keep;
 // 光标已在输入框里、写过内容或已经执行过,都不再填示例和自动查询,避免和正在输入的内容拼在一起
 if(document.activeElement===$('#sq_q')||$('#sq_q').value.trim()||SQ_SEQ)return;
 starterSparql($('#sq_example').value);sparqlRun();}
async function sparqlRun(){const seq=++SQ_SEQ;$('#sq_info').textContent=tx('sql.running');
 const d=await J('/api/sparql',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:$('#sq_q').value,graph:$('#sq_graph').value||undefined})});
 if(seq!==SQ_SEQ)return;
 SQ_RESULT=d;sparqlDraw();}
function sparqlDraw(){const d=SQ_RESULT;if(!d)return;
 if(d.error){$('#sq_info').textContent='';$('#sq_out').innerHTML=`<div class="tag warn" role="alert">${esc(d.error+(d.hint?' '+d.hint:''))}</div>`;return}
 const rows=d.rows||[],cols=d.vars||(rows[0]?Object.keys(rows[0]):[]);
 $('#sq_info').textContent=tx('sparql.result',{type:d.type||'',n:d.total??rows.length})+(d.truncated?tx('sql.truncated',{n:rows.length}):'');
 $('#sq_out').innerHTML=!rows.length?`<div class="muted">${tx('sql.no_rows')}</div>`:'<table><tr>'+cols.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+rows.map(r=>'<tr>'+cols.map(c=>`<td>${esc(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';}
