/* DR-043：数据目录页面模块。依赖主应用提供的 J/$/esc/cell/KCOL/lineage。 */
let CAT=[],CAT_DOM='all',CAT_CUR='',CAT_DATA=null,CAT_ERR=null;
const DOMS={'all':()=>1,'dim':n=>/^dim_/i.test(n),'fact':n=>/^fact_/i.test(n),'dws':n=>/^dws/i.test(n),'agg':n=>/^agg/i.test(n),'metadata':n=>/metadata|metric_catalog|metric_config/i.test(n)};
async function catalog(){CAT=await JL('/api/tables')||[];catTags();catRender();}
function catTags(){$('#cat_tags').innerHTML=Object.keys(DOMS).map(d=>`<span class="tag ${d===CAT_DOM?'ok':''}" data-d="${d}" style="cursor:pointer" onclick="CAT_DOM=this.dataset.d;catalog_tags();catRender()">${esc(tx('catalog.dom.'+d))}</span>`).join('');}
function catalog_tags(){document.querySelectorAll('#cat_tags .tag').forEach(t=>t.className='tag '+(t.dataset.d===CAT_DOM?'ok':''));}
function catRender(){const q=($('#cat_q').value||'').toLowerCase();
 const rows=CAT.filter(t=>DOMS[CAT_DOM](t.name)&&(!q||(t.name+' '+(t.cn||'')).toLowerCase().includes(q)));
 $('#tbl_list').innerHTML=`<div class="muted" style="margin-bottom:6px">${esc(tx('catalog.count',{shown:rows.length,total:CAT.length}))}</div><table><tr><th>${esc(tx('catalog.th.table'))}</th><th>${esc(tx('catalog.th.rows'))}</th><th>${esc(tx('catalog.th.cols'))}</th></tr>`+rows.map(t=>`<tr onclick="tbl(${esc(JSON.stringify(t.name))})" style="cursor:pointer"><td><div>${esc(t.name)}</div>${t.cn?`<div class="muted">${esc(t.cn)}</div>`:''}</td><td>${t.rows??'-'}</td><td>${t.cols??'-'}</td></tr>`).join('')+'</table>';}
function catLoading(){$('#tbl_cols').innerHTML=`<div class="muted">${esc(tx('common.loading'))}</div>`;}
function catError(err){$('#tbl_cols').innerHTML=`<div class="muted" style="color:#b91c1c">${esc(tx('catalog.load_failed',{error:err||tx('catalog.incomplete')}))}</div>`;}
function catShow(n,d,info){
 const chips=(info.objects||[]).map(o=>`<span class="tag" style="background:${KCOL(o.kind)}22;color:${KCOL(o.kind)}">${esc(o.name)}</span>`).join('')||`<span class=muted>${esc(tx('catalog.no_object'))}</span>`;
 const mchips=(info.metrics||[]).map(m=>`<a href="#" class="tag" style="background:#EEF2FF" onclick="event.preventDefault();document.querySelector('[data-p=metrics]').click();setTimeout(()=>lineage(${esc(JSON.stringify(m.name))}),400)">${esc(m.name)}</a>`).join('')||`<span class=muted>${esc(tx('catalog.none'))}</span>`;
 $('#tbl_cols').innerHTML=`<div class="step" style="margin-bottom:8px"><b>${esc(tx('catalog.basic'))}</b>· ${esc(tx('catalog.dims',{rows:info.rows,cols:info.cols}))} &nbsp; <b>${esc(tx('catalog.objects'))}</b>: ${chips} &nbsp; <b>${esc(tx('catalog.metrics'))}</b>: ${mchips}</div><h3>${esc(n)} · ${esc(tx('catalog.fields'))}</h3><div class="scroll" style="max-height:26vh"><table><tr><th>${esc(tx('catalog.th.col'))}</th><th>${esc(tx('catalog.th.cn'))}</th><th>${esc(tx('catalog.th.type'))}</th><th>PK</th></tr>`+
  d.columns.map(c=>`<tr><td>${esc(c.col)}</td><td>${esc(c.cn)}</td><td>${esc(c.type)}</td><td>${c.pk?'✓':''}</td></tr>`).join('')+'</table></div>';
 const p=d.preview;$('#tbl_prev').innerHTML=`<h3>${esc(tx('catalog.preview'))}</h3><table><tr>${p.columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr>`+
  p.rows.map(r=>`<tr>${p.columns.map(c=>`<td>${cell(r[c])}</td>`).join('')}</tr>`).join('')+'</table>';}
function catRefreshLang(){if(!CAT.length)return;catTags();catRender();
 if(CAT_DATA)catShow(CAT_CUR,CAT_DATA.d,CAT_DATA.info);else if(CAT_ERR!==null)catError(CAT_ERR);else if(CAT_CUR)catLoading();}
async function tbl(n){CAT_CUR=n;CAT_DATA=null;CAT_ERR=null;const en=encodeURIComponent(n);catLoading();$('#tbl_prev').innerHTML='';
 const d=await J('/api/table/'+en);const info=await J('/api/table/'+en+'/info');
 if(d.error||info.error||!d.columns||!d.preview){CAT_ERR=d.error||info.error||'';catError(CAT_ERR);return;}
 CAT_DATA={d,info};catShow(n,d,info);}
