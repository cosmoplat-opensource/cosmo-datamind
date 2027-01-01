/* 请求、转义、提示、弹窗和页面切换,所有页面共用。 */
const $=s=>document.querySelector(s);
// 刚被点击的按钮:写请求在途时置灰,避免重复提交(各页面的提交函数不必各写一遍)
let CLICKED=null,CLICKED_AT=0;addEventListener('click',e=>{const b=e.target.closest&&e.target.closest('button');if(b){CLICKED=b;CLICKED_AT=Date.now();}},true);
const J=async(u,o)=>{const {timeoutMs,...options}=(o||{});const m=(options.method||'GET').toUpperCase();
 const b=m!=='GET'&&CLICKED&&Date.now()-CLICKED_AT<400&&!CLICKED.disabled?CLICKED:null;
 if(b){b.disabled=true;b.setAttribute('aria-busy','true');}
 const read=async requestOptions=>{const r=await appFetch(u,requestOptions);const t=await r.text();try{return JSON.parse(t)}catch(_){return{error:tx('net.http',{status:r.status})}}};
 try{return timeoutMs?await appRequestDeadline(signal=>read({...options,signal}),options.signal,timeoutMs):await read(options);}
 catch(e){if(timeoutMs&&e?.name==='TimeoutError')return{error:m==='GET'?tx('net.read_timeout'):tx('net.write_timeout')};
  return{error:tx('net.failed',{error:e&&e.message||e})}}
 finally{if(b){b.disabled=false;b.removeAttribute('aria-busy');}}};  // 永不抛：后端 404/500 返回 HTML 时降级为 {error}，交由既有 d.error 守卫提示，避免页面半渲染无提示
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// 安全地把值放进 onclick 等内联 JS 字符串:JSON.stringify 产生合法 JS 字面量，esc 再转义引号使其在属性内不越界
const jsAttr=x=>esc(JSON.stringify(x));
const JL=async(u,timeoutMs)=>{const d=await J(u,{timeoutMs});if(Array.isArray(d))return d;toast(tx('net.list',{error:(d&&d.error)||tx('net.not_list')}));return null;};  // 列表接口:失败时提示并返回 null,调用方按空列表或「加载失败」处理
// 整页提示(DR-261):没有本体或没读到数据时,说明原因和下一步,并收起点了没用的控件;kind 为空时恢复页面
const PAGE_RETRY={};
function pageNotice(page,kind,error,retry){const el=$('#p_'+page);if(!el)return;
 let box=[...el.children].find(x=>x.classList.contains('page-notice'));el.classList.toggle('noticed',!!kind);
 if(!kind){box?.remove();return;}
 if(!box){box=document.createElement('div');el.append(box);}
 box.className='card page-notice';box.setAttribute('role',kind==='failed'?'alert':'status');PAGE_RETRY[page]=retry;
 const go=kind==='failed'?`PAGE_RETRY[${jsAttr(page)}]()`:`goPage(${jsAttr(kind==='no_table'?'conn':'build')})`;
 box.innerHTML=`<b>${tx('page.'+kind+'.title')}</b><p class="muted">${kind==='failed'?esc(error||tx('page.failed.hint')):tx('page.'+kind+'.hint')}</p><button type="button" onclick="${go}">${tx('page.'+kind+'.action')}</button>`;}
// 依赖本体的页面先读图谱列表:没读到或一个都没有时给出整页提示并返回 null
async function graphList(page,retry,timeoutMs){const d=await J('/api/graphs',{timeoutMs});
 if(!Array.isArray(d)){pageNotice(page,'failed',d&&d.error,retry);return null;}
 pageNotice(page,d.length?'':'no_graph');return d.length?d:null;}
