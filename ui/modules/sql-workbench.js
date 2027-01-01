/* SQL 工作台(DR-261):左侧列出所选数据源的表,点表名预览;右侧写语句、看结果、导出 CSV。 */
let SD_RESULT=null,SD_TABLES_SEQ=0,SD_RUN_SEQ=0;
const sdSource=()=>$('#sd_src').value||'demo';
async function sdInit(){const d=await J('/api/build/sources');
 pageNotice('sqldev',d.error?'failed':'',d.error,sdInit);if(d.error)return;
 const ss=(d.sources||[]).filter(s=>s.kind!=='api');
 $('#sd_src').innerHTML=ss.map(s=>`<option value="${esc(s.id)}" data-kind="${esc(s.kind||'')}">${esc(sourceLabel(s,ss))}${s.kind!=='sqlite'?' · '+esc((s.kind||'').toUpperCase()):''}</option>`).join('');
 const selected=APP_DATA.draft?.sqlSource||appSourceId();if(ss.some(x=>x.id===selected))$('#sd_src').value=selected;
 sdSourceChange();}
function sdSourceChange(){starterFill('sd_q',sdSource());sdTables();}
async function sdTables(){const box=$('#sd_tables'),seq=++SD_TABLES_SEQ;box.innerHTML=`<div class="muted">${tx('common.loading')}</div>`;
 const d=await J('/api/conn/tables?src='+encodeURIComponent(sdSource()));if(seq!==SD_TABLES_SEQ)return;
 if(d.error){box.innerHTML=`<div class="muted" role="alert">${esc(d.error)}</div>`;return;}
 box.innerHTML=(d.tables||[]).map(t=>`<button type="button" class="sd-table" data-name="${esc(t.name)}" onclick="sdPeek(this.dataset.name)"><span>${esc(t.name)}</span><small class="muted">${t.rows==null?'':t.rows.toLocaleString()}</small></button>`).join('')||`<div class="muted">${tx('sql.no_tables')}</div>`;
 sdFilter();}
function sdFilter(){const q=$('#sd_find').value.trim().toLowerCase();document.querySelectorAll('.sd-table').forEach(b=>{b.hidden=!!q&&!b.dataset.name.toLowerCase().includes(q);});}
function sdPeek(name){const kind=$('#sd_src').selectedOptions[0]?.dataset.kind,quote=['mysql','doris','hive'].includes(kind)?'`':'"';
 $('#sd_q').value=`SELECT * FROM ${name.split('.').map(part=>starterName(part,quote)).join('.')} LIMIT 50`;sqlDevRun();}
function sdKey(event){if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)&&!event.isComposing){event.preventDefault();sqlDevRun();}}
async function sqlDevRun(){const sql=$('#sd_q').value.trim(),seq=++SD_RUN_SEQ;if(!sql)return;$('#sd_info').textContent=tx('sql.running');$('#sd_csv').hidden=true;
 const src=sdSource(),source=(($('#sd_src').selectedOptions||[])[0]?.textContent||src).trim();   // 结果注明出自哪个库:切换数据源后旧结果不会被误认成新库的
 const d=await J('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sql,src})});
 if(seq!==SD_RUN_SEQ)return;                     // 先发的查询后到时不覆盖后发的结果
 if(d.error){SD_RESULT=null;$('#sd_info').textContent='';$('#sd_out').innerHTML=`<div class="tag warn" role="alert">${esc(d.error)}</div>`;return}
 SD_RESULT={d,source};sdDraw();}
function sdDraw(){if(!SD_RESULT)return;const {d,source}=SD_RESULT;
 $('#sd_info').textContent=tx('sql.result',{source,rows:d.rows.length,cols:d.columns.length})+(d.live?tx('sql.live'):'')+(d.truncated?tx('sql.truncated',{n:d.rows.length}):'');
 $('#sd_csv').hidden=!d.rows.length;
 $('#sd_out').innerHTML=!d.rows.length?`<div class="muted">${tx('sql.no_rows')}</div>`:'<table><tr>'+d.columns.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+
  d.rows.map(r=>'<tr>'+d.columns.map(c=>`<td>${cell(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';}
// 以 = + - @ 开头的文字在表格软件里会被当成公式,前面加单引号;数字不动
function csvCell(v){let t=v==null?'':String(v);if(typeof v==='string'&&/^[=+\-@\t\r]/.test(t)&&!/^[+-]?\d+(\.\d+)?$/.test(t))t="'"+t;return /[",\n\r]/.test(t)?'"'+t.replace(/"/g,'""')+'"':t;}
function sdCsv(){if(!SD_RESULT)return;const {d}=SD_RESULT,lines=[d.columns,...d.rows.map(r=>d.columns.map(c=>r[c]))].map(row=>row.map(csvCell).join(','));
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv'}));a.download='query.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}
