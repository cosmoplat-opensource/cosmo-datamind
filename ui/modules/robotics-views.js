/* Fixed-version read-only relationship and behavior tree canvases — DR-150. */
(function (global) {
  'use strict';
  const tx = (key, vars) => global.tx(key, vars);
  const escape = value => global.RoboticsAssets.escape(value);
  const link = (oid, vid, view='interactive-ontology-graph', deleted=false) => '#robotics-view?asset=' + encodeURIComponent(oid) + '&version=' + encodeURIComponent(vid) + '&view=' + encodeURIComponent(view) + (deleted ? '&state=deleted' : '');
  const colors = {business:'#4a5ff3',skills:'#7c3aed',other:'#0891b2'};
  let active = null, token = 0;
  function page(name) {
    const current = ++token;
    active?.dispose(); active = null;
    if (name !== 'robotics-view') return;
    const host = global.document.getElementById('rv_host');
    const params = new URLSearchParams(global.location.hash.split('?')[1] || '');
    const oid = params.get('asset'), vid = params.get('version'), view = params.get('view') || 'relations';
    const history = params.get('state') === 'deleted';
    const detailLink = global.RoboticsAssets.versionLink(oid, vid, history);
    const viewUrl = '/api/ontology-assets/' + encodeURIComponent(oid) + '/versions/' + encodeURIComponent(vid) +
      '/views/' + encodeURIComponent(view) + (history ? '?state=deleted' : '');
    function taskAction(mode) {
      if (history || !['demo', 'real'].includes(mode)) return '';
      const href = global.RoboticsTask.link(oid, vid, mode) + '&assess=1';
      return `<a class="ra-button" href="${escape(href)}">${tx('rv.make')}</a>`;
    }
    host.innerHTML = `<p class="ra-empty" role="status">${tx('rv.loading')}</p>`;
    let canvas = null, resize = null, data = null, visibleNodes = [], selectedTree = null;
    const treeHistory = [];
    const abort = new AbortController();
    const disposeCanvas = () => {resize?.disconnect();resize=null;canvas?.destroy();canvas=null;};
    active = {dispose:()=>{abort.abort();disposeCanvas();}};
    const fail = error => {if(current!==token)return;disposeCanvas();host.innerHTML=`<a class="ra-back" href="#library">${tx('rv.lib')}</a><div class="rt-error" role="alert">${escape(error.message || error)}</div>`;};
    const fit = () => {
      if(!canvas)return;
      const nodes=canvas.getNodes().map(item=>item.getModel());
      if(!nodes.length||nodes.some(n=>!Number.isFinite(n.x)||!Number.isFinite(n.y)))return;
      const xs=nodes.map(n=>n.x),ys=nodes.map(n=>n.y),left=Math.min(...xs),right=Math.max(...xs),top=Math.min(...ys),bottom=Math.max(...ys);
      const plot=host.querySelector('#rv_canvas');
      canvas.zoomTo(Math.max(.02,Math.min(1,(plot.clientWidth-64)/(right-left+172),(plot.clientHeight-64)/(bottom-top+44))));
      const center=canvas.getCanvasByPoint((left+right)/2,(top+bottom)/2);
      canvas.translate(plot.clientWidth/2-center.x,plot.clientHeight/2-center.y);
    };
    function selectNode(id) {
      const node = visibleNodes.find(n=>n.id===id);
      if(!node)return;
      host.querySelector('#rv_node').value=id;
      if(canvas){canvas.getNodes().forEach(item=>canvas.setItemState(item,'selected',item.getID()===id));canvas.zoomTo(Math.max(.7,canvas.getZoom()));canvas.focusItem(id);}
      const side = host.querySelector('#rv_properties');
      const props = view==='relations' ? node.properties : Object.entries(node.attributes).map(([name,value])=>({name,value}));
      side.innerHTML=`<h3>${escape(node.label)}</h3><p class="muted">${escape(view==='relations'?node.type_labels.join(' · '):node.tag)}</p>
        ${props.length?'<dl>'+props.map(p=>`<div><dt>${escape(p.name)}</dt><dd>${escape(p.value)}</dd></div>`).join('')+'</dl>':`<p class="rv-help">${tx('rv.noparam')}</p>`}
        ${view==='relations'?`<details class="rv-identity"><summary>${tx('rv.id')}</summary><code>${escape(node.id)}</code></details>`:''}`;
      if(view==='relations'){
        const related=data.edges.filter(e=>e.source===id||e.target===id);
        const nodes=new Map(data.nodes.map(n=>[n.id,n]));
        side.innerHTML+=`<h4>${tx('rv.related')}</h4>`+(related.length?'<ul>'+related.map(e=>`<li>${escape(nodes.get(e.source)?.label)} → <b>${escape(e.label)}</b> → ${escape(nodes.get(e.target)?.label)}</li>`).join('')+'</ul>':`<p class="rv-help">${tx('rv.norel')}</p>`);
      }else if(node.tag==='SubTree' && data.trees.some(t=>t.name===node.attributes.ID)){
        const button=global.document.createElement('button');button.className='ghost';button.textContent=tx('rv.subtree',{id:node.attributes.ID});
        button.onclick=()=>{treeHistory.push({tree:selectedTree,node:id});host.querySelector('#rv_tree').value=node.attributes.ID;selectedTree=node.attributes.ID;draw();};side.append(button);
      }
    }
    function draw() {
      disposeCanvas();
      const back=host.querySelector('#rv_tree_back');
      if(back){back.hidden=!treeHistory.length&&selectedTree===data.main_tree;back.textContent=treeHistory.length?tx('rv.up'):tx('rv.main');}
      const plot=host.querySelector('#rv_canvas'), side=host.querySelector('#rv_properties');
      plot.innerHTML='';side.innerHTML=`<div class="rv-side-empty">${tx('rv.pick')}</div>`;
      let edges=[];
      if(view==='relations'){
        const group=host.querySelector('#rv_group').value, typeSelect=host.querySelector('#rv_type'), selectedType=typeSelect.value;
        const grouped=data.nodes.filter(n=>group==='all'||n.group===group);
        const types=new Map();for(const node of grouped)(node.types||[]).forEach((type,i)=>types.set(type,node.type_labels?.[i]||type));
        typeSelect.innerHTML=`<option value="">${tx('rv.alltypes')}</option>`+[...types.entries()].sort((a,b)=>a[1].localeCompare(b[1])).map(([id,label])=>`<option value="${escape(id)}">${escape(label)}</option>`).join('');
        typeSelect.value=types.has(selectedType)?selectedType:'';
        visibleNodes=grouped.filter(n=>!typeSelect.value||(n.types||[]).includes(typeSelect.value));
        const ids=new Set(visibleNodes.map(n=>n.id));edges=data.edges.filter(e=>ids.has(e.source)&&ids.has(e.target));
      } else {
        visibleNodes=[];
        const tree=data.trees.find(t=>t.name===selectedTree);
        let leaf=0;
        function walk(node,parent,depth=0){
          const name=node.attributes.name || node.attributes.ID;
          const projected={...node,label:node.tag+(name?' · '+name:''),group:node.tag==='SubTree'?'skills':'business',y:depth*110};
          visibleNodes.push(projected);
          if(parent)edges.push({source:parent,target:node.id,label:''});
          const positions=node.children.map(child=>walk(child,node.id,depth+1));
          projected.x=positions.length?(positions[0]+positions.at(-1))/2:leaf++*200;
          return projected.x;
        }
        if(tree)walk(tree.root,null);
      }
      host.querySelector('#rv_counts').textContent=view==='relations'?tx('rv.count.rel',{n:visibleNodes.length,all:data.nodes.length,e:edges.length}):tx('rv.count.tree',{n:visibleNodes.length,e:edges.length});
      const select=host.querySelector('#rv_node');
      select.innerHTML=`<option value="">${tx('rv.choose')}</option>`+visibleNodes.map((n,i)=>`<option value="${escape(n.id)}">${i+1}. ${escape(n.label)}</option>`).join('');
      host.querySelector('#rv_search_result').textContent='';
      if(!visibleNodes.length){plot.innerHTML='<div class="ra-empty">'+(view==='relations'&&host.querySelector('#rv_group').value==='business'?tx('rv.nobiz'):tx('rv.nothing'))+'</div>';return;}
      if(!global.G6)throw Error(tx('rv.g6'));
      canvas=new global.G6.Graph({container:plot,width:plot.clientWidth,height:plot.clientHeight,
        ...(view==='relations'?{layout:{type:'dagre',rankdir:'LR',nodesep:24,ranksep:95}}:{}),
        modes:{default:['drag-canvas','zoom-canvas','drag-node']},animate:false,fitView:false,minZoom:.02,maxZoom:3,
        defaultNode:{type:'rect',size:[172,44],anchorPoints:view==='relations'?[[0,.5],[1,.5]]:[[.5,0],[.5,1]],style:{radius:9,lineWidth:1.3},labelCfg:{style:{fontSize:12,fill:'#243247'}}},
        nodeStateStyles:{selected:{lineWidth:3,shadowColor:'#4a5ff3',shadowBlur:8}},
        defaultEdge:{type:'polyline',style:{stroke:'#b6bfd7',radius:10,offset:20,endArrow:{path:global.G6.Arrow.triangle(6,7,0),fill:'#b6bfd7'}},labelCfg:{style:{fontSize:12,fill:'#64748b',background:{fill:'#fff',padding:[3,4]}}}}});
      // DR-150: G6 canvas dirty-region refresh can retain stale pixels after group
      // transforms. Full redraw keeps zoom/pan and selected-node focus in sync.
      canvas.get('canvas').set('localRefresh',false);
      const drawing=canvas;
      const fitAfterPaint=()=>global.requestAnimationFrame(()=>{if(canvas===drawing)fit();});
      canvas.on('afterlayout',fitAfterPaint);
      canvas.on('node:click',event=>selectNode(event.item.getID()));
      canvas.data({nodes:visibleNodes.map(n=>({id:n.id,...(view==='behavior-tree'?{x:n.x,y:n.y}:{}),label:n.label.length>22?n.label.slice(0,21)+'…':n.label,style:{fill:n.group==='skills'?'#f5efff':n.group==='other'?'#ecfafb':'#eef2ff',stroke:colors[n.group],...(n.group==='skills'?{radius:22}:{}),...(n.group==='other'?{lineDash:[5,3]}:{})}})),edges:edges.map(e=>({...e,sourceAnchor:1,targetAnchor:0}))});
      canvas.render();fitAfterPaint();
      resize=new ResizeObserver(()=>{if(canvas&&plot.clientWidth&&(canvas.getWidth()!==plot.clientWidth||canvas.getHeight()!==plot.clientHeight)){canvas.changeSize(plot.clientWidth,plot.clientHeight);}});resize.observe(plot);
    }
    function render() {
      const tree=view==='behavior-tree';selectedTree=tree?data.main_tree:null;
      host.innerHTML=`<a class="ra-back" href="${escape(detailLink)}">${tx('rv.detail')}</a>
        <header class="rt-heading"><div><span class="rt-eyebrow">${tx('rv.eyebrow',{view:tree?tx('rv.treeview'):tx('rv.relview')})}</span><h2>${escape(data.name)}</h2><p>${tx('rv.version',{state:history ? tx('rv.past') : tx('rv.current'),n:escape(data.version_number)})}</p></div><p>${escape(data.application_compatibility?.status==='not_assessed'?tx('rv.unchecked'):(data.application_compatibility?.reasons||[]).join(tx('metric.sep')))}</p>${taskAction(data.mode || 'real')}</header>
        <p class="rv-help">${tree?tx('rv.help.tree'):tx('rv.help.rel')}</p>
        <section class="card rv-toolbar">${tree?`<label>${tx('rv.tree')}<select id="rv_tree" aria-label="${tx('rv.tree')}">${data.trees.map(t=>`<option value="${escape(t.name)}">${escape(t.name)}${t.name===data.main_tree?tx('rv.t.main'):tx('rv.t.sub')}</option>`).join('')}</select></label>`:`<label>${tx('rv.scope')}<select id="rv_group" aria-label="${tx('rv.scope')}"><option value="business">${tx('rv.g.biz')}</option><option value="skills">${tx('rv.g.skills')}</option><option value="other">${tx('rv.g.other')}</option><option value="all">${tx('rv.g.all')}</option></select></label><label>${tx('rv.class')}<select id="rv_type" aria-label="${tx('rv.class')}"><option value="">${tx('rv.alltypes')}</option></select></label>`}
        <form id="rv_search"><label>${tx('rv.find')}<input id="rv_query" placeholder="${tx('rv.find.ph')}" autocomplete="off"></label><button class="ghost" type="submit">${tx('rv.go')}</button></form><span id="rv_search_result" role="status"></span>
        ${tree?`<button type="button" class="ghost" id="rv_tree_back" hidden>${tx('rv.up')}</button>`:''}<div class="rv-controls"><button type="button" data-zoom="in" aria-label="${tx('rv.in')}">＋</button><button type="button" data-zoom="out" aria-label="${tx('rv.out')}">−</button><button type="button" id="rv_fit">${tx('rv.fit')}</button></div></section>
        <p class="rv-help" id="rv_scope_notice" role="status"></p>
        <div class="rv-workspace"><section class="card rv-graph"><div class="ra-section-heading"><h3>${tree?tx('rv.h.tree'):tx('rv.h.rel')}</h3><span id="rv_counts"></span></div><div id="rv_canvas" role="img" aria-label="${tree?tx('rv.aria.tree'):tx('rv.aria.rel')}"></div><p class="rv-legend">${tree?tx('rv.lg.tree'):tx('rv.lg.rel')}${tx('rv.pan')}</p></section>
        <aside class="card rv-sidebar"><label for="rv_node">${tx('rv.node')}</label><select id="rv_node"></select><div id="rv_properties"></div></aside></div>`;
      if(tree){
        host.querySelector('#rv_tree').value=selectedTree;
        host.querySelector('#rv_tree').onchange=e=>{treeHistory.length=0;selectedTree=e.target.value;draw();};
        host.querySelector('#rv_tree_back').onclick=()=>{
          const parent=treeHistory.pop();selectedTree=parent?.tree||data.main_tree;
          host.querySelector('#rv_tree').value=selectedTree;draw();if(parent)selectNode(parent.node);
        };
      }
      else {const hasBusiness=data.nodes.some(n=>n.group==='business');host.querySelector('#rv_group').value=hasBusiness?'business':data.nodes.some(n=>n.group==='skills')?'skills':'all';
        if(!hasBusiness)host.querySelector('#rv_scope_notice').textContent=tx('rv.notice');
        host.querySelector('#rv_group').onchange=()=>{host.querySelector('#rv_type').value='';draw();};host.querySelector('#rv_type').onchange=draw;}
      host.querySelector('#rv_node').onchange=e=>selectNode(e.target.value);
      host.querySelector('#rv_fit').onclick=fit;
      host.querySelectorAll('[data-zoom]').forEach(button=>button.onclick=()=>{if(canvas)canvas.zoomTo(Math.max(.02,Math.min(3,canvas.getZoom()*(button.dataset.zoom==='in'?1.25:.8))),{x:canvas.getWidth()/2,y:canvas.getHeight()/2});});
      let searchIndex=0,lastQuery='';
      host.querySelector('#rv_search').onsubmit=e=>{e.preventDefault();const q=host.querySelector('#rv_query').value.trim().toLocaleLowerCase();const matches=q?visibleNodes.filter(n=>n.label.toLocaleLowerCase().includes(q)):[];
        if(q!==lastQuery){searchIndex=0;lastQuery=q;}const index=matches.length?searchIndex++%matches.length:0;
        host.querySelector('#rv_search_result').textContent=matches.length?tx('rv.found',{n:matches.length,i:index+1}):tx('rv.notfound');if(matches.length)selectNode(matches[index].id);};
      draw();
    }
    (async()=>{
      try {
        if(!oid||!vid||!['interactive-ontology-graph','relations','behavior-tree'].includes(view))throw Error(tx('rv.missing'));
        // DR-150 scope update: source workflows are not user-facing task results.
        if(view==='behavior-tree'){
          host.innerHTML=`<section class="card ra-overview"><h2>${tx('rv.after')}</h2><p class="rv-help" role="status">${tx('rv.after.d')}</p><div class="ra-detail-actions"><a class="ra-button" href="${escape(detailLink)}">${tx('rv.todetail')}</a><a class="ra-button" href="${escape(link(oid, vid, 'interactive-ontology-graph', history))}">${tx('rv.tograph')}</a></div></section>`;
          return;
        }
        const body=await global.RoboticsAssets.readJSON(global.fetch.bind(global),viewUrl,{signal:abort.signal});
        if(current!==token)return;
        if(body.ontology_id!==oid||body.version_id!==vid||(view==='relations'&&body.view!==view))throw Error(tx('rv.mismatch'));
        if(view==='interactive-ontology-graph'){
          const module=await import('/assets/modules/interactive-ontology-graph/panel.js');if(current!==token)return;
          host.innerHTML=`<a class="ra-back" href="${escape(detailLink)}">${tx('rv.detail')}</a><header class="rt-heading"><div><h2>${escape(body.name)}</h2><p>${tx('rv.version',{state:history ? tx('rv.past') : tx('rv.current'),n:escape(body.version_number)})}</p></div>${taskAction(body.mode)}</header><div class="rv-interactive-ontology-graph"></div>`;
          const panel=module.mountPanel(host.querySelector('.rv-interactive-ontology-graph'),{canvasId:'rv_canvas'});
          active={dispose:()=>{abort.abort();panel.destroy();}};
          const display=global.RoboticsTask.displayLabel;
          const document={...body,nodes:body.nodes.map(n=>({...n,labels:n.labels.map(l=>({...l,value:display(l.value)}))})),individuals:body.individuals.map(n=>({...n,labels:n.labels.map(l=>({...l,value:display(l.value)})),data:n.data.map(d=>d.predicate==='http://www.w3.org/2000/01/rdf-schema#label'?{...d,value:display(d.value)}:d)}))};
          panel.present(document);return;
        }
        // DR-150: share task-page aliases for historical names. Only display
        // labels change; fixed OWL bytes, identifiers and parameter values stay intact.
        const displayLabel=global.RoboticsTask.displayLabel;
        data=view==='relations'?{...body,nodes:body.nodes.filter(node=>!node.kind||node.kind==='individual').map(node=>({...node,
          label:displayLabel(node.label),properties:node.properties.map(property=>
            property.predicate==='http://www.w3.org/2000/01/rdf-schema#label'
              ? {...property,value:displayLabel(property.value)} : property)
        }))}:body;
        render();
      }catch(error){if(error.name!=='AbortError')fail(error);}
    })();
  }
  global.RoboticsViews={page,link};
})(window);