// 数据格子统一格式化：浮点去 IEEE-754 表示噪声(14.74000000000002→14.74、90.04999…8→90.05)，保留15位有效数字(双精度能保真的位数);
// 仅作用于显示层(预览/查询结果/看板)，不改后端原始值与导出。非数字/整数原样经 esc 转义。
const cell=v=>v===null||v===undefined?`<span class="muted" title="${tx('net.null')}">NULL</span>`:(typeof v==='number'&&Number.isFinite(v)&&!Number.isInteger(v))?esc(parseFloat(v.toPrecision(15))):esc(v);   // 15 位有效数字即双精度能保真的位数;NULL 与空串区分显示
// 核心助手显式挂 window：内联 onclick 处理器在全局作用域执行，const 顶层绑定跨浏览器可见性不保证，显式暴露杜绝隐患
Object.assign(window,{$,J,esc,jsAttr,cell});
function toast(msg,ok){document.getElementById('app_toast')?.remove();const t=document.createElement('div');t.id='app_toast';t.setAttribute('role',ok?'status':'alert');t.textContent=msg;t.style.cssText='position:fixed;top:18px;left:50%;transform:translateX(-50%);z-index:9999;background:'+(ok?'#15803d':'#1f2740')+';color:#fff;padding:10px 18px;border-radius:10px;font-size:13px;max-width:70vw;box-shadow:0 6px 20px rgba(31,39,64,.22);opacity:0;transition:opacity .2s';document.body.appendChild(t);requestAnimationFrame(()=>t.style.opacity='1');setTimeout(()=>{t.style.opacity='0';setTimeout(()=>t.remove(),250);},2800);}
// 六类业务节点的名称和颜色由目录、图例与图谱节点共用。
const KIND={object:{c:'#314ac1',n:'对象'},event:{c:'#a5470e',n:'事件'},action:{c:'#007061',n:'动作'},asset:{c:'#993379',n:'资产'},role:{c:'#006780',n:'角色'},ice:{c:'#6738a6',n:'信息内容实体'}};
const KCOL=k=>(KIND[k]||{c:'#5b9dff'}).c, KNM=k=>({object:tx('graph.kind.object'),event:tx('graph.kind.event'),action:tx('graph.kind.action'),asset:tx('graph.kind.asset'),role:tx('graph.kind.role'),ice:tx('graph.kind.ice')})[k]||k;
// 页面切换 + URL 寻址：每个子页对应 #<page> hash，可直接寻址/前进后退/刷新保持
// 弹窗挂在 body 上,不随页面隐藏:切页时一并关掉,否则会留在新页面上挡住操作
function toggleMobileMenu(){const aside=$('#app_sidebar');
 $('.nav-toggle').setAttribute('aria-expanded',String(aside.classList.toggle('open')));syncSidebar();}
// 窄屏下收起的侧栏移出画面但仍可被 Tab 聚焦:收起时设为 inert,展开或宽屏时恢复
const SIDEBAR_MQ=matchMedia('(max-width:820px)');function syncSidebar(){const a=$('#app_sidebar');if(a)a.inert=SIDEBAR_MQ.matches&&!a.classList.contains('open');}SIDEBAR_MQ.addEventListener('change',syncSidebar);document.addEventListener('DOMContentLoaded',syncSidebar);
function closeDialogs(){document.querySelectorAll('.dq-modal').forEach(m=>{m.style.display='none'});try{RVM=null}catch(e){}
 if(window.OntologyLifecycle&&OntologyLifecycle.close)OntologyLifecycle.close();
 if($('#app_sidebar').classList.contains('open'))toggleMobileMenu();}
