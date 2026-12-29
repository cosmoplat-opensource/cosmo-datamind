/* 从问数结果选中对象,核对当前状态后发起动作;动作类型的前置条件编辑(DR-243)。 */
const AO_OPS=['eq','ne','in','not_in','gt','gte','lt','lte','is_null','not_null'];
const aoOpText=o=>({eq:tx('action.op.eq'),ne:tx('action.op.ne'),in:tx('action.op.in'),not_in:tx('action.op.not_in'),gt:'>',gte:'≥',lt:'<',lte:'≤',is_null:tx('action.op.is_null'),not_null:tx('action.op.not_null')}[o]);
const aoPost=(url,body)=>J(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(()=>({error:tx('action.obj.failed')}));
let AO=null;

// 答案卡片画好后询问每个结果能发起哪些动作;没有就不出现按钮。
async function aoAttach(card,results){
 const blocks=[...card.querySelectorAll('.dq-res')];
 await Promise.all((results||[]).map(async(r,i)=>{
  const data=dqData(r);if(!blocks[i]||!r.sql||!data.rows.length)return;
  const d=await aoPost('/api/action/targets',{sql:r.sql,columns:data.columns});
  if(d.error||!d.actions?.length||blocks[i].querySelector('.ao-start'))return;
  const button=document.createElement('button');button.type='button';button.className='ghost ao-start';button.style.marginTop='6px';
  button.textContent=tx('action.obj.start');button.onclick=()=>aoOpen(d,data);blocks[i].appendChild(button);
 }));
}
function aoModal(){
 let m=$('#ao_modal');if(m)return m;
 m=document.createElement('div');m.id='ao_modal';m.className='dq-modal';m.setAttribute('role','dialog');m.setAttribute('aria-modal','true');m.setAttribute('aria-labelledby','ao_title');
 m.innerHTML='<div class="dq-modal-box" style="max-width:760px;padding:18px 20px"><h3 id="ao_title" style="margin:0 0 4px"></h3><div id="ao_body"></div></div>';
 document.body.appendChild(m);return m;
}
function aoClose(){const m=$('#ao_modal');if(m)m.style.display='none';AO=null;}
function aoOpen(targets,data){
 AO={targets,data,action:targets.actions[0],check:null,request:0};
 aoModal().style.display='flex';$('#ao_title').textContent=tx('action.obj.title');
 $('#ao_body').innerHTML=`<div class="row" style="gap:8px;align-items:center;margin:8px 0"><label for="ao_action" style="white-space:nowrap">${esc(tx('action.action'))}</label>
  <select id="ao_action" onchange="aoPick(this.value)">${targets.actions.map(a=>`<option value="${esc(a.id)}">${esc(a.cn)}</option>`).join('')}</select></div>
  <div class="muted" id="ao_note"></div><div class="scroll" id="ao_rows" style="max-height:320px;margin:8px 0"></div><div id="ao_result" role="status"></div>
  <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:10px"><button type="button" class="ghost" onclick="aoClose()">${esc(tx('action.cancel'))}</button>
  <button type="button" class="ghost" id="ao_check" onclick="aoCheck()">${esc(tx('action.obj.check'))}</button><button type="button" id="ao_go" onclick="aoGo()" disabled>${esc(tx('action.obj.next'))}</button></div>`;
 aoPick(AO.action.id);$('#ao_action').focus();
}
// 同一对象在结果里出现多行时只列一次
function aoObjects(){
 const seen=new Set(),out=[],keys=Object.entries(AO.action.key);
 for(const row of AO.data.rows){
  const key=Object.fromEntries(keys.map(([k,col])=>[k,row[col]])),id=JSON.stringify(key);
  if(Object.values(key).some(v=>v===null||v===undefined||v==='')||seen.has(id))continue;
  seen.add(id);out.push({key,row});
 }
 return out;
}
function aoPick(id){
 AO.action=AO.targets.actions.find(a=>a.id===id);AO.items=aoObjects().slice(0,AO.targets.max_objects);
 const cols=AO.data.columns.slice(0,6);
 $('#ao_note').textContent=tx('action.obj.note',{object:AO.action.object||'',max:AO.targets.max_objects});
 $('#ao_rows').innerHTML=`<table><thead><tr><th><input type="checkbox" aria-label="${esc(tx('action.obj.all'))}" onchange="aoAll(this.checked)"></th>${cols.map(c=>`<th>${esc(dqColumn(c))}</th>`).join('')}<th>${esc(tx('action.obj.state'))}</th></tr></thead><tbody>`
  +AO.items.map((x,i)=>`<tr><td><input type="checkbox" data-ao="${i}" aria-label="${esc(Object.values(x.key).join(' '))}" onchange="aoReset()"></td>${cols.map(c=>`<td>${esc(x.row[c])}</td>`).join('')}<td data-ao-state="${i}"></td></tr>`).join('')+'</tbody></table>';
 aoReset();
}
function aoAll(on){document.querySelectorAll('[data-ao]').forEach(b=>{b.checked=on;});aoReset();}
const aoChosen=()=>[...document.querySelectorAll('[data-ao]')].filter(b=>b.checked).map(b=>+b.dataset.ao);
// 选择变了,上一次的核对结果就不再作数
function aoReset(){AO.request++;$('#ao_go').disabled=true;$('#ao_result').textContent='';document.querySelectorAll('[data-ao-state]').forEach(c=>{c.textContent='';});}
async function aoCheck(){
 const picked=aoChosen();if(!picked.length)return toast(tx('action.obj.need'),false);
 aoReset();const request=AO.request,state=AO;
 const d=await aoPost('/api/action/check',{action_id:AO.action.id,objects:picked.map(i=>AO.items[i].key)});
 if(AO!==state||AO.request!==request)return;
 if(d.error)return void($('#ao_result').textContent=d.error);
 d.objects.forEach((o,n)=>{const cell=document.querySelector(`[data-ao-state="${picked[n]}"]`);if(!cell)return;
  const now=Object.entries(o.state).map(([k,v])=>`${k}: ${v??'-'}`).join(' · ');
  cell.innerHTML=`<span class="tag ${o.found&&!o.unmet.length?'ok':'warn'}">${esc(!o.found?tx('action.obj.gone'):o.unmet.length?tx('action.obj.unmet'):tx('action.obj.ok'))}</span> <span class="muted">${esc(now)}</span>`;});
 const next={approval:tx('action.obj.then.approval'),execute:tx('action.obj.then.execute'),simulate:tx('action.obj.then.simulate'),record:tx('action.obj.then.record')}[d.next];
 $('#ao_result').textContent=(d.conditions.length?tx('action.obj.conditions',{list:d.conditions.join(' · ')}):'')+(d.ok?next:d.problem);
 $('#ao_go').disabled=!d.ok;
}
async function aoGo(){
 const id=AO.action.id,objects=aoChosen().map(i=>AO.items[i].key);
 aoClose();await acOpen(id);
 if(!ACM)return;
 ACM.objects=objects;
 $('#acm_sub').textContent+=' · '+tx('action.obj.selected',{n:objects.length,list:objects.slice(0,5).map(o=>Object.values(o).join('/')).join(', ')+(objects.length>5?' …':'')});
}
// 动作类型编辑窗口里的前置条件
function aoConditions(list){ACTM.conditions=(list||[]).map(c=>({...c,value:Array.isArray(c.value)?c.value.join(','):c.value}));aoConditionRows();}
function aoConditionRows(){
 $('#actm_conditions').innerHTML=ACTM.conditions.map((c,i)=>`<div class="row" style="gap:6px;margin-bottom:6px;align-items:center">
  <input placeholder="${esc(tx('action.cond.col'))}" aria-label="${esc(tx('action.cond.col'))}" value="${esc(c.col||'')}" style="width:150px" oninput="ACTM.conditions[${i}].col=this.value">
  <select aria-label="${esc(tx('action.cond.op'))}" style="width:110px" onchange="ACTM.conditions[${i}].op=this.value;aoConditionRows()">${AO_OPS.map(o=>`<option value="${o}" ${c.op===o?'selected':''}>${esc(aoOpText(o))}</option>`).join('')}</select>
  ${['is_null','not_null'].includes(c.op)?'':`<input placeholder="${esc(tx('action.cond.value'))}" aria-label="${esc(tx('action.cond.value'))}" value="${esc(c.value??'')}" style="flex:1" oninput="ACTM.conditions[${i}].value=this.value">`}
  <button type="button" class="ghost" aria-label="${esc(tx('action.delete'))}" onclick="ACTM.conditions.splice(${i},1);aoConditionRows()">✕</button></div>`).join('')
 +`<button type="button" class="ghost" style="font-size:12px" onclick="ACTM.conditions.push({col:'',op:'eq',value:''});aoConditionRows()">+ ${esc(tx('action.cond.add'))}</button>`;
}
