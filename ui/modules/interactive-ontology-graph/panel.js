/* Interactive ontology graph workspace and read-only details — DR-166 / IR-031 T05 / DR-192. */
import {InteractiveOntologyGraphController} from './controller.js';
import {label,predicateLabel} from './model.js';
export function mountPanel(host,{canvasId=null,embedded=false}={}){
  host.className='interactive-ontology-graph-panel';host.dataset.testid='interactive-ontology-graph-panel';
  host.innerHTML=`${embedded?'':'<div class="interactive-ontology-graph-title"><strong>机器人交互式本体图谱</strong><span class="interactive-ontology-graph-context"></span></div>'}
    <div class="interactive-ontology-graph-toolbar"><form><input aria-label="查找节点" placeholder="搜索类、属性、个体"><button>查找</button></form>
    <button type="button" data-op="readable">可读视图</button><button type="button" data-op="fit">适应画布</button><button type="button" data-op="pause">暂停布局</button>
    <button type="button" data-op="in" aria-label="放大">＋</button><button type="button" data-op="out" aria-label="缩小">−</button>
    <button type="button" data-op="types">显示属性类型</button><label>展示范围<select aria-label="展示范围"><option value="all">全部对象</option><option value="business">业务对象与配置</option><option value="skills">技能与流程</option></select></label></div>
    <p class="interactive-ontology-graph-notice" role="status"></p><div class="interactive-ontology-graph-workspace"><div class="interactive-ontology-graph-plot"><svg aria-label="机器人交互式本体图谱"></svg>
    <div class="interactive-ontology-graph-legend">蓝色圆形表示类，橙色方框表示个体，绿色方框表示字面量，∪ 表示并集。<br>双击类节点可展开实例，拖动节点或画布可调整视图。</div></div>
    <aside class="interactive-ontology-graph-details"><label>节点详情<select aria-label="节点详情"><option value="">选择对象查看详情</option></select></label><div class="interactive-ontology-graph-entity">点击节点或连线，查看定义、属性和来源。</div></aside></div>
    <p class="interactive-ontology-graph-counts"></p>`;
  const q=s=>host.querySelector(s),svg=q('svg'),plot=q('.interactive-ontology-graph-plot'),details=q('.interactive-ontology-graph-entity'),notice=q('.interactive-ontology-graph-notice'),nodeSelect=q('select[aria-label="节点详情"]');
  if(canvasId){plot.id=canvasId;nodeSelect.id='rv_node';details.id='rv_properties';}
  let dead=false,scope=null,epoch=0,current=null,last=null,selected=null;
  function text(parent,tag,value){const e=document.createElement(tag);e.textContent=value;parent.append(e);return e;}
  function button(parent,name,fn){const b=text(parent,'button',name);b.type='button';b.onclick=fn;return b;}
  const controller=new InteractiveOntologyGraphController(svg,{onSelect:(_id,entity)=>show(entity),onNotice:message=>{notice.textContent=message;},onChange:()=>{counts();if(selected)show(controller.state.entity(selected));}});
  controller.filters={datatypes:false};controller.graph.options.readableMinimum=.9;host.interactiveGraphController=controller;
  function counts(){
    if(!current)return;
    const visible=controller.graph.data;
    q('.interactive-ontology-graph-counts').textContent=`${current.nodes.filter(n=>n.type==='class').length} 个类 · ${current.properties.filter(p=>p.type==='object').length} 个对象属性 · ${current.properties.filter(p=>p.type==='data').length} 个数据属性 · ${current.individuals.length} 个命名个体 · 当前显示 ${visible.nodes.length} 个节点、${visible.edges.length} 条连线`;
    for(const [id,dom] of controller.graph.nodeElements){
      const change=controller.changes.added.includes(id)?'added':controller.changes.modified.includes(id)?'modified':'';
      dom.setAttribute('data-change',change);
    }
  }
  function setClassScope(id){
    const previous=controller.state.captureView();
    if(id)controller.state.focusClass(id);
    else controller.state.clearClassFocus();
    if(!controller.draw()){
      controller.state.restoreView(previous);
      nodeSelect.value=selected||'';
      return false;
    }
    notice.textContent=current.warnings.join(' ');
    counts();
    show(controller.state.entity(controller.state.selectedId));
    return true;
  }
  function classTerm(id){
    const item=controller.state.entity(id);
    const expr=item?.expression;
    if(expr?.operator==='unionOf')return '（'+expr.operands.map(key=>label(controller.state.entity(key)||key)).join(' 或 ')+'）';
    return label(item||id);
  }
  function show(entity){
    details.replaceChildren();selected=entity?.id||null;nodeSelect.value=selected||'';
    if(!entity){text(details,'p','点击节点或连线查看详情。');return;}
    const predicate = entity.predicate && controller.state.properties.get(entity.predicate);
    text(details,'h3',entity.predicate ? (predicate ? label(predicate) : predicateLabel(entity.predicate)) : label(entity));
    text(details,'p',({class:'类',individual:'命名个体',property:'属性定义',object:'对象属性',data:'数据属性',datatype:'数据类型',expression:'类表达式',literal:'字面量'})[entity.type]||'关系');
    if(entity.definition)text(details,'p',entity.definition);
    if(entity.predicate){text(details,'p',`${label(controller.state.entity(entity.source))} → ${predicate ? label(predicate) : predicateLabel(entity.predicate)} → ${label(controller.state.entity(entity.target))}`);}
    const id=text(details,'details','');text(id,'summary','对象标识');text(id,'code',entity.iri||entity.id);
    if(entity.type==='class'){
      button(details,'仅显示此类关联',()=>setClassScope(entity.id));
      if(controller.state.classFocusId)button(details,'显示完整图谱',()=>setClassScope(null));
      const total=entity.individuals?.length||0,offset=controller.pages[entity.id]||0,shown=Math.min(controller.expanded[entity.id]||0,total-offset);
      text(details,'p',`直接声明的实例：已显示 ${shown} / ${total}${shown?` · 范围 ${offset+1}～${offset+shown}`:''}`);
      button(details,shown?'收起实例':'展开实例',()=>{controller.toggleClass(entity.id);show(entity);});
      if(shown&&offset)button(details,'上一页实例',()=>{controller.page(entity.id,-1);show(entity);});
      if(shown&&offset+shown<total)button(details,'下一页实例',()=>{controller.page(entity.id);show(entity);});
      if(offset+shown<total&&shown)button(details,'继续显示实例',()=>{controller.loadMore(entity.id);show(entity);});
      const props=current.properties.filter(p=>p.domains.includes(entity.id));
      if(props.length){text(details,'h4','对象属性和数据属性');for(const prop of props)text(details,'p',`${label(prop)} → ${prop.ranges.map(classTerm).join(' 且 ')||'未声明'}`);}
    }
    const property=controller.state.properties.get(entity.id);
    if(property){
      text(details,'p',`定义域：${property.domains.map(classTerm).join(' 且 ')||'未声明'}`);
      text(details,'p',`值域：${property.ranges.map(classTerm).join(' 且 ')||'未声明'}`);
    }
    const individual=controller.state.individuals.get(entity.id);
    if(individual){
      if(entity.type!=='individual')text(details,'h4','实例');
      button(details,'查看对象属性断言',()=>{controller.state.toggleRelations();controller.draw();counts();});
      button(details,'展开字面量',()=>{controller.state.toggleData();controller.draw();counts();});
      const dl=document.createElement('dl');details.append(dl);
      for(const value of individual.data||[]){text(dl,'dt',label(controller.state.properties.get(value.predicate)||value.predicate));text(dl,'dd',String(value.value));}
      const ul=document.createElement('ul');details.append(ul);
      for(const edge of current.relations.filter(e=>e.source===entity.id||e.target===entity.id))text(ul,'li',`${label(controller.state.entity(edge.source))} → ${label(controller.state.properties.get(edge.predicate)||edge.predicate)} → ${label(controller.state.entity(edge.target))}`);
    }
    if(controller.graph.positions.has(entity.id))button(details,controller.graph.positions.get(entity.id).pinned?'释放节点':'固定节点',()=>{controller.pin(entity.id,!controller.graph.positions.get(entity.id).pinned);show(entity);});
  }
  function setOptions(){
    const group=q('select[aria-label="展示范围"]').value;
    const listed=new Set();
    nodeSelect.replaceChildren(new Option('选择对象查看详情',''));
    for(const item of [...current.nodes,...current.individuals,...current.properties]){
      if(listed.has(item.id)||!controller.state.inScope(item,group))continue;
      nodeSelect.add(new Option(label(item),item.id));listed.add(item.id);
    }
  }
  function chooseObject(id,fromSearch=false){
    if(controller.overviewLimited && controller.state.nodes.get(id)?.type==='class'){
      if(setClassScope(id))controller.graph.center(id);
      return;
    }
    if(fromSearch)controller.state.returnToClasses();
    if(controller.state.individuals.has(id)&&!controller.state.nodes.has(id)){
      const entity=controller.state.individuals.get(id);
      const owner=entity.types.find(t=>controller.state.nodes.has(t));
      if(owner&&!controller.expanded[owner])controller.toggleClass(owner);
    }
    controller.select(id);controller.graph.center(id);counts();
  }
  nodeSelect.onchange=()=>chooseObject(nodeSelect.value);
  const scopeSelect=q('select[aria-label="展示范围"]');
  function changeGroup(group){
    scopeSelect.value=group;
    controller.filters.group=group;
    controller.state.returnToClasses();
    if(!controller.state.inScope(controller.state.entity(selected),group))controller.state.select(null);
    setOptions();
    if(!controller.draw()){
      controller.graph.setData({nodes:[],edges:[]});controller.overviewLimited=true;
      notice.textContent='当前范围超出同屏上限，请选择或搜索类名查看局部关联。';
    }else notice.textContent=current.warnings.join(' ');
    show(controller.state.entity(controller.state.selectedId));counts();
  }
  scopeSelect.onchange=()=>changeGroup(scopeSelect.value);
  // DR-192: a blank query prompts instead of matching every label.
  q('form').onsubmit=e=>{e.preventDefault();if(!current)return;const input=q('input'),term=input.value.trim().toLocaleLowerCase();
    if(!term){notice.textContent='请输入要查找的类、属性或个体名称。';input.focus();return;}const found=[...current.nodes,...current.individuals,...current.properties].find(n=>label(n).toLocaleLowerCase().includes(term));
    if(found){if(scopeSelect.value!=='all')changeGroup('all');chooseObject(found.id,true);}else notice.textContent='未找到匹配对象。';};
  host.querySelectorAll('[data-op]').forEach(b=>{b.onclick=()=>{
    const op=b.dataset.op;
    if(op==='types'){controller.filters.datatypes=!controller.filters.datatypes;controller.draw();counts();b.textContent=controller.filters.datatypes?'隐藏属性类型':'显示属性类型';}
    else if(op==='fit'){controller.graph.options.readableMinimum=0;controller.graph.fit();}
    else if(op==='readable'){controller.graph.options.readableMinimum=.9;controller.graph.fit();}
    else if(op==='pause'){controller.pause(!controller.graph.paused);b.textContent=controller.graph.paused?'继续布局':'暂停布局';}
    else controller.graph.zoomBy(op==='in'?1.25:.8);
  };});
  return {controller,present(document,{scope:nextScope=JSON.stringify([document.context.kind,document.context.key])}={}){
    if(dead)return;const fingerprint=JSON.stringify(document);
    if(nextScope!==scope){scopeSelect.value='all';controller.filters.group='all';scope=nextScope;epoch=controller.beginContext(document.context);controller.graph.options.readableMinimum=.9;selected=null;show(null);last=null;}
    if(fingerprint===last)return;
    if(controller.update(document,{epoch})){
      host.dataset.stage=document.context.stage;host.dataset.kind=document.context.kind;host.dataset.revision=String(document.context.revision);
      current=document;last=fingerprint;setOptions();counts();
      notice.textContent=controller.overviewLimited && !controller.graph.data.nodes.length
        ? '完整图谱超出同屏范围，请选择或搜索类名查看局部关联。' : document.warnings.join(' ');
      const caption=q('.interactive-ontology-graph-context');
      if(caption)caption.textContent=document.context.status==='historical'?`历史修订 ${document.context.revision} · 只读`:`${document.context.kind==='design'?'设计修订 '+document.context.revision:'固定版本 · '+({candidate:'候选',draft:'草案',published:'已发布'}[document.context.status]||document.context.status)} · 只读浏览 · 执行未验证`;
    }
  },error(message){notice.textContent=message;},destroy(){dead=true;controller.destroy();delete host.interactiveGraphController;host.replaceChildren();delete host.dataset.testid;}};
}