function goPage(p){const nav=document.querySelector('[data-p="'+p+'"]');if(!nav)return false;closeDialogs();
 if(p!=='chat' && $('#p_chat').classList.contains('on'))dqLeaveChat();
 document.querySelectorAll('.nav').forEach(x=>{x.classList.remove('on');x.removeAttribute('aria-current');});nav.classList.add('on');nav.setAttribute('aria-current','page');
 if(p==='robotics-task')nav.scrollIntoView({block:'nearest'});
 document.querySelectorAll('.page').forEach(pg=>pg.classList.remove('on'));const el=$('#p_'+p);if(el)el.classList.add('on');
 window.RoboticsBuild?.page(p);window.RoboticsAssets?.page(p);window.RoboticsReview?.page(p);window.RoboticsTaskApp?.page(p);window.RoboticsTask?.page(p);window.RoboticsViews?.page(p);
 const revisit=!!loaded[p];load(p);
 // 易变页每次进入都重取：别处(评审/动作/构建)的变动切回来即见，不吃首屏一次性缓存
 if(revisit){try{
  // 图谱列表也要重取:先看过这几页再新建本体,不重取的话下拉框里没有新本体,「进入人审 ↗」也选不中
  if(p==='home')home();
  if(p==='graph')graphs($('#g_sel').value);
  if(p==='review')reviewInit();
  if(p==='watch')watchInit();
  if(p==='claw'&&$('#p_claw').classList.contains('noticed'))clawStart();
  if(p==='metrics'&&$('#p_metrics').classList.contains('noticed')){M_GRAPHS=null;metrics();}
  if(p==='actioncenter')acLogLoad();
  if(p==='ontquality')ontQualityLoad();
  if(p==='qaeval')qeLoad();
  if(p==='qahealth')qhLoad();
  if(p==='agentstudio')asInit();
 }catch(e){}}
 return true;}
document.querySelectorAll('.nav').forEach(n=>n.onclick=()=>{const p=n.dataset.p;goPage(p);if(location.hash.slice(1)!==p)location.hash=p;});
const loaded={};
async function load(p){if(loaded[p])return;loaded[p]=1;
 if(p==='home')home();if(p==='catalog')catalog();if(p==='graph')graphs();if(p==='chat')chatInit();
 if(p==='metrics')metrics();if(p==='watch')watchInit();if(p==='library')library();
 if(p==='claw'){clawStart();try{$('#claw_who').value=localStorage.getItem('claw_who')||''}catch(_){}}
 if(p==='build')bcInit();if(p==='conn')cnInit();if(p==='viz')vzInit();if(p==='review')reviewInit();if(p==='actioncenter')acCenter();if(p==='enginecfg')egLoad();
 if(p==='qaeval')qeLoad();if(p==='qahealth')qhLoad();if(p==='sqldev')sdInit();if(p==='agentstudio')asInit();
 if(p==='glossary')glossaryLoad();if(p==='sparql')sparqlInit();
 if(p==='quality')qualityLoad();
 if(p==='ontquality')ontQualityLoad();}
function goReview(key){RV_KEY=key;document.querySelector('[data-p=review]').click();
 setTimeout(()=>{const el=$('#rv_sel');if(el&&el.value!==key){el.value=key;rvLoad();}},400);}
function dqCloseModal(id){$('#'+id).style.display='none';}
// 弹窗:Esc 关闭 + 点遮罩关闭(可访问性)
addEventListener('keydown',e=>{if(e.key==='Escape')document.querySelectorAll('.dq-modal').forEach(m=>{if(m.style.display!=='none'){if(m.id==='dq_dsmodal')dqDsCancel();else m.style.display='none';}});});
// 表格单元格统一 max-width:260px + 省略号(见 th,td 规则)，超长内容被吃掉且无从查看
// —— 数据质量页的"分层对账"结论就这样被截在半句话上。悬停时按需补 title:
// 只量当前这一格，不给每个格子预塞属性，动态渲染出来的表也一并覆盖。
addEventListener('mouseover',e=>{
  const c=e.target&&e.target.closest&&e.target.closest('td,th');
  if(!c||c.title)return;
  if(c.scrollWidth-c.clientWidth>1)c.title=(c.textContent||'').trim();
},true);
addEventListener('click',e=>{if(e.target.classList&&e.target.classList.contains('dq-modal')){if(e.target.id==='dq_dsmodal')dqDsCancel();else e.target.style.display='none';}});
// 点击外部关闭构建历史弹窗
addEventListener('click',e=>{const p=$('#bc_hist_pop');if(p&&p.style.display!=='none'&&!p.contains(e.target)&&!(e.target.textContent||'').includes('历史对话'))p.style.display='none';},true);
