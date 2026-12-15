#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体关系表投影（DR-049）。

从本体中间表示（IR）生成 SQLite 数据库或 SQL 脚本，供报表和指标服务查询。
投影只读。对象、关系和指标的变更统一通过本体编辑接口写入 IR，再重新导出。

关系表与 OWL 导出项的对应关系如下。
  ont_object      ← owl:Class(含 BFO 上层归类、IOF-AV 注释:定义/正例/反例/成熟度)
  ont_attribute   ← owl:DatatypeProperty(字段级)
  ont_relation    ← owl:ObjectProperty(含 founded_relation 接地与时间指标)
  ont_metric      ← skos:Concept 指标(分层:atomic/derived/composite;DR-054 起带契约列与状态,
                    v_consumable_metric 只出 verified/certified 且可编译的指标)
  ont_evidence    ← 关系的证据明细(裁决规则:子键/父键/重叠率/来源)——OWL 侧以注释承载,
                    关系型侧单列一表,便于按证据强度过滤

投影只读取 IR，按原顺序导出，保留证据和审核状态。
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import ir_shape
import cq_check
import metric_contract

SCHEMA = """
CREATE TABLE ont_object (
  obj_id        TEXT PRIMARY KEY,   -- IR 对象键
  name          TEXT NOT NULL,      -- 英文/技术名
  cn            TEXT,               -- 中文业务名
  kind          TEXT,               -- object/event/asset/role
  bfo           TEXT,               -- BFO 上层范畴
  bound_table   TEXT,               -- 绑定的物理表
  pk            TEXT,
  definition    TEXT,               -- 属加种差定义
  is_primitive  INTEGER NOT NULL DEFAULT 0,
  example       TEXT,
  counter_example TEXT,
  maturity      TEXT,               -- Provisional/Released...
  is_candidate  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE ont_object_table (
  obj_id TEXT NOT NULL,
  table_name TEXT NOT NULL,
  PRIMARY KEY (obj_id, table_name)
);
CREATE TABLE ont_attribute (
  obj_id     TEXT NOT NULL,
  col        TEXT NOT NULL,
  cn         TEXT,
  data_type  TEXT,
  sources    TEXT,                  -- 证据来源(逗号分隔)
  PRIMARY KEY (obj_id, col)
);
CREATE TABLE ont_relation (
  rel_id        INTEGER PRIMARY KEY,
  source_obj    TEXT NOT NULL,
  target_obj    TEXT NOT NULL,
  verb          TEXT,               -- 业务动词(中文)
  founded_relation TEXT,            -- 接地到的 IOF/BFO 有根据关系
  temporal      TEXT,               -- atAllTimes/atSomeTime
  status        TEXT NOT NULL,      -- verified/asserted/inferred/candidate/gap
  is_candidate  INTEGER NOT NULL DEFAULT 0,
  note          TEXT,
  relation_ref  TEXT NOT NULL,
  role          TEXT,
  semantic_status TEXT,
  usable        INTEGER NOT NULL
);
CREATE TABLE ont_evidence (
  rel_id     INTEGER NOT NULL,
  child_key  TEXT,
  parent_key TEXT,
  overlap    REAL,                  -- 取值重叠率(%)
  sources    TEXT,
  PRIMARY KEY (rel_id)
);
CREATE TABLE ont_metric (
  metric_id  TEXT PRIMARY KEY,
  layer      TEXT NOT NULL,         -- atomic/derived/composite
  name       TEXT NOT NULL,
  type       TEXT,
  descr      TEXT,
  bound_table TEXT,
  value_col  TEXT,
  unit       TEXT,
  is_candidate INTEGER NOT NULL DEFAULT 0,
  status     TEXT NOT NULL DEFAULT 'candidate',  -- candidate/verified/certified/deprecated(DR-054)
  entity     TEXT,                  -- 绑定的本体对象
  agg        TEXT,                  -- sum/count/count_distinct/avg/min/max;旧形状为空
  filters    TEXT,                  -- JSON 数组
  time_col   TEXT,
  grains     TEXT,                  -- 逗号分隔
  dimensions TEXT,                  -- 逗号分隔(绑定表自身列)
  compiled_sql TEXT,                -- 契约编译出的标量 SQL(只读派生,不回写)
  certified_by TEXT,
  measure_json TEXT,
  suspension TEXT
);
CREATE VIEW v_consumable_metric AS
  SELECT metric_id, layer, name, bound_table, agg, compiled_sql, status
  FROM ont_metric WHERE status IN ('verified','certified') AND compiled_sql IS NOT NULL AND suspension IS NULL;
CREATE VIEW v_verified_join AS
  SELECT r.source_obj, so.bound_table AS source_table, e.child_key,
         r.target_obj, tv.bound_table AS target_table, e.parent_key,
         e.overlap, r.verb, r.founded_relation
  FROM ont_relation r
  JOIN ont_evidence e ON e.rel_id = r.rel_id
  LEFT JOIN ont_object so ON so.obj_id = r.source_obj
  LEFT JOIN ont_object tv ON tv.obj_id = r.target_obj
  WHERE r.usable = 1 AND length(trim(e.child_key)) > 0 AND length(trim(e.parent_key)) > 0
    AND so.bound_table IS NOT NULL AND tv.bound_table IS NOT NULL;
"""


