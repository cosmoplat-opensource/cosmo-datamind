/* 本体对话:会话、附件、建议编辑、撤销和变更记录(DR-255 从主页面移出)。依赖主应用提供的 J/JL/$/esc/jsAttr/tx/toast。 */
let CLAW_ID=null;
function clawGraph(){return ($('#claw_graph')&&$('#claw_graph').value)||'demo';}
// 进入页面:先选本体,再读会话和变更记录
async function clawStart(){if(!await clawGraphs())return;clawSessions();clawFileLabel();clawAudit();}
async function clawGraphs(pref){const gs=await graphList('claw',clawStart);if(!gs)return false;const sel=$('#claw_graph');
 sel.innerHTML=graphOptions(gs,g=>tx('claw.graph_option',{name:g.name,n:g.nodes,e:g.edges}));
 let saved='';try{saved=localStorage.getItem('claw_graph')||''}catch(_){}
 const want=[pref,saved,'demo',gs[0]&&gs[0].id].find(k=>k&&gs.some(g=>g.id===k));
 if(want)sel.value=want;
 sel.onchange=clawSwitchGraph;return true;}
async function clawSwitchGraph(){const key=clawGraph();try{localStorage.setItem('claw_graph',key)}catch(_){}
 CLAW_ID=null;$('#claw_log').innerHTML=`<div class="muted" style="padding:8px">${tx('claw.switched')}</div>`;
 await clawSessions();await clawAudit();}
async function clawSessions(){const ss=await J('/api/ont/chats?graph='+encodeURIComponent(clawGraph()));if(!Array.isArray(ss)){$('#claw_sessions').innerHTML=`<div class="tag warn my-8">${esc(tx('claw.load_failed',{error:(ss&&ss.error)||''}))}</div>`;return;}
 $('#claw_sessions').innerHTML=ss.map(x=>`<button type="button" class="step" onclick="clawOpen(${jsAttr(x.id)})">${esc(x.title||tx('claw.untitled'))} <span class="muted">${esc(x.n)}</span></button>`).join('')||`<div class="muted">${tx('claw.no_chats')}</div>`;}
async function clawOpen(id){CLAW_ID=id;const d=await J('/api/ont/chats/'+id);
 if((d.graph||'demo')!==clawGraph()){CLAW_ID=null;toast(tx('claw.other_graph'));return;}
 $('#claw_log').innerHTML=(d.messages||[]).map(m=>`<div class="${m.role==='user'?'msg-user':'msg-ai'}">${esc(m.text||'').replace(/EDIT_OP:\{[\s\S]*\}/,'').replace(/\n/g,'<br>')}</div>`).join('');}
async function clawNew(){const c=await J('/api/ont/chats/new',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:clawGraph()})});if(c.error||!c.id){toast(tx('claw.new_failed',{error:c.error||''}),false);return;}CLAW_ID=c.id;$('#claw_log').innerHTML='';clawSessions();}   // 成功后才清空当前记录
function clawFileLabel(){const n=($('#claw_file').files||[]).length;$('#claw_file_btn').textContent=n?tx('claw.files_n',{n}):tx('claw.files');}
function clawReadAttachment(file){
 return new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onload=()=>resolve({name:file.name,b64:reader.result.split(',')[1]});
  reader.onerror=()=>reject(reader.error);
  reader.readAsDataURL(file);
 });}
async function clawAsk(){const q=$('#claw_q').value.trim();if(!q)return;$('#claw_q').value='';$('#claw_btn').disabled=true;
 const log=$('#claw_log');log.insertAdjacentHTML('beforeend',`<div class="msg-user">${esc(q)}</div>`);
 const hold=document.createElement('div');hold.className='msg-ai';hold.textContent=tx('claw.working');log.appendChild(hold);log.scrollTop=1e9;
 try{if(!CLAW_ID){const c=await J('/api/ont/chats/new',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:clawGraph()})});CLAW_ID=c.id;}
  const atts=[];
  for(const file of $('#claw_file').files)atts.push(await clawReadAttachment(file));
  $('#claw_file').value='';clawFileLabel();
  const resp=await appFetch('/api/ont/chat/stream',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:CLAW_ID,message:q,graph:clawGraph(),attachments:atts})});
  const rd=resp.body.getReader();const dec=new TextDecoder();let buf='',d=null;
  while(true){const {done,value}=await rd.read();if(done)break;buf+=dec.decode(value,{stream:true});
   let i;while((i=buf.indexOf('\n\n'))>=0){const line=buf.slice(0,i).replace(/^data: /,'');buf=buf.slice(i+2);
    try{const ev=JSON.parse(line);
     if(ev.type==='status'){hold.innerHTML='<span class="muted">'+esc(ev.text)+'</span>';log.scrollTop=1e9;}
     if(ev.type==='done'){d=ev;}}catch(_){}}}
  if(!d)throw tx('claw.interrupted');
  let h=esc(d.reply||d.error||'').replace(/EDIT_OP:\{[\s\S]*\}/,'').replace(/\n/g,'<br>');
  if(d.suggested_op)h+=`<div class="step mt-8"><b>${tx('claw.suggested')}</b> ${esc(clawOp(d.suggested_op))}
   <button class="ghost" onclick="clawApply(${jsAttr(JSON.stringify(d.suggested_op))})">${tx('claw.apply')}</button></div>`;
  h+=agentQueries(d.queries);
  hold.innerHTML=h;clawSessions();
 }catch(e){hold.textContent=tx('claw.failed',{error:e})}
 $('#claw_btn').disabled=false;log.scrollTop=1e9;}
