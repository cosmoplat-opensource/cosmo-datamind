/* 数据连接页。 */
// ══════ 数据连接 ══════
let CN_SRC=null;
let CN_DEF={};
async function cnInit(){try{CN_DEF=await J('/api/build/defaults');}catch(_){CN_DEF={};}await cnLoad();}
async function cnLoad(){const d=await J('/api/build/sources').catch(()=>({sources:[]}));
 const ss=d.sources||[];$('#cn_n').textContent='('+ss.length+')';
 $('#cn_list').innerHTML=ss.map(s=>{const dot=s.ready?'ok':(s.builtin?'':'off');
  const kind=s.kind==='sqlite'?'SQLite':s.kind==='api'?'API':(s.kind||'external').toUpperCase();
  const meta=s.kind==='sqlite'?`${kind} · ${s.tables} 张表 · ${s.ready?'就绪':(s.builtin?'空':'不可读')}`
   :s.kind==='api'?`${kind} · ${s.ready?`已导入 up.${s.table||''} · ${s.last_rows||0} 行`:'未取数'}`
   :s.live_status==='ok'?`${kind} · 已连通${s.engine?' · '+s.engine:''}(点击浏览)`:s.live_status==='failed'?`${kind} · 最近一次连接失败(点击重试)`:`${kind} · 已登记 · 未验证(点击浏览以连接)`;
  const del=s.builtin?'':`<span class="x" title="移除" onclick="event.stopPropagation();cnDel(${jsAttr(s.id)})">✕</span>`;
  const fetchBtn=s.kind==='api'?`<button class="ghost" style="font-size:12px;padding:2px 8px" onclick="event.stopPropagation();cnApiFetch(${jsAttr(s.id)},this)">取数</button>`:'';
  const clickable=(s.ready&&s.kind==='sqlite')||(!s.builtin&&s.kind!=='sqlite'&&s.kind!=='api');   // C7 外部库可点击→实连浏览
  return `<div class="cn-row ${CN_SRC===s.id?'on':''}" ${clickable?`onclick="cnBrowse(${jsAttr(s.id)},${jsAttr(s.name)})"`:'style="cursor:default"'}>
   <span class="dot ${dot}" aria-hidden="true"></span><div style="flex:1;min-width:0"><div class="nm">${esc(s.name)}</div><div class="mt">${esc(meta)}</div></div>${fetchBtn}${del}</div>`;}).join('');a11yScan();}
async function cnBrowse(id,name){CN_SRC=id;cnLoad();$('#cn_preview').style.display='none';
 $('#cn_browse').innerHTML=`<h3>${esc(name)} · 数据表 <span class="muted" id="cnb_n">加载中…</span></h3><div id="cnb_list" class="scroll" style="max-height:calc(100vh - 320px)"></div>`;
 const d=await J('/api/conn/tables?src='+encodeURIComponent(id)).catch(e=>({error:''+e,tables:[]}));
 if(d.error){$('#cnb_list').innerHTML=`<div class="tag warn">${esc(d.error)}</div>`;$('#cnb_n').textContent='';return}
 $('#cnb_n').textContent='('+d.tables.length+')';
 $('#cnb_list').innerHTML='<table><tr><th>表名</th><th>行数</th><th>列数</th><th></th></tr>'+d.tables.map(t=>`<tr><td>${esc(t.name)}</td><td>${t.rows==null?'-':t.rows.toLocaleString()}</td><td>${t.cols==null?'-':t.cols}</td><td><a href="#" onclick="event.preventDefault();cnPrev(${jsAttr(id)},${jsAttr(t.name)})">预览↗</a></td></tr>`).join('')+'</table>';}
async function cnPrev(id,table){const d=await J('/api/conn/preview?src='+encodeURIComponent(id)+'&table='+encodeURIComponent(table)).catch(e=>({error:''+e}));
 const el=$('#cn_preview');el.style.display='block';
 if(d.error){el.innerHTML=`<div class="tag warn">${esc(d.error)}</div>`;return}
 el.innerHTML=`<h3>预览 · ${esc(table)} <span class="muted">前 ${(d.rows||[]).length} 行</span></h3><div class="scroll" style="max-height:340px"><table><tr>`+(d.columns||[]).map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+(d.rows||[]).map(r=>'<tr>'+(d.columns||[]).map(c=>`<td>${cell(r[c])}</td>`).join('')+'</tr>').join('')+'</table></div>';}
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
 $('#cn_msg').textContent='保存中…';
 const d=await J('/api/build/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(e=>({error:''+e}));
 if(d.error){$('#cn_msg').textContent=d.error;return}
 $('#cn_modal').style.display='none';['cn_name','cn_path','cn_host','cn_port','cn_db','cn_user','cn_pass','cn_dsn','cn_url','cn_jpath'].forEach(i=>{if($('#'+i))$('#'+i).value='';});
 toast('已保存连接:'+d.conn.name);cnLoad();}
async function cnApiFetch(id,btn){if(btn)btn.textContent='取数中…';   // C8 API 源：拉取物化 up.api_*
 const d=await J('/api/conn/api_fetch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}).catch(e=>({error:''+e}));
 if(btn)btn.textContent='取数';
 if(d.error){toast(d.error,false);return}
 if(d.truncated){toast(`已导入 ${d.table} · 仅前 ${d.rows} / ${d.total_rows} 行、${d.columns.length} / ${d.total_columns} 列(超出单次上限 5000 行 / 40 列,其余未导入)`,false);cnLoad();return}
 toast(`已导入 ${d.table} · ${d.rows} 行(问数/SQL 即可用)`,true);cnLoad();}
async function cnDel(id){if(!confirm('移除该连接?'))return;
 await J('/api/build/connect/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
 if(CN_SRC===id){CN_SRC=null;$('#cn_browse').innerHTML='<h3>选择左侧「就绪」连接以浏览其数据表</h3>';$('#cn_preview').style.display='none';}cnLoad();}
