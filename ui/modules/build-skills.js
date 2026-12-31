/* 构建技能:选用、查看、编辑、复制、恢复和对比实验(DR-257 从 index.html 移出)。 */
// 技能自带英文摘要(description-en)时,英文界面显示它;没有就显示原文
const skDesc=s=>(I18N.lang==='en'&&s.desc_en)||s.desc||'';
async function bcSkills(){const ss=await J('/api/build/skills').catch(()=>[]);
 if(!Array.isArray(ss)){$('#bc_sk_n').textContent='';$('#bc_skills').innerHTML='<div class="muted" role="alert">'+esc(ss&&ss.error||tx('build.sk.failed'))+'</div><button class="ghost" onclick="bcSkills()">'+tx('build.reload')+'</button>';return;}
 const vis=ss.filter(x=>!x.hidden), hid=ss.filter(x=>x.hidden);
 $('#bc_sk_n').textContent='('+vis.length+')';
 $('#bc_skills').innerHTML=vis.map(s=>{const on=BC.skills.has(s.name)?' on':'';
  const tg=(s.builtin?'<span class="tag ok tg">'+tx('build.sk.builtin')+'</span>':'<span class="tag tg" style="background:#F0EBFB;color:#7c50e6">'+tx('build.sk.own')+'</span>')
   +(s.overridden?'<span class="tag tg" style="background:#FFF4E5;color:#a5680a" title="'+tx('build.sk.changed_title')+'">'+tx('build.sk.changed')+'</span>':'');
  return `<label class="bc-skcard${on}"><input type="checkbox" ${BC.skills.has(s.name)?'checked':''} onchange="bcToggleSk(${jsAttr(s.name)},this.checked)">
   <div style="flex:1;min-width:0"><div class="nm">${esc(s.name)} ${tg}</div><div class="ds" title="${esc(skDesc(s))}">${esc(skDesc(s))}</div></div>
   <a href="#" style="font-size:12px;white-space:nowrap;align-self:center" onclick="event.preventDefault();event.stopPropagation();skView(${jsAttr(s.name)})">${tx('build.sk.view')}</a></label>`;}).join('')||'<div class="muted">'+tx('build.sk.none')+'</div>';
 // 已隐藏的内置技能收在末尾一行：不占卡片位，但「恢复默认」始终点得到
 $('#bc_skills').innerHTML+=hid.length?('<div class="muted" style="font-size:12px;margin-top:6px">'+tx('build.sk.hidden',{n:hid.length})
  +hid.map(s=>`<a href="#" style="font-size:12px;margin-left:6px" onclick="event.preventDefault();skRestoreByName(${jsAttr(s.name)})">${tx('build.sk.restore_link',{name:esc(s.name)})}</a>`).join(tx('build.sep'))+'</div>'):'';
 bcSyncHeight();}
