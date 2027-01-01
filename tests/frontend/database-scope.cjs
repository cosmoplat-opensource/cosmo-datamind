'use strict';
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm'), path=require('node:path');
const root=path.resolve(__dirname,'../..');
function fixture(){
 const elements=new Map(),saved=new Map(),messages=[];
 const $=id=>{if(!elements.has(id))elements.set(id,{value:'',innerHTML:'',textContent:'',dataset:{},style:{},disabled:false,querySelectorAll:()=>[],removeAttribute(){}});return elements.get(id);};
 const c={console,Headers,URL,Response,document:{getElementById:id=>$('#'+id)},$,localStorage:{getItem:k=>saved.get(k)||null,setItem:(k,v)=>saved.set(k,v)},
  location:{href:'http://localhost/#catalog',assign(url){this.assigned=url;}},toast:(m)=>messages.push(m),
  esc:x=>String(x??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x])),
  fetch:async()=>{throw Error('unexpected network');},J:async()=>({}),DQ_CONV:null,dqRenderHist:()=>{},DQ_DS:{graphs:[],tables:[]},BC:{},egHTML:()=>"",DQ_SKILL:'',
  mk:()=>{},AX:{},echarts:{getInstanceByDom:()=>null},COLZ:['blue'],cell:String};
 c.window=c;const ctx=vm.createContext(c);
 vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/i18n.js'),'utf8'),ctx);   // 界面文字词典(DR-207),缺省中文
 vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/database-scope.js'),'utf8'),ctx);
 vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/qa-history.js'),'utf8'),ctx);
 vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/query-starters.js'),'utf8'),ctx);
 const ui=require('./ui-page.cjs').pageSource();
 vm.runInContext(ui.slice(ui.indexOf('async function library()'),ui.indexOf('// 初始寻址')),ctx);
 vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/charts.js'),'utf8'),ctx);
 return {c,ctx,$,saved,messages,run:s=>vm.runInContext(s,ctx)};
}
const cases={
 async overview_charts_reserve_room_for_long_axis_labels(){
  const f=fixture(),opts=[];f.c.mk=(el,o)=>opts.push(o);
  f.c.appOverviewCharts({charts:[{title:'销售额月度趋势',series:['销售额'],rows:[{m:'2025-01',销售额:30000000}]}],
   table_distribution:[{name:'t',rows:1,cols:2}]});
  assert.equal(opts.length,2);
  for(const o of opts)assert.equal(o.grid.containLabel,true);   // 千万级纵轴数字不被裁掉
  assert.equal(f.c.vzChartOption({rows:[{x:'a',y:30000000}]},'bar','x',['y']).grid.containLabel,true);
 },
 async explicit_graph_link_never_falls_back_to_another_source(){
  const f=fixture(),drawn=[],scopes=[];let destroyed=0;
  const ui=require('./ui-page.cjs').pageSource();
  f.c.J=async()=>[{id:'demo',name:'current source'}];f.c.pageNotice=()=>{};
  f.c.graphOptions=()=>'<option value="demo">current source</option>';
  f.c.gQaSync=k=>scopes.push(k);f.c.drawGraph=k=>drawn.push(k);
  f.c.gChart={destroy(){destroyed++;}};
  f.run("let loaded={},GRAPH_CUR={key:'demo'},GRAPH_HL={old:true};");
  f.c.addEventListener=(name,handler)=>{if(name==='ontology-lifecycle-changed') f.changed=handler;};
  vm.runInContext(ui.slice(ui.indexOf('let G_DELETED_SELECTION'),ui.indexOf('const GKIND=')),f.ctx);
  f.$('#g_sel').value='demo';
  await f.c.graphs('built_other_database');
  assert.deepEqual(drawn,[]);assert.equal(f.$('#g_sel').value,'');
  assert.equal(destroyed,1);assert.equal(f.c.gChart,null);
  assert.equal(f.run('GRAPH_CUR.key'),'');assert.equal(f.run('GRAPH_HL'),null);
  assert.match(f.$('#g_info').textContent,/数据库/);assert.equal(scopes.at(-1),null);
  await f.c.graphs('demo');assert.deepEqual(drawn,['demo']);
  let respond;
  f.c.J=()=>new Promise(resolve=>{respond=resolve;});
  const previous=f.c.graphs('previous');
  f.c.J=async()=>[{id:'demo',name:'current source'}];f.c.pageNotice=()=>{};
  await f.c.graphs('demo');
  respond([{id:'previous',name:'previous source'}]);
  await previous;
  assert.deepEqual(drawn,['demo','demo']);
  assert.equal(f.$('#g_sel').value,'demo');
  assert.equal(scopes.at(-1),'demo');
  const refresh=f.c.graphs('demo');
  f.changed({detail:{state:'deleted',legacy_keys:['demo']}});
  await refresh;
  assert.deepEqual(drawn,['demo','demo']);
  assert.equal(f.$('#g_sel').value,'');
  assert.match(f.$('#g_canvas').textContent,/回收站/);
  assert.equal(f.$('#g_info').textContent,'');
 },
 async scalar_kpi_does_not_invent_a_period(){
  const f=fixture();f.run("VZ_DATA={columns:['n'],rows:[{n:200}]}");
  f.$('#vz_type').value='kpi';f.$('#vz_x').value='n';f.$('#vz_y').selectedOptions=[{value:'n'}];
  f.c.vzRender();assert.ok(f.$('#vz_prev').innerHTML.includes('200'));
  assert.ok(!f.$('#vz_prev').innerHTML.includes('末期'));
 },
 async large_graph_opens_in_overview_and_preserves_readable_mode(){
  const f=fixture(),select=f.$('#g_layout');select.dataset={};
  f.c.appGraphInitialLayout({nodes:Array(121)});assert.equal(select.value,'force');
  select.dataset.userSelected='true';select.value='dagre';
  f.c.appGraphInitialLayout({nodes:Array(121)});assert.equal(select.value,'dagre');
  f.c.GKIND={object:{fill:'white',stroke:'blue',text:'blue'}};f.c.GEST={};
  f.c.setTimeout=()=>{};f.$('#canvas').offsetWidth=1200;f.$('#canvas').offsetHeight=800;
  f.c.G6={Arrow:{triangle:()=>''},Graph:class{
   constructor(){this.handlers={};this.zoom=1;}on(event,fn){this.handlers[event]=fn;}data(d){this.nodes=d.nodes;}
   render(){}fitView(){this.zoom=.1;}getZoom(){return this.zoom;}zoomTo(z){this.zoom=z;}fitCenter(){}
   getNodes(){return this.nodes.map(n=>({getModel:()=>n}));}findById(){return {};}focusItem(){}
  }};
  vm.runInContext(fs.readFileSync(path.join(root,'ui/modules/graph-render.js'),'utf8'),f.ctx);
  const graph=f.c.g6render('canvas',{nodes:Array.from({length:121},(_,i)=>({id:String(i),kind:'object'})),edges:[]},'dagre');
  assert.equal(graph.__view,'all');assert.equal(graph.getZoom(),.1);
  graph.__view='readable';graph.handlers.afterlayout();assert.equal(graph.getZoom(),.85);
  const field={id:'field',kind:'object',name:'fact_sales_order.'+'可计入订单金额'.repeat(20),governance:true};
  f.c.document.createElement=()=>({getContext:()=>null});
  const node=f.c._g6build({nodes:[field],edges:[]}).nodes[0];
  assert.match(node.label,/^fact_sales_order\n可计入订单金额.*…$/u);
  assert.equal(node.size[1],58);
  assert.ok(node.size[0]<=232);
  assert.equal(field.name,'fact_sales_order.'+'可计入订单金额'.repeat(20));
 },
 async request_scope_preserves_headers_and_signal(){
  const f=fixture();f.c.APP_DATA.id='conn_b';const signal={};
  const opts=f.c.appRequestOptions('/api/query',{method:'POST',signal,headers:{'Content-Type':'application/json','Cache-Control':'no-cache'},body:'{}'});
  assert.equal(opts.headers.get('X-DataMind-Source'),'conn_b');assert.equal(opts.headers.get('Content-Type'),'application/json');assert.equal(opts.signal,signal);
  assert.equal(f.c.appRequestOptions('/api/viz/run',{headers:{'X-DataMind-Source':'conn_a'}}).headers.get('X-DataMind-Source'),'conn_a');
  assert.equal(f.c.appRequestOptions('https://example.invalid/',{}).headers,undefined);
 },
 async switch_retains_page_and_recovers_without_storage(){
  const f=fixture();f.c.APP_DATA.id='conn_a';f.c.localStorage.setItem=()=>{throw Error('denied');};
  f.c.appSourceChange('conn_b');const url=new URL(f.c.location.assigned);
  assert.equal(url.searchParams.get('source'),'conn_b');assert.equal(url.hash,'#catalog');
 },
 async saved_history_is_separate_for_each_database(){
  const f=fixture();const a={id:'a',turns:[],scope:{}},b={id:'b',turns:[],scope:{}};
  f.c.APP_DATA.id='conn_a';f.c.dqSaveConv(a);f.c.APP_DATA.id='conn_b';f.c.dqSaveConv(b);
  assert.equal(f.c.dqAllConv().length,1);assert.equal(f.c.dqAllConv()[0].id,'b');
  f.c.APP_DATA.id='conn_a';assert.equal(f.c.dqAllConv()[0].id,'a');
  f.c.APP_DATA.id='demo';assert.equal(f.c.appSourceStorageKey(),'dq_convs');
 },
 async changed_visual_source_discards_late_result(){
  const f=fixture();let release;const wait=new Promise(r=>release=r);
  f.$('#vz_src').value='conn_a';f.$('#vz_sql').value='SELECT value FROM shared';
  f.c.J=async u=>u==='/api/viz/run'?wait:{tables:[]};
  const pending=f.c.vzRun();f.$('#vz_src').value='conn_b';f.c.vzSrcChange();
  release({rows:[{value:3}],columns:['value']});await pending;
  assert.equal(f.run('VZ_DATA'),null);assert.equal(f.$('#vz_sql').value,'');
  f.c.vzAdd();assert.equal(f.run('VZ_BOARD.length'),0);
 },
 async all_200_tables_can_be_selected(){
  const f=fixture();f.$('#vz_src').value='conn_b';
  f.c.J=async()=>({tables:Array.from({length:200},(_,i)=>({name:'table_'+i,rows:1}))});
  await f.c.vzQuickOpts();assert.match(f.$('#vz_quick').innerHTML,/table_199/);
 },
 async stale_source_is_reported_and_bootstrap_is_unscoped(){
  const f=fixture();f.saved.set('datamind_source','removed');let options;
  f.c.fetch=async(_u,o)=>{options=o;return new Response(JSON.stringify({sources:[{id:'demo',name:'A',kind:'sqlite',ready:true,tables:2}]}),{headers:{'Content-Type':'application/json'}});};
  f.c.J=async()=>({tables:2,graphs:['demo'],default_graph:'demo'});
  assert.equal(await f.c.appSourceInit(),true);assert.equal(options,undefined);
  assert.equal(f.c.APP_DATA.id,'demo');assert.match(f.$('#app_source_status').textContent,/原数据源不可用/);
 },
 async drafts_are_restored_only_for_their_database(){
  const f=fixture(),drafts=new Map();
  f.c.sessionStorage={setItem:(k,v)=>drafts.set(k,v),getItem:k=>drafts.get(k)||null};
  f.c.APP_DATA.id='conn_a';f.$('#sd_q').value='SELECT 7 AS a';f.c.appSaveDraft();
  f.c.APP_DATA.id='conn_b';f.$('#sd_q').value='SELECT 31 AS b';f.c.appSaveDraft();
  f.$('#sd_q').value='';f.c.APP_DATA.id='conn_a';f.c.appRestoreDraft();
  assert.equal(f.$('#sd_q').value,'SELECT 7 AS a');
  f.c.APP_DATA.id='conn_b';f.c.appRestoreDraft();assert.equal(f.$('#sd_q').value,'SELECT 31 AS b');
 }
};
const name=process.argv[2];if(!cases[name])throw Error('unknown test case');
cases[name]().then(()=>console.log('PASS '+name)).catch(e=>{console.error(e);process.exitCode=1;});
