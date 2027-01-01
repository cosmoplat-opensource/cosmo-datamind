/* 首次打开、hash 路由、键盘操作和语言切换。最后加载。 */
// 初始寻址：带 hash 直达对应子页，否则默认首页
// 首屏初始化是异步的:完成前若已经通过 hash 进入了某页,不再重复路由(否则会重新挂载当前页、丢掉页面状态)
let ROUTED_BY_HASH=false;
(async()=>{if(await appSourceInit()){if(ROUTED_BY_HASH)return;if(location.hash.slice(1))routeHash();else{home();loaded.home=1;}}else{goPage('conn');}})();
// hash 路由：每个子页可经 #<page> 寻址；另支持 #graph=<key> / #obj=<key>:<id> 深链
function routeHash(){if(window.RoboticsReview?.guardHash())return;const h=location.hash.slice(1);
 if(/^robotics-view\?/.test(h)){goPage('robotics-view');return;}
 if(/^robotics-task\?/.test(h)){goPage('robotics-task');return;}
 if(/^build\?/.test(h)){goPage('build');return;}
 if(/^library\?/.test(h)){goPage('library');return;}
 if(/^review\?/.test(h)){goPage('review');return;}
 const mg=h.match(/^graph=(.+)$/);if(mg){loaded.graph=1;goPage('graph');graphs(mg[1]);return;}
 const mo=h.match(/^obj=([^:]+):(.+)$/);if(mo){loaded.graph=1;goPage('graph');graphs(mo[1]);return;}   // 仅定位到图谱。
 const on=document.querySelector('.nav.on');if(h&&on&&on.dataset.p===h&&loaded[h]&&!['library','build','review','robotics-task','robotics-view'].includes(h))return;   // 菜单点击已打开该页,hashchange 不再重复进入(首屏 #home 仍要加载)
 if(h){if(!goPage(h)){goPage('home');history.replaceState(null,'','#home');}}else goPage('home');}  // 未知 hash 回首页并纠正 URL，避免地址与页面不一致
addEventListener('hashchange',()=>{ROUTED_BY_HASH=true;routeHash();});
// 可访问性：让 onclick 的 div/span 可 Tab 聚焦 + Enter/Space 触发(键盘可操作)
const A11Y_SEL=`.nav,.dq-mode,.eg,.pill:not(#rt_pill):not(button),.dq-sel,.dq-modal .mt,.dq-modal-hd .x,span[title="关闭"],.dq-att .x,.vz-card .x,.cn-row .x,tr[onclick],#cat_tags .tag,.nav-group .gh,.dq-collapse,.ds-card,.sk-card,.dq-react span,.dq-tab .c,.bc-eg[onclick],.bc-srow[onclick],.bc-hist-pop .it,.bc-hist-pop .del,.bc-srow .x,.bc-srow .nm[onclick],.bc-chip .x,.cn-row[onclick]`;
function a11yScan(){
 // 没有 label 的输入框:用占位文字、提示文字或同一行前面的文字作为可读名称
 document.querySelectorAll('input,select,textarea').forEach(el=>{if(el.type==='hidden'||el.hasAttribute('aria-label')||el.hasAttribute('aria-labelledby')||(el.labels&&el.labels.length))return;
  const td=el.closest('td'),prev=td&&td.previousElementSibling;
  const name=(el.getAttribute('placeholder')||el.getAttribute('title')||(prev&&prev.textContent)||(el.previousElementSibling&&el.previousElementSibling.textContent)||'').trim().slice(0,40);
  if(name)el.setAttribute('aria-label',name);});
 document.querySelectorAll(A11Y_SEL).forEach(el=>{if(!el.hasAttribute('tabindex')){el.tabIndex=0;if(!el.hasAttribute('role'))el.setAttribute('role','button');}if(el.getAttribute('title')&&!el.hasAttribute('aria-label'))el.setAttribute('aria-label',el.getAttribute('title'));});}
