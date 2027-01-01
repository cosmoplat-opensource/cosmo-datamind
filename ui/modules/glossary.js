/* 术语管理页(DR-256 从主页面移出)。 */
let GLOSS=[];
// 类型是接口返回的取值,显示时换成当前语言的名称
const GL_TYPES={'表名':'ok','列名':'idx','短语':'evt','词元':'','业务术语':''};
function glType(type){return ({'表名':tx('gloss.type.table'),'列名':tx('gloss.type.column'),'短语':tx('gloss.type.phrase'),'词元':tx('gloss.type.token'),'业务术语':tx('gloss.type.term')})[type]||type;}
async function glossaryLoad(){const d=await J('/api/glossary');
 pageNotice('glossary',d.error?'failed':'',d.error,glossaryLoad);if(d.error){GLOSS=[];return;}
 GLOSS=d.terms||[];glRender();}
function glRender(){const q=($('#gl_q').value||'').toLowerCase();const tp=$('#gl_type').value;
 const rows=GLOSS.filter(t=>(!tp||t.type===tp)&&(!q||[t.en,t.cn,t.domain,t.owner,t.cde_code,t.reviewer].some(x=>x&&String(x).toLowerCase().includes(q))));
 $('#gl_info').textContent=tx('gloss.count',{n:GLOSS.length,m:rows.length});
 $('#gl_list').innerHTML='<table><tr><th>'+tx('gloss.col.en')+'</th><th>'+tx('gloss.col.cn')+'</th><th>'+tx('gloss.col.type')+'</th><th>'+tx('gloss.col.domain')+'</th><th>'+tx('gloss.col.owner')+'</th></tr>'+
  rows.slice(0,600).map(t=>`<tr><td><code>${esc(t.en)}</code></td><td><b>${esc(t.cn)}</b></td><td><span class="tag ${GL_TYPES[t.type]||''}">${esc(glType(t.type))}</span></td><td>${[t.domain,t.cde_code,t.version].filter(Boolean).map(esc).join(' · ')}${t.ambiguous?' <span class="tag warn">'+tx('gloss.ambiguous')+'</span>':''}</td><td>${[t.owner,t.reviewer].filter(Boolean).map(esc).join(' / ')}</td></tr>`).join('')+'</table>'+(rows.length>600?`<div class="muted" style="padding:8px">${tx('gloss.first')}</div>`:'');}
