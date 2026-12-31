/* SPARQL 查询页。 */
async function sparqlRun(){$('#sq_info').textContent='查询中…';
 const d=await J('/api/sparql',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:$('#sq_q').value})}).catch(e=>({error:''+e}));
 if(d.error){$('#sq_info').textContent=d.error+(d.hint?' — '+d.hint:'');$('#sq_out').innerHTML='';return}
 $('#sq_info').textContent=`${d.type||''} · ${d.total??(d.rows||[]).length} 行`+(d.truncated?`(仅显示前 ${(d.rows||[]).length} 行)`:'');
 const rows=d.rows||[];const cols=d.vars||(rows[0]?Object.keys(rows[0]):[]);
 $('#sq_out').innerHTML='<table><tr>'+cols.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+rows.map(r=>'<tr>'+cols.map(c=>`<td>${esc(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';}
