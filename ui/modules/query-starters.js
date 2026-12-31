/* 查询页的起始语句(DR-255):按当前数据源里实际的表和列拼出,不写死任何库的表名。使用者已经写了内容时不改动。 */
const STARTER_SEQ={};
const starterName=(name,quote)=>quote+String(name).split(quote).join(quote+quote)+quote;
// 选行数最多的几张表,第一张带日期列的按月计数;没有日期列时预览行数最多的表
function starterSql(tables,previews,kind){
 const quote=['mysql','doris','hive'].includes(kind)?'`':'"',first=tables[0];
 if(!first)return '';
 if(kind==='sqlite')for(const t of tables){
  const p=previews[t.name];
  const date=(p?.columns||[]).find(c=>{const v=(p.rows||[]).map(r=>r[c]).filter(x=>x!=null&&x!=='');return v.length&&v.every(x=>/^\d{4}-\d{2}-\d{2}/.test(String(x)));});
  if(date){const c=starterName(date,quote);return `SELECT substr(${c},1,7) AS month, count(*) AS n\nFROM ${starterName(t.name,quote)}\nWHERE ${c} IS NOT NULL\nGROUP BY 1 ORDER BY 1`;}
 }
 return `SELECT * FROM ${starterName(first.name,quote)} LIMIT 50`;
}
async function starterFill(id,src){
 const box=document.getElementById(id),seq=STARTER_SEQ[id]=(STARTER_SEQ[id]||0)+1;
 // 使用者写过的内容保留;光标已在框里时也不填,避免和正在输入的内容拼在一起
 const busy=()=>document.activeElement===box||(box.value.trim()&&box.value!==box.dataset.starter);
 if(!box||busy())return;
 const d=await J('/api/conn/tables?src='+encodeURIComponent(src||'demo')).catch(()=>({}));
 const tables=(d.tables||[]).filter(t=>t.rows!==0).sort((a,b)=>(b.rows||0)-(a.rows||0)).slice(0,5),previews={},kind=d.live?String(d.kind||'live'):'sqlite';
 if(kind==='sqlite')await Promise.all(tables.map(async t=>{previews[t.name]=await J(`/api/conn/preview?src=${encodeURIComponent(src||'demo')}&table=${encodeURIComponent(t.name)}`).catch(()=>null);}));
 if(seq!==STARTER_SEQ[id]||busy())return;
 box.value=box.dataset.starter=starterSql(tables,previews,kind);
}
const SPARQL_PREFIX='PREFIX owl: <http://www.w3.org/2002/07/owl#>\nPREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n';
const SPARQL_EXAMPLES={
 classes:'SELECT ?cls ?label WHERE { ?cls a owl:Class . OPTIONAL { ?cls rdfs:label ?label } } LIMIT 50',
 relations:'SELECT ?from ?relation ?to WHERE {\n  ?p a owl:ObjectProperty ; rdfs:domain ?d ; rdfs:range ?r .\n  OPTIONAL { ?p rdfs:label ?relation } OPTIONAL { ?d rdfs:label ?from } OPTIONAL { ?r rdfs:label ?to }\n} LIMIT 50',
 attributes:'SELECT ?object ?attribute ?type WHERE {\n  ?p a owl:DatatypeProperty ; rdfs:domain ?d .\n  OPTIONAL { ?p rdfs:label ?attribute } OPTIONAL { ?p rdfs:range ?type } OPTIONAL { ?d rdfs:label ?object }\n} LIMIT 100',
 counts:'SELECT ?object (COUNT(?p) AS ?n) WHERE {\n  ?p a owl:DatatypeProperty ; rdfs:domain ?d .\n  ?d rdfs:label ?object\n} GROUP BY ?object ORDER BY DESC(?n) LIMIT 50'};
function starterSparql(key){$('#sq_q').value=SPARQL_PREFIX+SPARQL_EXAMPLES[key];}
