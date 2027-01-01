/* DR-043：数据目录页面模块。依赖主应用提供的 J/$/esc/cell/KCOL/lineage。 */
let CAT=[],CAT_DOM='',CAT_CUR='',CAT_DATA=null,CAT_ERR=null;
// 按表名前缀分组:当前库里至少三张表共用的前缀才列出来,不预设命名规则
const catPrefix=n=>{const i=String(n).indexOf('_');return i>0?String(n).slice(0,i).toLowerCase():'';};
function catPrefixes(){const count={};for(const t of CAT){const p=catPrefix(t.name);if(p)count[p]=(count[p]||0)+1;}
 return Object.entries(count).filter(([,n])=>n>2&&n<CAT.length).sort((a,b)=>b[1]-a[1]).slice(0,8);}
async function catalog(){const got=await J('/api/tables'),ok=Array.isArray(got);pageNotice('catalog',!ok?'failed':got.length?'':'no_table',got&&got.error,catalog);if(!ok||!got.length)return;CAT=got;const list=catPrefixes();if(!list.some(([p])=>p===CAT_DOM))CAT_DOM='';catTags();catRender();if(CAT.length&&!CAT.some(t=>t.name===CAT_CUR))tbl(CAT[0].name);}
function catTags(){const list=catPrefixes();$('#cat_tags').innerHTML=(list.length?[['',CAT.length],...list]:[]).map(([p,n])=>`<button type="button" class="cat-tag" aria-pressed="${p===CAT_DOM}" onclick="CAT_DOM=${jsAttr(p)};catTags();catRender()">${esc(p||tx('catalog.dom.all'))} <span class="muted">${n}</span></button>`).join('');}
function catRender(){const q=($('#cat_q').value||'').toLowerCase();
 const rows=CAT.filter(t=>(!CAT_DOM||catPrefix(t.name)===CAT_DOM)&&(!q||(t.name+' '+(t.cn||'')).toLowerCase().includes(q)));
 $('#tbl_list').innerHTML=`<div class="muted mb-6">${esc(tx('catalog.count',{shown:rows.length,total:CAT.length}))}</div><table><tr><th>${esc(tx('catalog.th.table'))}</th><th>${esc(tx('catalog.th.rows'))}</th><th>${esc(tx('catalog.th.cols'))}</th></tr>`+rows.map(t=>`<tr onclick="tbl(${esc(JSON.stringify(t.name))})" class="cursor-hand"><td><div>${esc(t.name)}</div>${t.cn?`<div class="muted">${esc(t.cn)}</div>`:''}</td><td>${t.rows==null?'-':Number(t.rows).toLocaleString('en-US')}</td><td>${t.cols??'-'}</td></tr>`).join('')+'</table>';}
function catLoading(){$('#tbl_cols').innerHTML=`<div class="muted">${esc(tx('common.loading'))}</div>`;}
function catError(err){$('#tbl_cols').innerHTML=`<div class="muted c-error">${esc(tx('catalog.load_failed',{error:err||tx('catalog.incomplete')}))}</div>`;}
function catShow(n,d,info){
 const chips=(info.objects||[]).map(o=>`<span class="tag" style="background:${KCOL(o.kind)}22;color:${KCOL(o.kind)}">${esc(o.name)}</span>`).join('')||`<span class=muted>${esc(tx('catalog.no_object'))}</span>`;
 const mchips=(info.metrics||[]).map(m=>`<a href="#" class="tag" style="background:#EEF2FF" onclick="event.preventDefault();document.querySelector('[data-p=metrics]').click();setTimeout(()=>lineage(${esc(JSON.stringify(m.name))}),400)">${esc(m.name)}</a>`).join('')||`<span class=muted>${esc(tx('catalog.none'))}</span>`;
 $('#tbl_cols').innerHTML=`<div class="step mb-8"><b>${esc(tx('catalog.basic'))}</b>· ${esc(tx('catalog.dims',{rows:info.rows,cols:info.cols}))} &nbsp; <b>${esc(tx('catalog.objects'))}</b>: ${chips} &nbsp; <b>${esc(tx('catalog.metrics'))}</b>: ${mchips}</div><h3>${esc(n)} · ${esc(tx('catalog.fields'))}</h3><div class="scroll" style="max-height:26vh"><table><tr><th>${esc(tx('catalog.th.col'))}</th><th>${esc(tx('catalog.th.cn'))}</th><th>${esc(tx('catalog.th.type'))}</th><th>PK</th></tr>`+
  d.columns.map(c=>`<tr><td>${esc(c.col)}</td><td>${esc(c.cn)}</td><td>${esc(c.type)}</td><td>${c.pk?'✓':''}</td></tr>`).join('')+'</table></div>';
 const p=d.preview;$('#tbl_prev').hidden=false;$('#tbl_prev').innerHTML=`<h3>${esc(tx('catalog.preview'))}</h3><table><tr>${p.columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr>`+
  p.rows.map(r=>`<tr>${p.columns.map(c=>`<td>${cell(r[c])}</td>`).join('')}</tr>`).join('')+'</table>';}
function catRefreshLang(){if(!CAT.length)return;catTags();catRender();
 if(CAT_DATA)catShow(CAT_CUR,CAT_DATA.d,CAT_DATA.info);else if(CAT_ERR!==null)catError(CAT_ERR);else if(CAT_CUR)catLoading();}
async function tbl(n){CAT_CUR=n;CAT_DATA=null;CAT_ERR=null;const en=encodeURIComponent(n);catLoading();$('#tbl_prev').innerHTML='';$('#tbl_prev').hidden=true;
 const d=await J('/api/table/'+en);const info=await J('/api/table/'+en+'/info');
 if(d.error||info.error||!d.columns||!d.preview){CAT_ERR=d.error||info.error||'';catError(CAT_ERR);return;}
 CAT_DATA={d,info};catShow(n,d,info);}