async function skRestoreByName(name){const d=await J('/api/build/skill/restore',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({name})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 toast(tx('build.sk.restored',{name}),true);bcSkills();}
function bcToggleSk(n,on){on?BC.skills.add(n):BC.skills.delete(n);$('#bc_cur_sk').textContent=BC.skills.size;
 document.querySelectorAll('#bc_skills .bc-skcard').forEach(c=>{const cb=c.querySelector('input');c.classList.toggle('on',cb.checked);});}
// ── 技能管理(DR-021)：查看/新建/编辑/复制副本/删除；自定义正文注入构建建模规则 ──
let SKM=null,SKM_DEL_ARM=false;
async function skView(name){const d=await J('/api/build/skill/'+encodeURIComponent(name)).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 SKM={mode:'edit',orig:name,builtin:!!d.builtin};SKM_DEL_ARM=false;
 $('#skm_title').textContent=d.builtin?tx('build.sk.edit_builtin',{name}):tx('build.sk.edit_own',{name});
 $('#skm_sub').textContent=d.builtin
  ?(d.overridden?tx('build.sk.sub_changed')
                :tx('build.sk.sub_builtin'))
  :tx('build.sk.sub_own');
 $('#skm_name').value=name;$('#skm_name').disabled=true;   // 改名即另建技能，请用「复制为自定义副本」
 $('#skm_files').textContent=(d.files||[]).length?tx('build.sk.files',{f:d.files.join(' / ')}):'';
 $('#skm_content').value=d.content||'';$('#skm_content').readOnly=false;
 $('#skm_msg').textContent='';
 $('#skm_del').style.display='inline-block';
 $('#skm_del').textContent=d.builtin?tx('build.sk.del_soft'):tx('build.delete');
 $('#skm_copy').style.display='inline-block';
 $('#skm_save').style.display='inline-block';
 const rs=$('#skm_restore');
 if(rs)rs.style.display=(d.builtin&&d.overridden)?'inline-block':'none';   // 只有改写过才谈得上恢复
 $('#sk_modal').style.display='flex';}
async function skRestore(){if(!SKM||!SKM.builtin)return;
 const d=await J('/api/build/skill/restore',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({name:SKM.orig})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 toast(tx('build.sk.default_back',{name:SKM.orig}),true);$('#sk_modal').style.display='none';bcSkills();}
function skNew(){SKM={mode:'create'};SKM_DEL_ARM=false;
 $('#skm_title').textContent=tx('build.sk.new');
 $('#skm_sub').textContent=tx('build.sk.sub_new');
 $('#skm_name').value='';$('#skm_name').disabled=false;$('#skm_files').textContent='';
 $('#skm_content').readOnly=false;
 $('#skm_content').value=tx('build.sk.template');
 $('#skm_msg').textContent='';
 $('#skm_del').style.display='none';$('#skm_copy').style.display='none';$('#skm_save').style.display='inline-block';
 $('#sk_modal').style.display='flex';}
function skCopy(){SKM={mode:'create'};
 $('#skm_title').textContent=tx('build.sk.copy');
 $('#skm_sub').textContent=tx('build.sk.sub_copy');
 $('#skm_name').value=$('#skm_name').value+'-custom';$('#skm_name').disabled=false;
 $('#skm_content').readOnly=false;
 $('#skm_copy').style.display='none';$('#skm_save').style.display='inline-block';}
async function skSave(){const name=$('#skm_name').value.trim(),content=$('#skm_content').value;
 if(!name){$('#skm_msg').textContent=tx('build.sk.need_name');return;}
 const d=await J('/api/build/skill/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,content})}).catch(e=>({error:''+e}));
 if(d.error){$('#skm_msg').textContent=d.error;return;}
 $('#sk_modal').style.display='none';toast(tx('build.sk.saved',{name}),true);bcSkills();}
async function skDel(){const name=SKM&&SKM.orig;if(!name)return;
 if(!SKM_DEL_ARM){SKM_DEL_ARM=true;$('#skm_del').textContent=tx('build.sk.del_sure');
  setTimeout(()=>{SKM_DEL_ARM=false;const b=$('#skm_del');if(b)b.textContent=(SKM&&SKM.builtin)?tx('build.sk.del_soft'):tx('build.delete');},4000);return;}
 const d=await J('/api/build/skill/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})}).catch(e=>({error:''+e}));
 if(d.error){toast(d.error,false);return;}
 BC.skills.delete(name);$('#bc_cur_sk').textContent=BC.skills.size;
 $('#sk_modal').style.display='none';
 toast(d.restorable?tx('build.sk.hid',{name})
                   :tx('build.sk.deleted',{name}),true);
 bcSkills();}
// ── 技能对比实验(DR-022 #1)：两组技能 × 同一目标，真实构建对比 ──
let SKC_TIMER=null;
async function skcOpen(){$('#skc_q').value=(BC.def&&BC.def.build_query)||tx('build.cmp.query');
 const sel=[...BC.skills];
 $('#skc_a').value='ontology-semi-auto';
 $('#skc_b').value=sel.length?sel.join(','):'ontology-agentic';
 $('#skc_msg').textContent='';
 skcRender(await J('/api/build/skill_compare/results').catch(()=>({empty:true})));
 $('#skc_modal').style.display='flex';skcPoll();}
async function skcRun(){const parse=v=>v.split(/[,，]/).map(x=>x.trim()).filter(Boolean);
 const d=await J('/api/build/skill_compare',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({query:$('#skc_q').value.trim(),skills_a:parse($('#skc_a').value),skills_b:parse($('#skc_b').value)})}).catch(e=>({error:''+e}));
 if(d.error){$('#skc_msg').textContent=d.error;return;}
 toast(tx('build.cmp.started'),true);skcPoll();}
async function skcPoll(){if(SKC_TIMER)clearTimeout(SKC_TIMER);
 if($('#skc_modal').style.display==='none')return;
 const st=await J('/api/build/skill_compare/status').catch(()=>({}));
 if(st.running){$('#skc_msg').textContent=tx('build.cmp.running',{p:st.progress||''});$('#skc_run').disabled=true;
  skcRender(await J('/api/build/skill_compare/results').catch(()=>({empty:true})));
  SKC_TIMER=setTimeout(skcPoll,5000);}
 else{$('#skc_run').disabled=false;if(st.progress==='完成'){$('#skc_msg').textContent=tx('build.cmp.last',{t:st.started||''});
  skcRender(await J('/api/build/skill_compare/results').catch(()=>({empty:true})));bcBuilt();}}}
function skcRender(d){const el=$('#skc_result');
 if(!d||d.empty||!(d.arms||[]).length){el.innerHTML='<div class="muted" style="font-size:12px">'+tx('build.cmp.none')+'</div>';return;}
 el.innerHTML=`<div class="muted" style="font-size:12px;margin-bottom:6px">${tx('build.cmp.goal',{q:esc((d.query||'').slice(0,60))})} · ${esc(d.ts||'')}</div>`
  +'<table><tr><th></th>'+d.arms.map(a=>`<th>${tx('build.cmp.group',{g:esc(a.label),s:esc((a.skills||[]).join(tx('build.sep')))||tx('build.cmp.no_skill')})}</th>`).join('')+'</tr>'
  +[[tx('build.cmp.objects'),a=>a.stats&&a.stats.objects],[tx('build.cmp.relations'),a=>a.stats&&a.stats.relations],[tx('build.cmp.verified'),a=>a.stats&&a.stats.verified],
    [tx('build.cmp.defs'),a=>a.stats&&(a.stats.def_coverage+'%')],
    [tx('build.cmp.verbs'),a=>a.stats&&Object.entries(a.stats.verbs||{}).map(([v,n])=>esc(v)+'×'+n).join(tx('build.sep'))],
    [tx('build.cmp.kinds'),a=>a.stats&&Object.entries(a.stats.kinds||{}).map(([k,n])=>esc(KNM(k))+':'+n).join(' ')],
    [tx('build.cmp.result'),a=>a.key?`<a href="#" onclick="event.preventDefault();$('#skc_modal').style.display='none';bcView(${jsAttr(a.key)})">${esc(a.key)} ↗</a>`:'']]
   .map(([l,f])=>'<tr><td class="muted" style="font-size:12px;white-space:nowrap">'+l+'</td>'
    +d.arms.map(a=>'<td style="font-size:12px">'+(a.ok?(f(a)??'-'):('<span class="tag warn">'+tx('build.cmp.failed')+'</span> '+esc(a.error||'')))+'</td>').join('')+'</tr>').join('')+'</table>';}