async function clawApply(opStr){const op=JSON.parse(opStr);
 const d=await J('/api/ont/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:clawGraph(),op,source:'chat',reviewer:($('#claw_who')&&$('#claw_who').value||'').trim()})});
 toast(d.error||tx('claw.applied'));clawAudit();}
async function clawDel(){if(!CLAW_ID)return;const d=await J('/api/ont/chats/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:CLAW_ID})});if(d.error){toast(tx('claw.delete_failed',{error:d.error}),false);return;}CLAW_ID=null;document.querySelector('#claw_log').innerHTML='';clawSessions();}   // 删除成功才清空并刷新会话列表
async function clawUndo(){const d=await J('/api/ont/undo',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({graph:clawGraph()})});
 toast(d.error||tx('claw.undone'));clawAudit();}
function clawSaveWho(){try{localStorage.setItem('claw_who',$('#claw_who').value||'')}catch(_){}}

// 编辑操作写成一句话。不认识的操作显示原名和参数,不隐藏
const CLAW_OPS=['set_alias','add_alias','confirm','remove_object','verb','set_card','remove_relation','add_relation',
 'confirm_relation','reject_relation','confirm_semantic','reject_semantic','rename'];
function clawTarget(target){return String(target||'').replace(/^(obj|rel):/,'').replace(/->|→/g,' → ');}
function clawOp(o){
 const p=o.params||{},values=Object.entries(p).filter(([,v])=>v!=null&&v!=='').map(([,v])=>typeof v==='object'?JSON.stringify(v):v).join('、');
 const name=CLAW_OPS.includes(o.op)?tx('claw.op.'+o.op):o.op;
 return [name,clawTarget(o.target),values].filter(Boolean).join(' ');
}
const CLAW_SOURCES=['chat','review','api'];
let CLAW_AUDIT=null,CLAW_AUDIT_SEQ=0;
async function clawAudit(){
 const seq=++CLAW_AUDIT_SEQ,d=await J('/api/ont/audit/'+encodeURIComponent(clawGraph()));
 if(seq!==CLAW_AUDIT_SEQ)return;
 CLAW_AUDIT=d;clawAuditDraw();
}
function clawAuditDraw(){
 const d=CLAW_AUDIT,out=$('#claw_audit');if(!d)return;
 if(d.error){out.textContent=d.error;return;}
 if(!d.total){out.innerHTML=`<div class="muted">${tx('claw.audit.none')}</div>`;return;}
 const source=s=>CLAW_SOURCES.includes(s)?tx('claw.source.'+s):s;
 let h=`<div class="muted">${tx('claw.audit.total',{n:d.total})}${d.unsigned?` · <b style="color:#a44305">${tx('claw.audit.unsigned',{n:d.unsigned})}</b>`:''}${d.no_reason?' · '+tx('claw.audit.no_reason',{n:d.no_reason}):''}</div>`;
 if(d.risky?.length)h+=`<div class="mt-8"><b class="c-error">${tx('claw.audit.risky',{n:d.risky.length})}</b>${d.risky.map(r=>`<div class="step">${esc(clawOp(r))} · ${esc(r.by)}<div class="muted">${esc(r.why)}</div></div>`).join('')}</div>`;
 if(d.recent?.length)h+=`<div class="scroll"><table class="mt-8"><tr>${['change','by','source','time','reason'].map(k=>`<th>${tx('claw.audit.'+k)}</th>`).join('')}</tr>`
  +d.recent.map(r=>`<tr><td>${esc(clawOp(r))}</td><td>${esc(r.by)}</td><td>${esc(source(r.source))}</td><td class="muted">${esc(r.ts||'')}</td><td class="muted">${esc(r.reason||'')}</td></tr>`).join('')+'</table></div>';
 out.innerHTML=h+`<div class="muted mt-6 fs-12">${tx('claw.audit.note')}</div>`;
}
function clawRefreshLang(){clawFileLabel();clawAuditDraw();}