a11yScan();
addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&e.target.matches&&e.target.matches(A11Y_SEL)){e.preventDefault();e.target.click();}});
// 其余动态渲染的内容(表格行、附件、弹窗页签):合并成 300 毫秒一次补扫,对话流高频更新时也只扫一遍
let A11Y_T=0;function a11yLater(){clearTimeout(A11Y_T);A11Y_T=setTimeout(a11yScan,300);}
new MutationObserver(a11yLater).observe(document.body,{childList:true,subtree:true});
// 弹窗:对话框语义;打开时焦点移入,Tab 在弹窗内循环,Esc 关闭,关闭后焦点回到打开前的位置
function modalA11y(){const FOC='button,[href],input:not([type=hidden]),select,textarea,[tabindex]:not([tabindex="-1"])';
 const vis=m=>[...m.querySelectorAll(FOC)].filter(x=>!x.disabled&&x.offsetParent!==null);
 const all=[...document.querySelectorAll('.dq-modal')];
 all.forEach(m=>{m.setAttribute('role','dialog');m.setAttribute('aria-modal','true');
  const h=m.querySelector('.dq-modal-hd span,h3,b');if(h&&!m.hasAttribute('aria-label'))m.setAttribute('aria-label',h.textContent.trim().slice(0,30));
  let last=null;
  new MutationObserver(()=>{const open=m.style.display!=='none';
   if(open&&!m.dataset.open){m.dataset.open='1';last=document.activeElement;const f=vis(m)[0];if(f)f.focus();}
   else if(!open&&m.dataset.open){delete m.dataset.open;if(last&&document.contains(last))last.focus();}}).observe(m,{attributes:true,attributeFilter:['style']});});
 addEventListener('keydown',e=>{const m=all.filter(x=>x.dataset.open).pop();if(!m)return;
  if(e.key==='Escape'){const x=m.querySelector('.dq-modal-hd .x,[title="关闭"]');if(x)x.click();else m.style.display='none';return;}
  if(e.key==='Tab'){const f=vis(m);if(!f.length)return;const a=f[0],z=f[f.length-1];
   if(e.shiftKey&&(document.activeElement===a||!m.contains(document.activeElement))){e.preventDefault();z.focus();}
   else if(!e.shiftKey&&(document.activeElement===z||!m.contains(document.activeElement))){e.preventDefault();a.focus();}}});}
modalA11y();
// 动态内容渲染后补扫(轻量：仅在导航/历史/弹窗容器变动时，避开高频的对话流)
new MutationObserver(()=>a11yScan()).observe(document.querySelector('aside'),{childList:true,subtree:true});
['#dq_hist','#dq_ds_body','#dq_sk_body','#bc_hist_pop','#bc_built'].forEach(s=>{const el=document.querySelector(s);if(el)new MutationObserver(a11yScan).observe(el,{childList:true,subtree:true});});
refreshRuntime();
// 切换界面语言(DR-207):静态文字由 I18N.apply 换好,这里重画脚本拼出的首页与问数页文字;已出的答案保留原语言
addEventListener('datamind:langchange',()=>{if(RT_LAST!==undefined)showRuntime(RT_LAST);if(loaded.home)home();if(loaded.qaeval)qeRefreshLang();if(loaded.claw)clawRefreshLang();if(loaded.catalog)catRefreshLang();if(loaded.conn)cnRefreshLang();if(loaded.watch)watchRefreshLang();if(loaded.sqldev)sdDraw();if(loaded.sparql)sparqlDraw();if(loaded.agentstudio)asRefreshLang();if(loaded.qahealth)qhLoad();if(loaded.actioncenter)acCenter();if(loaded.review)rvRefreshLang();if(loaded.enginecfg)egRefreshLang();if(loaded.viz)vzRefreshLang();if(loaded.ontquality)ontQualityRender();if(loaded.glossary)glRender();if(loaded.build)bcRefreshLang();if(loaded.quality)qualityLoad(false).then(gvRefreshLang);if(loaded.library&&$('#p_library').classList.contains('on')){library();RoboticsAssets.redraw();}if(loaded.metrics)metricsRefreshLang();if(loaded.graph&&$('#g_sel').value)graphs($('#g_sel').value);dqSkillPick(DQ_SKILL);dqUpdateSourceLabel();dqRenderHist();appSourceStatus();
 const s=$('#dq_stream');if(s&&!s.querySelector('.dq-card'))s.innerHTML=dqHero();dqMode(DQ_MODE);});
dqSkillPick(DQ_SKILL);dqUpdateSourceLabel();   // 输入栏两个标签按当前语言写一次
