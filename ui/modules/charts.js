/* 数据可视化页:取数、出图、组装看板(DR-256 从主页面移出)。 */
let VZ_DATA=null,VZ_QUICK={},VZ_REQUEST=0,VZ_OPTIONS_SEQ=0,VZ_PICK_SEQ=0;
async function vzInit(){
 const d=await J('/api/build/sources').catch(()=>({sources:[]}));
 const ready=(d.sources||[]).filter(s=>(s.ready&&s.kind==='sqlite')||(!s.builtin&&s.kind!=='sqlite'&&s.kind!=='api'));   // 外部实连库与 SQL 工作台一致可选
 $('#vz_src').innerHTML=ready.map(s=>`<option value="${esc(s.id)}">${esc(sourceLabel(s,ready))}</option>`).join('')||'<option value="demo">'+tx('viz.main')+'</option>';const selected=APP_DATA.draft?.vizSource||appSourceId();if(ready.some(s=>s.id===selected))$('#vz_src').value=selected;
 await vzQuickOpts();vzStart();vzBoardsLoad();if(VZ_BOARD.length)vzGridRender();}
// 起始语句填好后直接出一张图;期间使用者改了语句或自己点了运行,就不再插手(DR-256)
async function vzStart(){
 const request=VZ_REQUEST,box=$('#vz_sql');
 await starterFill('vz_sql',$('#vz_src').value);
 if(request===VZ_REQUEST&&!VZ_DATA&&box.value.trim()&&box.value===box.dataset?.starter&&document.activeElement!==box)await vzRun();
}
async function vzQuickOpts(){
 const seq=++VZ_OPTIONS_SEQ,items={},src=$('#vz_src').value||'demo';
 ++VZ_PICK_SEQ;VZ_QUICK={};$('#vz_quick').innerHTML='';
 let opts='<option value="">'+tx('viz.quick')+'</option>';
 // 使用所选数据源的指标规则，不跨库复用。
 {try{const m=src===appSourceId()&&APP_DATA.context&&!APP_DATA.context.has_ontology?{}:await J('/api/metrics',{headers:{'X-DataMind-Source':src}});const flat=[];Object.values(m||{}).forEach(a=>a.forEach(x=>{if(x.table&&(x.value_col||x.measure))flat.push(x)}));
  if(flat.length){opts+='<optgroup label="'+tx('viz.g_metrics')+'">'+flat.slice(0,60).map((x,i)=>{const kk='m'+i;items[kk]={type:'metric',m:x};return `<option value="${kk}">${esc(x.name)}</option>`}).join('')+'</optgroup>';}}catch(_){}}
 // 表(取前若干含数值列的表)
 try{const t=await J('/api/conn/tables?src='+encodeURIComponent(src));(t.tables||[]).forEach((tb,i)=>{const kk='t'+i;items[kk]={type:'table',name:tb.name};});
  opts+='<optgroup label="'+tx('viz.g_tables')+'">'+(t.tables||[]).map((tb,i)=>`<option value="t${i}">${esc(tb.name)} (${tx('viz.rows',{n:tb.rows})})</option>`).join('')+'</optgroup>';}catch(_){}
 if(seq!==VZ_OPTIONS_SEQ)return;
 VZ_QUICK=items;$('#vz_quick').innerHTML=opts;}
