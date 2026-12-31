/* 本体库里早期生成的本体。 */
async function library(){const d=await J('/api/ont/forged');
 if(d.error){$('#lib_legacy').removeAttribute('data-empty');$('#lib_list').innerHTML=`<div role="alert" style="color:#b91c1c">${esc(tx('lib.read_failed',{error:d.error}))}</div>`;return;}
 const rows=(d.ontologies||d.list||[]);
 $('#lib_legacy').toggleAttribute('data-empty',!rows.length);if(!rows.length)return;
 $('#lib_list').innerHTML='<table><tr>'+['ID',tx('lib.col.name'),tx('lib.col.objects'),tx('lib.col.links'),tx('lib.col.ops')].map(x=>`<th>${x}</th>`).join('')+'</tr>'+
  rows.map(o=>`<tr><td>${esc(o.id)}</td><td>${esc(o.name||'')}</td><td>${esc(o.objects??o.entities??'-')}</td><td>${esc(o.links??'-')}</td>
   <td><a href="#" onclick="event.preventDefault();bcView('forged_'+${jsAttr(o.id)})">${tx('lib.view')}</a>
   <a href="#" style="margin-left:8px" onclick="event.preventDefault();dqStartFromOntology('forged_'+${jsAttr(o.id)})">${tx('lib.ask')}</a>
   <a href="#" style="color:#b91c1c;margin-left:8px" onclick="event.preventDefault();libDel(${jsAttr(o.id)})">${tx('review.delete')}</a></td></tr>`).join('')+'</table>';}
async function libDel(id){
 if(window.OntologyLifecycle){                 // 生命周期对话框自带影响预览和确认,不再先弹原生确认框
  try{await OntologyLifecycle.legacy('forged_'+id,()=>library());}catch(e){toast(tx('lib.cannot_delete',{error:e&&e.message||e}),false);}
  return;}
 if(!confirm(tx('lib.confirm_delete',{id})))return;
 const d=await J('/api/ont/forged/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
 if(d.error)toast(d.error);library();}
