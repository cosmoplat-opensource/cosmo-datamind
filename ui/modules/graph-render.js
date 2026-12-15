/* 本体图谱渲染(G6):节点/连线样式、布局参数、初始视图与孤立对象排布。
 * 由 index.html 主脚本中的 drawGraph 等调用;依赖主脚本里的 $、GKIND、GEST(调用时已定义)。 */
function gNodeUsed(n,hl){
 // 图谱保留原始表名。只有本次查询明确绑定到上传库的节点才可匹配相应的 up. 表。
 const upload=hl.uploads?.get(n.id);
 return (n.tables||[]).some(t=>{
  const name=String(t).toLowerCase();
  return hl.used.has(upload==='up.'+name?upload:name);
 });
}
function _g6build(g,hl){
 // 节点多时连线标签默认隐藏、悬停显示:几十条边汇到同一主表时,标签互相叠压、被连线穿过
 const quietLabels=g.nodes.length>40;
 const measure=document.createElement?.("canvas")?.getContext?.("2d");
 if(measure)measure.font="600 16px sans-serif";
 // 不支持画布测量时按字符估算宽度，仍为标点和省略号预留空间。
 const width=text=>measure?.measureText?.(text)?.width??
  Array.from(text).reduce((w,ch)=>w+(/[a-z0-9_]/.test(ch)?9:15),0);
 const nodes=g.nodes.map(n=>{const kk=GKIND[n.kind]||GKIND.object;
  const on=!hl||hl.set.has(n.id);
  const hit=hl&&gNodeUsed(n,hl);
  const _lb=(n.quality_alerts?'⚠ ':'')+String(n.name||n.id), _cjk=/[\u4e00-\u9fa5]/.test(_lb), _cap=_cjk?14:24;
  const lines=n.governance&&_lb.includes('.')?[_lb.slice(0,_lb.lastIndexOf('.')),_lb.slice(_lb.lastIndexOf('.')+1)]:[_lb];
  const label=lines.map(part=>{
   const chars=Array.from(part), cap=n.governance?32:_cap;
   if(chars.length<=cap&&width(part)<=204)return part;
   const shortened=chars.slice(0,cap);
   while(shortened.length&&width(shortened.join('')+'…')>204)shortened.pop();
   return shortened.join('')+'…';
  }).join('\n');
  const tw=Math.max(...label.split('\n').map(width));
  return {id:n.id,label,kind:n.kind,_n:n,size:[Math.max(n.governance?100:132,Math.ceil(tw)+28),lines.length>1?58:42],
  style:{fill:hit?'#fff1d2':on?kk.fill:'#F6F7FA',stroke:n.quality_alerts&&on?'#c65123':hit?'#97520a':on?kk.stroke:'#DDE1EA',lineWidth:hit?4:(on?2:1),radius:8},
  labelCfg:{style:{fill:hit?'#723700':on?kk.text:'#626c80',fontSize:16,fontWeight:600}}};});
 const edgeLabel=chars=>{
  if(width(chars.join(''))<=112)return chars.join('');
  const text=chars.slice(0,14);
  while(text.length&&width(text.join('')+'…')>112)text.pop();
  return text.join('')+'…';
 };
 const edges=g.edges.map(e=>{const tint=({annotation:'#4169ab',lineage:'#007f79',constraint:'#a75b14'})[e.relation_kind];
  let st=tint?{c:tint,w:2,d:e.relation_kind==='constraint'?[6,3]:undefined}:GEST[e.status]||GEST.gap;if(['rejected','disputed','fail'].includes(e.semantic_status||e.semantic))st={c:'#dc2626',w:st.w,d:[2,4]};
  if(hl&&!(hl.set.has(e.s)&&hl.set.has(e.t)))st={c:'#E3E6ED',w:1,d:st.d};
  const role=String(e.role||'').trim(), name=role||e.verb||'';
  const label=edgeLabel(Array.from(name));
  return {source:e.s,target:e.t,label,_e:e,
  style:{stroke:st.c,lineWidth:st.w,lineDash:st.d,endArrow:{path:G6.Arrow.triangle(7,8,0),fill:st.c}},
  labelCfg:{autoRotate:false,style:{fill:(hl&&!(hl.set.has(e.s)&&hl.set.has(e.t)))?'#657084':tint||(st.c==='#dc2626'?'#a71e1e':e.status==='verified'?'#4b607c':e.status==='asserted'?'#3546ab':'#a34b00'),fontSize:15,opacity:quietLabels?0:1,background:{fill:'#fff',padding:[2,4,2,4],radius:3,opacity:quietLabels?0:1}}}};});
 // 同一对对象的不同角色和反向关系各用一条弧线，避免覆盖彼此的标签和点击区域。
 const pairs=new Map();
 for(const edge of edges){
  if(edge.source===edge.target)continue;
  const key=JSON.stringify([edge.source,edge.target].sort());
  if(!pairs.has(key))pairs.set(key,[]);
  pairs.get(key).push(edge);
 }
 for(const group of pairs.values()){
  if(group.length<2)continue;
  group.forEach((edge,i)=>{
   edge.type='quadratic';
   edge.curveOffset=(edge.source<edge.target?1:-1)*(i-(group.length-1)/2)*72;
  });
 }
 return {nodes,edges};
}
function _g6layout(lay,n,governed=false,compact=false){const big=n>40;
 return lay==='dagre'?{type:'dagre',rankdir:'LR',align:'UL',nodesep:big?14:26,ranksep:governed?82:big?70:compact?52:72,controlPoints:true}
  :lay==='force'?{type:'force',preventOverlap:true,linkDistance:130,nodeStrength:-70,edgeStrength:.6}
  :lay==='circular'?{type:'circular'}:{type:'radial',unitRadius:130,preventOverlap:true,nodeSize:120};}