def _s(v):
    """None → None;其余转字符串(sqlite 不接受 dict/list)。"""
    if v is None:
        return None
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return str(v)


def project(ir, con):
    """把 IR 投影进已打开的 sqlite 连接。返回各表行数。确定性:按 IR 原序写入。"""
    con.executescript(SCHEMA)
    objs = ir.get("objects") or []
    n_attr = 0
    for o in objs:
        if not isinstance(o, dict):
            raise ValueError("本体对象必须为字典")
        oid = _s(o.get("id") or o.get("name"))
        con.executemany("INSERT INTO ont_object_table VALUES (?,?)", [(oid, t) for t in ir_shape.table_bindings(o)])
        con.execute(
            "INSERT OR REPLACE INTO ont_object VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid, _s(o.get("name")), _s(o.get("cn")), _s(o.get("kind")), _s(o.get("bfo")),
             _s(ir_shape.single_table(o)) or None, _s(o.get("pk")), _s(o.get("definition")),
             1 if o.get("isPrimitive") else 0, _s(o.get("example")), _s(o.get("counterExample")),
             _s(o.get("maturity")), 1 if o.get("candidate") else 0))
        for a in (o.get("attrs") or []):
            con.execute("INSERT OR REPLACE INTO ont_attribute VALUES (?,?,?,?,?)",
                        (oid, _s(a.get("col")), _s(a.get("cn")), _s(a.get("type")),
                         _s(a.get("sources"))))
            n_attr += 1

    links = list(ir_shape.bound_relations(ir))
    n_ev = 0
    for i, l in enumerate(links, 1):
        con.execute("INSERT OR REPLACE INTO ont_relation VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i, _s(l.get("source")), _s(l.get("target")), _s(l.get("verb")),
                     _s(l.get("founded_relation")), _s(l.get("temporal")),
                     _s(l.get("status")) or "candidate",
                     1 if l.get("candidate") else 0, _s(l.get("note")),
                     ir_shape.relation_key(l), ir_shape.rel_role(l),
                     _s(l.get("semantic_status") or l.get("semantic")), int(cq_check.relation_is_strong(l))))
        ev = l.get("evidence") or {}
        if ev:
            ovv = ev.get("overlap")
            con.execute("INSERT OR REPLACE INTO ont_evidence VALUES (?,?,?,?,?)",
                        (i, _s(ev.get("child_key")), _s(ev.get("parent_key")),
                         float(ovv) if isinstance(ovv, (int, float)) else None,
                         _s(ev.get("sources"))))
            n_ev += 1

    n_metric = 0
    for layer, rows in (ir.get("metric_layers") or {}).items():
        for m in (rows or []):
            ms, tm = (m.get("measure") or {}), (m.get("time") or {})
            compiled = ""
            if ms.get("agg") and m.get("table"):
                try:
                    compiled = metric_contract.compile_sql(m)
                except (ValueError, ImportError):
                    compiled = ""
            con.execute("INSERT INTO ont_metric VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (_s(m.get("id") or m.get("name")), _s(layer), _s(m.get("name")), _s(m.get("type")),
                         _s(m.get("desc")), _s(m.get("table")), _s(m.get("value_col")),
                         _s(m.get("unit")), 1 if m.get("candidate") else 0,
                         _s(m.get("status")) or "candidate", _s(m.get("entity")), _s(ms.get("agg")),
                         _s(m.get("filters")) if m.get("filters") else None, _s(tm.get("col")),
                         _s(tm.get("grain")), _s(m.get("dimensions")), compiled or None,
                         _s(m.get("certified_by")), _s(ms), metric_contract.suspension(m) or None))
            n_metric += 1
    con.commit()
    return {"ont_object": len(objs), "ont_attribute": n_attr,
            "ont_relation": len(links), "ont_evidence": n_ev, "ont_metric": n_metric}


def project_to_file(ir, path):
    """先写入临时库，成功关闭数据库后再原子替换目标文件。"""
    destination = Path(path)
    with TemporaryDirectory(dir=destination.parent) as directory:
        staging = Path(directory) / "projection.db"
        with closing(sqlite3.connect(staging)) as con:
            counts = project(ir, con)
        os.replace(staging, destination)
    return counts


def project_to_sql(ir):
    """投影为纯 SQL 文本(DDL + INSERT),供导入 MySQL/PG 等非 sqlite 下游。"""
    with closing(sqlite3.connect(":memory:")) as con:
        project(ir, con)
        return "\n".join(con.iterdump())


if __name__ == "__main__":
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else "workdir/demo_ir.json"
    out = sys.argv[2] if len(sys.argv) > 2 else "workdir/semantic_layer.db"
    ir = json.loads(Path(src).read_text(encoding="utf-8"))
    print(json.dumps(project_to_file(ir, out), ensure_ascii=False), "→", out)