function vzSrcChange(){VZ_DATA=null;++VZ_REQUEST;$('#vz_prev').innerHTML='<div class="muted" style="padding:20px">'+tx('viz.src_changed')+'</div>';$('#vz_info').textContent='';$('#vz_sql').value='';$('#vz_x').innerHTML='';$('#vz_y').innerHTML='';vzQuickOpts();vzStart();}
async function vzQuick(){const seq=++VZ_PICK_SEQ,it=VZ_QUICK[$('#vz_quick').value];if(!it)return;
 if(it.type==='metric'){const m=it.m,src=$('#vz_src').value;
  $('#vz_sql').value='';
  const d=await J('/api/metric/contract?name='+encodeURIComponent(m.id||m.name),{headers:{'X-DataMind-Source':src}}).catch(e=>({error:String(e)}));
  if(seq!==VZ_PICK_SEQ||src!==$('#vz_src').value||it!==VZ_QUICK[$('#vz_quick').value])return;
  if(d.error){toast(d.error,false);return;}
  if(d.compiled_sql){$('#vz_sql').value=d.compiled_sql;$('#vz_type').value='kpi';}
  else{toast(d.compile_error||tx('viz.no_rule'));$('#vz_sql').value='SELECT * FROM "'+String(m.table).replace(/"/g,'""')+'" LIMIT 100';}}
 else{$('#vz_sql').value='SELECT * FROM "'+String(it.name).replace(/"/g,'""')+'" LIMIT 100';}}
function vzInfo(){const d=VZ_DATA;$('#vz_info').textContent=tx('viz.size',{n:d.rows.length,m:d.columns.length})+(d.truncated?tx('viz.truncated',{n:d.rows.length}):'');}
async function vzRun(){const sql=$('#vz_sql').value.trim();if(!sql){toast(tx('viz.need_sql'));return}
 $('#vz_info').textContent=tx('viz.running');
 const request=++VZ_REQUEST,source=$('#vz_src').value;
 const d=await J('/api/viz/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({src:source,sql})}).catch(e=>({error:''+e}));
 if(request!==VZ_REQUEST||source!==$('#vz_src').value)return;
 if(d.error){$('#vz_info').textContent='';$('#vz_prev').innerHTML=`<div class="tag warn" style="margin:12px">${esc(d.error)}</div>`;VZ_DATA=null;return}
 VZ_DATA={...d,sql,src:source};vzInfo();
 // 自动映射：第一列为 X，其余数值列为 Y(X 若本身是数值列则从 Y 中排除，避免自己画自己)
 const cols=d.columns||[];const x0=cols[0]||'';
 const numCols=cols.filter(c=>d.rows.some(r=>vzNumber(r[c])!==null));
 $('#vz_x').innerHTML=cols.map(c=>`<option value="${esc(c)}">${esc(c)}</option>`).join('');
 $('#vz_x').value=x0;
 let yc=numCols.filter(c=>c!==x0);if(!yc.length)yc=(numCols.length?numCols:cols.slice(1));  // 单列时回退，保证 KPI 可用
 $('#vz_y').innerHTML=cols.map(c=>`<option value="${esc(c)}" ${yc.includes(c)?'selected':''}>${esc(c)}</option>`).join('');
 vzRender();}
function vzSel(id){return [...$('#'+id).selectedOptions].map(o=>o.value);}
function vzNumber(value){
 if(typeof value!=='number' && (typeof value!=='string'||!value.trim()))return null;
 const n=Number(value);return Number.isFinite(n)?n:null;}
function vzChartOption(data,type,x,ys){const rows=data.rows||[];const cats=rows.map(r=>r[x]);
 if(type==='pie'){const y=ys[0]||(data.columns||[])[1];
  const slices=rows.map(r=>({name:r[x],value:vzNumber(r[y])})).filter(slice=>slice.value!==null);
  return {tooltip:{trigger:'item'},legend:{type:'scroll',bottom:0,textStyle:{color:'#64748b'}},series:[{type:'pie',radius:['38%','66%'],stillShowZeroSum:false,data:slices,label:{color:'#475569'}}]};}
 const COLZ=['#4A5FF3','#38bdf8','#4ade80','#f4b13d','#e05377','#7c50e6'];
 return {grid:{top:34,left:12,right:20,bottom:12,containLabel:true},legend:{textStyle:{color:'#64748b'},top:4},tooltip:{trigger:'axis'},
  xAxis:{type:'category',data:cats,...AX,axisLabel:{...AX.axisLabel,rotate:cats.length>10?35:0}},yAxis:{type:'value',...AX},
  series:ys.map((y,i)=>({name:y,type:type==='bar'?'bar':'line',data:rows.map(r=>vzNumber(r[y])),smooth:type!=='bar',
   areaStyle:type==='area'?{opacity:.15}:undefined,itemStyle:{color:COLZ[i%COLZ.length]}}))};}
function vzRender(){if(!VZ_DATA){return}const type=$('#vz_type').value,x=$('#vz_x').value,ys=vzSel('vz_y');const el=$('#vz_prev');
 if(type==='table'){el.innerHTML=`<div class="scroll" style="max-height:300px"><table><tr>`+(VZ_DATA.columns||[]).map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+(VZ_DATA.rows||[]).map(r=>'<tr>'+(VZ_DATA.columns||[]).map(c=>`<td>${cell(r[c])}</td>`).join('')+'</tr>').join('')+'</table></div>';return;}
 if(type==='kpi'){const y=ys[0]||(VZ_DATA.columns||[])[1];const last=(VZ_DATA.rows||[]).slice(-1)[0]||{};
  const rowLabel=VZ_DATA.rows.length>1&&x!==y?`<div class="muted fs-12">${tx('viz.last_row')}${esc(last[x]??'')}</div>`:'';
  el.innerHTML=`<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%"><div class="muted">${esc(y||'')}</div><div style="font-size:42px;font-weight:700;color:var(--acc);font-variant-numeric:tabular-nums">${esc(last[y]??'-')}</div>${rowLabel}</div>`;return;}
 el.innerHTML='';mk(el,vzChartOption(VZ_DATA,type,x,ys));}
function vzAdd(){if(!VZ_DATA){toast(tx('viz.run_first'));return}
 if(VZ_DATA.sql!==$('#vz_sql').value.trim() || VZ_DATA.src!==$('#vz_src').value){toast(tx('viz.sql_changed'));return}
 if(VZ_BOARD.length>=24){toast(tx('viz.max'));return}
 const spec={title:$('#vz_title').value||(tx('viz.chart_n')+(VZ_BOARD.length+1)),src:VZ_DATA.src,sql:VZ_DATA.sql,
  type:$('#vz_type').value,x:$('#vz_x').value,ys:vzSel('vz_y')};
 VZ_BOARD.push(spec);$('#vz_title').value='';vzGridRender();toast(tx('viz.added'));}
let VZ_BOARD=[],VZ_GEN=0;
function vzGridRender(){const g=$('#vz_grid');$('#vz_board_n').textContent=tx('viz.board_n',{n:VZ_BOARD.length});
 g.querySelectorAll('.vc').forEach(el=>{const i=echarts.getInstanceByDom(el);if(i)i.dispose();});  // 释放旧实例，防重渲染泄漏
 const gen=++VZ_GEN;
 if(!VZ_BOARD.length){g.innerHTML='<div class="muted" style="padding:20px;text-align:center;grid-column:1/-1">'+tx('viz.empty')+'</div>';return}
 g.innerHTML=VZ_BOARD.map((c,i)=>`<div class="vz-card"><div class="hd"><span>${esc(c.title)} <small class="muted">· ${esc((APP_DATA.sources||[]).find(s=>s.id===c.src)?.name||c.src||tx('viz.main'))}</small></span><span class="x" title="${tx('viz.remove')}" onclick="VZ_BOARD.splice(${i},1);vzGridRender()">✕</span></div><div class="vc" id="vzc_${i}"><div class="muted" style="padding:20px;text-align:center">${tx('viz.loading')}</div></div></div>`).join('');
 VZ_BOARD.forEach((c,i)=>vzCardRender(c,i,gen));}
async function vzCardRender(c,i,gen){const d=await J('/api/viz/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({src:c.src,sql:c.sql})}).catch(e=>({error:''+e}));
 if(gen!==VZ_GEN)return;                     // 该渲染已被更新的取代，丢弃陈旧结果(防串卡)
 const el=$('#vzc_'+i);if(!el)return;
 if(d.error){el.innerHTML=`<div class="tag warn" style="margin:8px">${esc(d.error)}</div>`;return}
 if(c.type==='table'){el.innerHTML=`<div class="scroll" style="max-height:210px"><table><tr>`+(d.columns||[]).map(x=>`<th>${esc(x)}</th>`).join('')+'</tr>'+(d.rows||[]).map(r=>'<tr>'+(d.columns||[]).map(x=>`<td>${cell(r[x])}</td>`).join('')+'</tr>').join('')+'</table></div>';return;}
 if(c.type==='kpi'){const y=c.ys[0]||(d.columns||[])[1];const last=(d.rows||[]).slice(-1)[0]||{};
  const x=c.x,rowLabel=(d.rows||[]).length>1&&x&&x!==y?`<div class="muted fs-12">${tx('viz.last_row')}${esc(last[x]??'')}${d.truncated?tx('viz.cut'):''}</div>`:'';   // 与取数预览相同,注明取的是哪一行
  el.innerHTML=`<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%"><div class="muted">${esc(y||'')}</div><div style="font-size:34px;font-weight:700;color:var(--acc)">${esc(last[y]??'-')}</div>${rowLabel}</div>`;return;}
 el.innerHTML='';mk(el,vzChartOption(d,c.type,c.x,c.ys));}
async function vzBoardsLoad(){const r=await J('/api/viz/boards').catch(e=>({error:''+e}));if(!Array.isArray(r)){$('#vz_board_n').innerHTML=`<div class="tag warn my-8">${tx('viz.load_failed')}${esc(r.error||tx('viz.bad_reply'))}${tx('viz.retry')}</div>`;$('#vz_board_sel').innerHTML='<option value="">'+tx('viz.boards_failed')+'</option>';return;}const bs=r;
 $('#vz_board_sel').innerHTML='<option value="">'+tx('viz.new_board')+'</option>'+bs.map(b=>`<option value="${esc(b.id)}">${esc(b.name)} (${tx('viz.n_charts',{n:(b.charts||[]).length})})</option>`).join('');VZ_BOARDS=bs;}
let VZ_BOARDS=[];
function vzLoadBoard(){const id=$('#vz_board_sel').value;if(!id){VZ_BOARD=[];$('#vz_board_name').value='';vzGridRender();return}
 const b=VZ_BOARDS.find(x=>x.id===id);if(!b)return;VZ_BOARD=JSON.parse(JSON.stringify(b.charts||[]));$('#vz_board_name').value=b.name;VZ_CURBOARD=id;vzGridRender();}
let VZ_CURBOARD='';
async function vzSaveBoard(){if(!VZ_BOARD.length){toast(tx('viz.nothing'));return}
 const name=$('#vz_board_name').value.trim();if(!name){toast(tx('viz.need_name'));return}
 const id=$('#vz_board_sel').value||undefined;
 const d=await J('/api/viz/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,name,charts:VZ_BOARD})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error);return}toast(tx('viz.saved'));await vzBoardsLoad();$('#vz_board_sel').value=d.id;}
// 切换语言:下拉选项和提示按新语言重画,查询语句、结果和看板保留
async function vzRefreshLang(){
 const quick=$('#vz_quick').value,board=$('#vz_board_sel').value;
 await vzQuickOpts();$('#vz_quick').value=quick;
 await vzBoardsLoad();$('#vz_board_sel').value=board;
 if(VZ_DATA)vzInfo();
 vzGridRender();
}