function g6render(containerId,g,lay,opts){opts=opts||{};
 const c=$('#'+containerId);const {nodes,edges}=_g6build(g,opts.hl);
 const degrees={};for(const e of edges){degrees[e.source]=(degrees[e.source]||0)+1;degrees[e.target]=(degrees[e.target]||0)+1;}
 // 分层布局会把没有关系的对象都排进同一层,几十个孤立对象叠成一根竖条,并在连通部分之间留下大段空白。
 // 孤立对象不参与分层布局,布局完成后按网格排在连通部分下方;此时关闭初始动画,免得动画把网格位置覆盖掉
 const iso=nodes.filter(n=>!degrees[n.id]);
 const gridIso=lay==='dagre'&&iso.length>=8&&iso.length<nodes.length;
 const graph=new G6.Graph({container:containerId,width:c.offsetWidth,height:c.offsetHeight||480,layout:_g6layout(lay,nodes.length,edges.some(e=>e._e.relation_kind),edges.every(e=>Array.from(e.label).length<=3)),
  defaultNode:{type:'rect',size:[132,42],style:{radius:8},anchorPoints:[[0,0.5],[1,0.5]]},
 defaultEdge:{type:lay==='dagre'?'polyline':'quadratic',style:{radius:12,offset:18}},
  modes:{default:['drag-canvas','zoom-canvas','drag-node']},fitView:false,animate:!gridIso});
 graph.__view=nodes.length>120&&c.offsetWidth>=720?'all':'readable';
 graph.__layoutReady=false;
 graph.__focusId=nodes.reduce((best,n)=>(degrees[n.id]||0)>(degrees[best]||0)?n.id:best,nodes[0]&&nodes[0].id);
 let isoAdded=false;
 const addIsolated=()=>{if(!gridIso||isoAdded)return;isoAdded=true;
  const placed=graph.getNodes().map(x=>x.getModel()).filter(m=>Number.isFinite(m.x));
  if(!placed.length)return;
  const left=Math.min(...placed.map(m=>m.x-(m.size?m.size[0]:132)/2)), right=Math.max(...placed.map(m=>m.x+(m.size?m.size[0]:132)/2));
  const y0=Math.max(...placed.map(m=>m.y))+100, colW=Math.max(...iso.map(n=>n.size[0]))+20;
  const cols=Math.max(4,Math.floor((right-left)/colW));
  iso.forEach((n,i)=>graph.addItem('node',{...n,x:left+colW/2+(i%cols)*colW,y:y0+Math.floor(i/cols)*60}));};
 // 布局完成后再自适应,且缩放不超过 1:异步布局完成前调用 fitView 时内容尚未展开,会被放大到约 7 倍。
 // 聚焦不用动画:动画未完时 320 ms 后的第二次 fit 会打断它,视图停在空白处
 const fit=()=>{try{graph.fitView(g.nodes.some(n=>n.governance)?[15,15,15,15]:[24,48,24,48]);const z=graph.getZoom();
  if(z>1){graph.zoomTo(1);graph.fitCenter();}
  else if(graph.__view==='readable'&&nodes.length&&z<.85){graph.zoomTo(.85);const item=graph.findById(graph.__focusId);
   if(item)graph.focusItem(item,false);else graph.fitCenter();}
 }catch(_){}};
 graph.on('afterlayout',()=>{
  // 分层布局的控制点按端点生成。平行边改用按角色分配的偏移量。
  if(lay==='dagre'&&edges.some(e=>e.curveOffset!=null))for(const edge of graph.getEdges()){
   if(edge.getModel().curveOffset!=null)graph.updateItem(edge,{controlPoints:[]});
  }
  addIsolated();fit();graph.__layoutReady=true;
 });
 graph.data({nodes:gridIso?nodes.filter(n=>degrees[n.id]):nodes,edges});graph.render();
 fit();setTimeout(fit,320);
 if(nodes.length>40){const show=(e,v)=>{try{graph.updateItem(e.item,{labelCfg:{style:{opacity:v,background:{fill:'#fff',padding:[2,4,2,4],radius:3,opacity:v}}}});}catch(_){}};
  graph.on('edge:mouseenter',e=>show(e,1));graph.on('edge:mouseleave',e=>show(e,0));}
 if(opts.onNode)graph.on('node:click',e=>opts.onNode(e.item.getModel()._n));
 if(opts.onEdge)graph.on('edge:click',e=>opts.onEdge(e.item.getModel()._e));
 if(typeof ResizeObserver==='function'){let width=c.clientWidth,height=c.clientHeight;
  const observer=new ResizeObserver(()=>{if(graph.get('destroyed')||!c.isConnected){observer.disconnect();return;}
   if(c.clientWidth>0&&c.clientHeight>0&&(c.clientWidth!==width||c.clientHeight!==height)){
    width=c.clientWidth;height=c.clientHeight;graph.changeSize(width,height);fit();}});
  observer.observe(c);graph.on('beforedestroy',()=>observer.disconnect());}
 return graph;
}
