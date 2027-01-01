/* 数据连接页。 */
// ══════ 数据连接 ══════
let CN_SRC=null;
let CN_DEF={};
async function cnInit(){try{CN_DEF=await J('/api/build/defaults');}catch(_){CN_DEF={};}await cnLoad();}
// 连接状态的一行说明:文件库看表数,API 看是否取过数,外部库看最近一次连接的结果
function cnMeta(s){
 if(s.kind==='sqlite')return ['SQLite',tx('conn.tables_n',{n:s.tables}),s.ready?tx('conn.ready'):s.builtin?tx('conn.empty'):tx('conn.unreadable')];
 if(s.kind==='api')return ['API',s.ready?tx('conn.imported',{table:'up.'+(s.table||''),n:s.last_rows||0}):tx('conn.not_fetched')];
 return [(s.kind||'external').toUpperCase(),s.live_status==='ok'?tx('conn.live')+(s.engine?' '+s.engine:''):s.live_status==='failed'?tx('conn.live_failed'):tx('conn.registered')];}
async function cnLoad(){const d=await J('/api/build/sources');
 pageNotice('conn',d.error?'failed':'',d.error,cnInit);if(d.error)return;
 const ss=d.sources||[];$('#cn_n').textContent='('+ss.length+')';
 $('#cn_list').innerHTML=ss.map(s=>{const dot=s.ready?'ok':(s.builtin?'':'off');
  const del=s.builtin?'':`<button type="button" class="x" title="${tx('conn.remove')}" aria-label="${tx('conn.remove')}" onclick="event.stopPropagation();cnDel(${jsAttr(s.id)})">✕</button>`;
  const fetchBtn=s.kind==='api'?`<button class="ghost fs-12" onclick="event.stopPropagation();cnApiFetch(${jsAttr(s.id)},this)">${tx('conn.fetch')}</button>`:'';
  const clickable=(s.ready&&s.kind==='sqlite')||(!s.builtin&&s.kind!=='sqlite'&&s.kind!=='api');   // C7 外部库可点击→实连浏览
  return `<div class="cn-row ${CN_SRC===s.id?'on':''}" ${clickable?`onclick="cnBrowse(${jsAttr(s.id)},${jsAttr(sourceName(s))})"`:'style="cursor:default"'}>
   <span class="dot ${dot}" aria-hidden="true"></span><div class="grow min-w-0"><div class="nm">${esc(sourceName(s))}</div><div class="mt">${esc(cnMeta(s).join(' · '))}</div></div>${fetchBtn}${del}</div>`;}).join('');a11yScan();
 // 首次进入直接展开当前库的表;外部库要实际连接,留给使用者点
 const first=CN_SRC?null:ss.find(s=>s.ready&&s.kind==='sqlite'&&s.id===appSourceId())||ss.find(s=>s.ready&&s.kind==='sqlite');
 if(first)cnBrowse(first.id,sourceName(first));}
async function cnBrowse(id,name){const again=CN_SRC===id;CN_SRC=id;if(!again)cnLoad();$('#cn_preview').style.display='none';
 $('#cn_browse').innerHTML=`<h3>${esc(name)} <span class="muted" id="cnb_n">${tx('common.loading')}</span></h3><div id="cnb_list" class="scroll" style="max-height:calc(100vh - 320px)"></div>`;
 const d=await J('/api/conn/tables?src='+encodeURIComponent(id)).catch(e=>({error:''+e,tables:[]}));
 if(d.error){$('#cnb_list').innerHTML=`<div class="tag warn">${esc(d.error)}</div>`;$('#cnb_n').textContent='';return}
 $('#cnb_n').textContent='('+d.tables.length+')';
 $('#cnb_list').innerHTML=`<table><tr><th>${tx('conn.th.table')}</th><th>${tx('conn.th.rows')}</th><th>${tx('conn.th.cols')}</th><th></th></tr>`+d.tables.map(t=>`<tr><td>${esc(t.name)}</td><td>${t.rows==null?'-':t.rows.toLocaleString()}</td><td>${t.cols==null?'-':t.cols}</td><td><a href="#" onclick="event.preventDefault();cnPrev(${jsAttr(id)},${jsAttr(t.name)})">${tx('conn.preview')}</a></td></tr>`).join('')+'</table>';}
