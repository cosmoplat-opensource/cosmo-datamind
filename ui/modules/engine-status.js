/* 顶栏的模型运行状态。 */
// ── 引擎设置(DR-017)：运行时/模型/Key 实时切换；先测后切 ──
// 注册状态只能说明可以选择该运行时，连接情况由用户发起测试。
let RT_LAST;function showRuntime(rt){
 const driver=rt?.current||rt?.effective_driver||rt?.driver;
 const known=driver&&Array.isArray(rt.runtimes);
 const registered=known&&rt.current_ready!==false&&rt.runtimes.includes(driver);
 const label=registered?({hermes:'Hermes','claude-code':'Claude Code',claude:'Claude Code',openclaw:'OpenClaw',openai:tx('rt.compat')}[driver]||driver)
                       :known?tx('rt.local'):tx('rt.unknown');
 const pill=$('#rt_pill');
 pill.textContent=$('#bc_engine').textContent=label;pill.dataset.state=registered?'ok':known?'local':'unknown';
 pill.removeAttribute('data-i18n');pill.removeAttribute('data-i18n-title');pill.title=registered?tx('rt.title_ok',{driver}):known?tx('rt.title_local',{driver}):tx('rt.title_unknown');RT_LAST=rt;
}
async function refreshRuntime(){showRuntime(await J('/api/ont/runtimes').catch(()=>null));}