async function cnPrev(id,table){const d=await J('/api/conn/preview?src='+encodeURIComponent(id)+'&table='+encodeURIComponent(table)).catch(e=>({error:''+e}));
 const el=$('#cn_preview');el.style.display='block';
 if(d.error){el.innerHTML=`<div class="tag warn">${esc(d.error)}</div>`;return}
 el.innerHTML=`<h3>${esc(table)} <span class="muted">${tx('conn.first_rows',{n:(d.rows||[]).length})}</span></h3><div class="scroll" style="max-height:340px"><table><tr>`+(d.columns||[]).map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+(d.rows||[]).map(r=>'<tr>'+(d.columns||[]).map(c=>`<td>${cell(r[c])}</td>`).join('')+'</tr>').join('')+'</table></div>';}
function cnDlg(){$('#cn_msg').textContent='';$('#cn_kind').value='sqlite';cnKind();
 if(!$('#cn_name').value)$('#cn_name').value=CN_DEF.conn_name||'';
 if(!$('#cn_path').value)$('#cn_path').value=CN_DEF.sqlite_path||'';   // 预填真实可用 SQLite 路径(可改)
 const e=CN_DEF.ext||{};if(!$('#cn_host').value)$('#cn_host').value=e.host||'';$('#cn_port').value='';$('#cn_port').dataset.user='';if(!$('#cn_db').value)$('#cn_db').value=e.db||'';
 $('#cn_modal').style.display='flex';}
function cnKind(){const k=$('#cn_kind').value,sq=k==='sqlite',ap=k==='api';
 $('#cn_sqlite_f').style.display=sq?'block':'none';$('#cn_api_f').style.display=ap?'block':'none';
 $('#cn_ext_f').style.display=(sq||ap)?'none':'block';if(!$('#cn_port').dataset.user)$('#cn_port').value=CN_PORT[k]||'';cnDsn();}
const CN_PORT={mysql:'3306',doris:'9030',postgresql:'5432',hive:'10000'};
function cnDsn(){const k=$('#cn_kind').value;if(k==='sqlite'||k==='external')return;
 const host=$('#cn_host').value||'host',port=$('#cn_port').value||CN_PORT[k]||'',db=$('#cn_db').value||'db';
 const scheme={mysql:'jdbc:mysql',doris:'jdbc:mysql',postgresql:'jdbc:postgresql',hive:'jdbc:hive2'}[k]||'jdbc';
 $('#cn_dsn').value=`${scheme}://${host}:${port}/${db}`;}
async function cnCreate(){const k=$('#cn_kind').value;
 const body={kind:k,name:$('#cn_name').value,path:$('#cn_path').value,dsn:$('#cn_dsn').value,
  url:$('#cn_url').value,json_path:$('#cn_jpath').value,user:$('#cn_user').value,password:$('#cn_pass').value};
 if(k!=='sqlite'&&k!=='api'&&k!=='external'&&!body.dsn){cnDsn();body.dsn=$('#cn_dsn').value;}
 $('#cn_msg').textContent=tx('conn.saving');
 const d=await J('/api/build/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(e=>({error:''+e}));
 if(d.error){$('#cn_msg').textContent=d.error;return}
 $('#cn_modal').style.display='none';['cn_name','cn_path','cn_host','cn_port','cn_db','cn_user','cn_pass','cn_dsn','cn_url','cn_jpath'].forEach(i=>{if($('#'+i))$('#'+i).value='';});
 toast(tx('conn.saved',{name:d.conn.name}),true);cnLoad();}
async function cnApiFetch(id,btn){if(btn)btn.textContent=tx('conn.fetching');   // C8 API 源：拉取物化 up.api_*
 const d=await J('/api/conn/api_fetch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}).catch(e=>({error:''+e}));
 if(btn)btn.textContent=tx('conn.fetch');
 if(d.error){toast(d.error,false);return}
 if(d.truncated){toast(tx('conn.fetched_part',{table:d.table,rows:d.rows,total:d.total_rows,cols:d.columns.length,all:d.total_columns}),false);cnLoad();return}
 toast(tx('conn.fetched',{table:d.table,rows:d.rows}),true);cnLoad();}
async function cnDel(id){if(!confirm(tx('conn.remove_ask')))return;
 const d=await J('/api/build/connect/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
 if(d.error){toast(d.error,false);return;}
 if(CN_SRC===id){CN_SRC=null;$('#cn_browse').innerHTML='<h3>'+tx('conn.pick')+'</h3>';$('#cn_preview').style.display='none';}cnLoad();}
// 切换语言:列表与已展开的表清单重画,未保存的表单内容不动
function cnRefreshLang(){const id=CN_SRC;cnLoad();if(id){const row=document.querySelector('#cn_list .on .nm');if(row)cnBrowse(id,row.textContent);}}
