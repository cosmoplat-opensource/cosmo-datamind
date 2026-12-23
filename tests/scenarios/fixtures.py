# -*- coding: utf-8 -*-
"""场景回归基准的两个合成库(DR-067)。

两种数据形态各一个小规模的库,构造实际遇到过的问题场景。数据全部合成,名称中性;
「标准答案」由生成数据时直接计算,不经被测代码。

- 多厂多层湖仓:同一实体的多厂副本(表族)、区域编号按工厂复用(租户作用域)、工单号版本重复、
  字典编码按分组复用(码表分组)、两张表的自增 id 碰巧重叠(假关系)、键名与父键不同但代码里写着连接
  (代码契约)、字段含义只写在代码注释里。
- 元数据驱动业务库:设备表按类别装着多种概念(类别拆分)、类型目录里同一编码有已删除行(逻辑删除)、
  计量关系大量引用已不存在的设备(孤儿记录)。
"""
from __future__ import annotations

import io
import random
import sqlite3
import zipfile
from collections import Counter

FACTORIES = [("f1", "t", "F1"), ("f2", "tb", "F2")]
ZONES = [f"Z{i}" for i in range(8)]


def _create(path, tables):
    con = sqlite3.connect(path)
    for name, (ddl, rows) in tables.items():
        con.execute(f'CREATE TABLE "{name}" ({ddl})')
        if rows:
            con.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" * len(rows[0]))})', rows)
    con.commit()
    con.close()


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def shift_metrics(path, same_label=True):
    """同一班次的两个指标可以同名，各区的总量由原始行独立计算。"""
    east, west = [(40,), (50,)], [(11,), (22,)]
    _create(path, {"east_units": ("units INTEGER", east), "west_units": ("units INTEGER", west)})
    metrics = [{"id": "east_total", "name": "班次产量", "table": "east_units"},
               {"id": "west_total", "name": "班次产量" if same_label else "西区产量", "table": "west_units"}]
    for metric in metrics:
        metric.update(measure={"col": "units", "agg": "sum"}, status="certified")
    ir = {"scenario": {"name": "班次"}, "objects": [{"name": m["table"], "id": m["table"], "table": m["table"]}
          for m in metrics], "links": [], "metric_layers": {"atomic": metrics}}
    return ir, {"east_total": sum(x for x, in east), "west_total": sum(x for x, in west)}


def semantic_catalog(path):
    """Name/value data, ambiguous units, a numeric unit code and two role references."""
    rows = [(i, 1 + i % 3, 1 + (i + 1) % 3, f'Metric{i % 20}', float(i), 'USD' if i % 2 else 'EUR')
            for i in range(120)]
    rows.append((120, 1, 2, 'Metric0', 12.0, 'USD'))
    rows.append((121, 1, 2, 'Metric3', 13.0, 0))
    _create(path, {
        'entity': ('id INTEGER PRIMARY KEY, name TEXT', [(i, f'E{i}') for i in range(1, 4)]),
        'facts': ('id INTEGER PRIMARY KEY, first_ref INTEGER REFERENCES entity(id), '
                  'second_ref INTEGER REFERENCES entity(id), fact_name TEXT, fact_value REAL, unit NUMERIC', rows),
        'column_documentation': ('table_name TEXT, column_name TEXT, documentation TEXT',
                                  [('facts', 'fact_value', 'Reported value'), ('missing', 'x', 'Invalid')]),
    })
    return {'db': path, 'proposal': {'objects': [{'name': 'facts', 'table': 'facts'},
                                                {'name': 'entity', 'table': 'entity'}], 'relations': []},
            'questions': ['产量是多少', '能耗趋势'],
            'semantic': {'concepts': [{'name': 'Output', 'aliases': ['产量'], 'table': 'facts',
                                       'column': 'fact_value', 'filter': "fact_name='Metric0'"}],
                         'themes': [{'name': 'Energy', 'aliases': ['能耗'], 'table': 'facts', 'name_col': 'fact_name',
                                     'codes': ['Metric1', 'Metric2', 'Missing']}],
                         'derived': [{'name': 'Twice', 'formula': 'Output * 2', 'uses': ['Output']}]},
            'sql': "SELECT SUM(fact_value) AS n FROM facts WHERE fact_name='Metric0' AND unit='USD'",
            'truth': sum(r[4] for r in rows if r[3] == 'Metric0' and r[5] == 'USD')}


# ── 多厂多层湖仓 ──────────────────────────────────────────────────────

LAKEHOUSE_CODE = {
    "mapper/PassRecordMapper.xml": """<mapper namespace="trace">
<select id="listByLine" resultType="PassVo">
  SELECT t.wd_sn,
         t.wd_zone_sn,                       <!-- 线别ID -->
         z.zone_name AS wd_zone_name,        <!-- 线别名称 -->
         t.wd_order_no                       <!-- 工单号 -->
  FROM t_pass_record t
  LEFT JOIN t_line_zone z ON z.ZONE_ID = t.wd_zone_sn AND z.factory_code = t.factory_code
  LEFT JOIN sys_dict_item d ON d.code = t.wd_side_type AND d.dict_code = 'SIDE_TYPE'
  <where> t.wd_sn = #{sn} </where>
</select>
</mapper>""",
    "vo/PassVo.java": """public class PassVo {
    /**
     * 产品序列号
     */
    private String wdSn;
}""",
}


def lakehouse(path):
    rng = random.Random(7)
    tables = {}
    zone_rows = [(z, f"{fac}线{z[1:]}", fac) for _, _, fac in FACTORIES for z in ZONES]
    tables["dim_line_zone"] = ("zone_id TEXT, zone_name TEXT, factory_code TEXT", zone_rows)
    orders = [f"MO{i:04d}" for i in range(60)]
    order_rows = [(o, f"订单{o}", "2024-12-01 08:00:00") for o in orders]
    order_rows += [(o, f"订单{o}", "2024-12-05 08:00:00") for o in orders[:2]]          # 版本重复:同名再次入仓
    tables["dwd_work_order"] = ("work_order_no TEXT, order_name TEXT, create_time TEXT", order_rows)
    passes, truth = [], Counter()
    for i in range(300):
        fac = "F1" if i < 200 else "F2"
        z = ZONES[rng.randrange(len(ZONES))]
        passes.append((f"S{i:04d}", z, orders[rng.randrange(len(orders))], str(1 + i % 2), fac, "2024-12-06 10:00:00"))
        truth[f"{fac}线{z[1:]}"] += 1
    tables["dwd_pass_record"] = ("sn TEXT, zone_sn TEXT, order_no TEXT, side_type TEXT, factory_code TEXT, create_time TEXT",
                                 passes)
    dict_rows = [("SIDE_TYPE", "1", "正面"), ("SIDE_TYPE", "2", "反面"), ("LANE_TYPE", "1", "单轨"),
                 ("LANE_TYPE", "2", "双轨"), ("DEFECT_FLAG", "0", "合格"), ("DEFECT_FLAG", "1", "不良")]
    tables["sys_dict_item"] = ("dict_code TEXT, code TEXT, name TEXT", dict_rows)
    # 两张毫不相干的表,自增 id 恰好都是 1..30
    tables["dwd_job_log"] = ("id INTEGER, msg TEXT", [(i, "ok") for i in range(1, 31)])
    tables["dim_shift"] = ("id INTEGER, shift_name TEXT", [(i, f"班次{i}") for i in range(1, 31)])
    # 各厂贴源副本:同一实体按「层级_厂区_约定_词根」复制
    for f, conv, _ in FACTORIES:
        tables[f"ods_{f}_{conv}_line_zone"] = ("zone_id TEXT, zone_name TEXT, factory_code TEXT", [])
        tables[f"ods_{f}_{conv}_work_order"] = ("work_order_no TEXT, order_name TEXT, create_time TEXT", [])
        tables[f"ods_{f}_{conv}_pass_record"] = ("sn TEXT, zone_sn TEXT, order_no TEXT, side_type TEXT, factory_code TEXT", [])
        tables[f"ods_{f}_{conv}_item_master"] = ("item_code TEXT, item_name TEXT", [])
        tables[f"ods_{f}_{conv}_proc_route"] = ("route_code TEXT, route_name TEXT", [])
    _create(path, tables)
    return {
        "db": path,
        "code_zip": _zip(LAKEHOUSE_CODE),
        "proposal": {
            "objects": [{"name": "过站", "table": "dwd_pass_record", "kind": "event"},
                        {"name": "线别", "table": "dim_line_zone", "kind": "object"},
                        {"name": "工单", "table": "dwd_work_order", "kind": "object"},
                        {"name": "字典", "table": "sys_dict_item", "kind": "ice"},
                        {"name": "作业日志", "table": "dwd_job_log", "kind": "ice"},
                        {"name": "班次", "table": "dim_shift", "kind": "object"}],
            "relations": [{"source": "过站", "target": "线别", "verb": "发生于"},
                          {"source": "过站", "target": "工单", "verb": "属于", "child_key": "order_no",
                           "parent_key": "work_order_no"},
                          {"source": "过站", "target": "字典", "verb": "使用面别", "child_key": "side_type",
                           "parent_key": "code"},
                          {"source": "作业日志", "target": "班次", "verb": "记录于", "child_key": "id", "parent_key": "id"}]},
        "truth_pass_by_line": dict(truth),
        "expect": {("过站", "线别"): ("verified", "tenant_scoped"), ("过站", "工单"): ("verified", "keep_latest"),
                   ("过站", "字典"): ("verified", "scoped"), ("作业日志", "班次"): ("rejected", None)},
    }


# ── 元数据驱动业务库 ──────────────────────────────────────────────────

def multi_database(path_a, path_b):
    out=[]
    for path,label,count,value in [(path_a,'a',2,7),(path_b,'b',5,31)]:
        _create(path, {'shared_fact': ('id INTEGER PRIMARY KEY, amount INTEGER', [(i,value) for i in range(count)]),
                       'only_'+label: ('id INTEGER PRIMARY KEY', [(1,)])})
        out.append({'db': path, 'source': 'conn_multi_'+label, 'count': count, 'amount': count*value,
                    'own_table': 'only_'+label,
                    'proposal': {'objects': [{'name':'shared_fact','table':'shared_fact','kind':'event'},
                                             {'name':'only_'+label,'table':'only_'+label,'kind':'object'}], 'relations': []}})
    return out

def business(path):
    types = [("EMTR", "电能表", 0), ("EMTR", "电能表", 1), ("FLOW", "液体流量计", 0), ("FLOW", "液体流量计", 1),
             ("INV", "光伏逆变器", 0)]
    devices = [(f"D{i}", "EMTR", "E1" if i % 2 else "E2") for i in range(40)]
    devices += [(f"F{i}", "FLOW", "E1") for i in range(12)] + [(f"V{i}", "INV", "E2") for i in range(8)]
    measure = [(i, 0, f"D{i}", "2") for i in range(20)] + [(100 + i, 0, f"GONE{i}", "2") for i in range(60)]
    tables = {
        "meta_device_type": ("dev_type_code TEXT, dev_type_name TEXT, is_del INTEGER", types),
        "inst_device": ("dev_no TEXT, mete_dev_type_code TEXT, ent_no TEXT", devices),
        "enterprise": ("ent_no TEXT, ent_name TEXT", [("E1", "甲厂"), ("E2", "乙厂")]),
        "measure_relation": ("id INTEGER, rel_obj_type INTEGER, rel_obj_no TEXT, energy_type TEXT", measure),
        # 删除标记用字符:'N' 未删除、'Y' 已删除;「电」有一条已删除的旧行
        "meta_energy_type": ("energy_type TEXT, energy_name TEXT, del_flag TEXT",
                             [("1", "水", "N"), ("2", "电", "N"), ("2", "电", "Y"), ("4", "蒸汽", "N")]),
    }
    _create(path, tables)
    return {
        "db": path,
        "proposal": {
            "objects": [{"name": "计量器具", "table": "inst_device", "kind": "object"},
                        {"name": "器具类型", "table": "meta_device_type", "kind": "ice"},
                        {"name": "企业", "table": "enterprise", "kind": "object"},
                        {"name": "计量关系", "table": "measure_relation", "kind": "ice"},
                        {"name": "能源类型", "table": "meta_energy_type", "kind": "ice"}],
            "relations": [{"source": "计量器具", "target": "器具类型", "verb": "属于类型",
                           "child_key": "mete_dev_type_code", "parent_key": "dev_type_code"},
                          {"source": "计量器具", "target": "企业", "verb": "归属", "child_key": "ent_no", "parent_key": "ent_no"},
                          {"source": "计量关系", "target": "计量器具", "verb": "引用", "child_key": "rel_obj_no",
                           "parent_key": "dev_no"},
                          {"source": "计量关系", "target": "能源类型", "verb": "计量能源", "child_key": "energy_type",
                           "parent_key": "energy_type"}]},
        "truth_devices_by_type": {"电能表": 40, "液体流量计": 12, "光伏逆变器": 8},
        "truth_measures_by_energy": {"电": len(measure)},
        "expect": {("计量器具", "器具类型"): ("verified", "soft_delete"), ("计量器具", "企业"): ("verified", None),
                   ("计量关系", "计量器具"): ("candidate", None), ("计量关系", "能源类型"): ("verified", "soft_delete")},
    }


def merge_contract(path):
    """DR-158: scoped data plus an out-of-scope table, with independent truth."""
    rows = [(1, 10), (2, 20), (3, 30)]
    _create(path, {'customers': ('id INTEGER PRIMARY KEY, amount REAL', rows),
                   'outsiders': ('id INTEGER', [(9,)])})
    return {'db': path, 'question': 'customers有多少条记录', 'truth': len(rows),
            'sql': 'SELECT COUNT(*) AS n FROM customers',
            'invalid_sql': 'SELECT COUNT(*) AS n FROM outsiders',
            'ir': {'objects': [{'id': 'customer', 'name': 'customers', 'table': 'customers'}],
                   'relations': []}}


def governed_orders(path):
    """Two colliding ID sequences and one nullable margin, expected values set here."""
    _create(path,{
        "orders":("id INTEGER PRIMARY KEY,amount REAL,state TEXT,margin REAL",[(1,100,"done",25),(2,60,"open",None)]),
        "work_orders":("id INTEGER PRIMARY KEY,qty INT",[(1,10),(2,34)])})
    return {"db":path,"question":"已交付金额是多少","delivered":100,"total":160,
            "contract":{"name":"已交付金额","table":"orders","measure":{"col":"amount","agg":"sum"},
                        "filters":[{"col":"state","op":"=","value":"done"}],"status":"certified","certified_by":"复核人"}}

def product_line_orders(path):
    """One product line. Unshipped order has no actual margin. One zero denominator."""
    _create(path, {
        "fact_sales_order": ("order_id INTEGER PRIMARY KEY, prod_id INT, amount REAL, gross_profit_actual REAL, status TEXT, "
                             "order_date TEXT",
                             [(1,1,100,35,"delivered","2025-05-01"),(2,1,100,None,"undelivered","2026-01-01"),
                              (3,2,0,0,"delivered","2026-01-01")]),
        "dim_product": ("prod_id INTEGER PRIMARY KEY, prod_line_id INT",[(1,10),(2,20)]),
        "dim_product_line": ("prod_line_id INTEGER PRIMARY KEY, prod_line_name TEXT",[(10,"A"),(20,"B")])})
    # 指标与统计范围按本体登记(DR-204):毛利率有实际、标准两种算法,订单范围没有默认项,问题未说清时先确认
    orders=[{"name":"全部订单","synonyms":["全部"],"filters":[]},
            {"name":"已交付订单","synonyms":["已交付"],"filters":[{"col":"status","op":"=","value":"delivered"}]}]
    base={"table":"fact_sales_order","time":{"col":"order_date","grain":"month"}}
    margin={**base,"unit":"%","family":"毛利率","scopes":orders}
    ir={"objects":[{"name":t,"id":t,"table":t,**({"cn":"产品线"} if t=="dim_product_line" else {})}
                   for t in ("fact_sales_order","dim_product","dim_product_line")],
        "links":[{"source":left,"target":right,"status":"verified","evidence":{"child_key":k,"parent_key":k}}
                 for left,right,k in [("fact_sales_order","dim_product","prod_id"),
                                       ("dim_product","dim_product_line","prod_line_id")]],
        "metric_layers":{"atomic":[
            {**base,"id":"sales","name":"销售额","unit":"元","measure":{"col":"amount","agg":"sum"},
             "scopes":[{**orders[0],"default":True},orders[1]]},
            {**margin,"id":"margin_actual","name":"实际毛利率",
             "measure":{"col":"gross_profit_actual","agg":"ratio","denominator":"amount","basis":"销售订单"}},
            {**margin,"id":"margin_standard","name":"标准毛利率",
             "measure":{"col":"gross_profit_standard","agg":"ratio","denominator":"amount","basis":"销售订单"}}]}}
    return {"db":path,"ir":ir,"all":200,"delivered":100,"margin_pct":35}


def governance_cycle(path):
    """含订单号和汇总金额两列，用于分别验证标识字段和金额依赖。"""
    """Shared term in two domains. The downstream table contains a plausible but stale total."""
    _create(path, {
        "raw_lines": ("amt REAL, state TEXT", [(30,"done"), (None,"done")]),
        "summary": ("id INT, total REAL", [(21, 85)]),
        "jobs": ("id INT, qty INT", [(37, 4)]),
    })
    return {"db":path, "term":"单号", "job_id":37, "after_repair":85,
            "sales_question":"已交付订单金额总计", "recovered_amount":55,
            "mapping":"SELECT SUM(amt) AS total FROM raw_lines WHERE state='done'"}


class _MySQLCursor:
    def __init__(self, source):
        self.source, self.description, self.rows = source, None, []

    def execute(self, sql, args=None):
        if sql.upper().startswith("SET"):
            return
        con, shown = self.source.con, self.source.aliases
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        columns = [(shown.get(t, t), r) for t in names for r in con.execute(f"PRAGMA table_info({t})")]
        if "information_schema.TABLES" in sql:
            self.description = [("t",), ("n",), ("c",)]
            self.rows = [(shown.get(t, t), self.source.estimates.get(t, 0), "") for t in names]
        elif "COLLATION_NAME" in sql:
            self.description = [("t",), ("c",), ("co",)]
            self.rows = [(t, r[1], self.source.collation if r[2].upper() == "TEXT" else None) for t, r in columns]
        elif "information_schema.COLUMNS" in sql:
            self.description = [("t",), ("c",), ("ty",), ("k",), ("cm",)]
            self.rows = [(t, r[1], r[2], "PRI" if r[5] else "", "") for t, r in columns]
        elif "information_schema.KEY_COLUMN_USAGE" in sql:
            if self.source.foreign_keys is None:
                raise RuntimeError("denied")
            self.description = [("t",), ("n",), ("c",), ("rt",), ("rc",)]
            self.rows = list(self.source.foreign_keys)
        else:
            if any(f"`{t}`" in sql for t in self.source.fail):
                raise RuntimeError("timeout")
            for stored, name in shown.items():
                sql = sql.replace(f"FROM `{name}`", f"FROM `{stored}`")
            cur = con.execute(sql)
            self.description, self.rows = cur.description, cur.fetchall()

    def fetchall(self):
        return list(self.rows)

    def close(self):
        pass


class MySQLSource:
    """用 SQLite 冒充的 MySQL 源库,供只读抽样使用。estimates 是源库报出的估计行数,foreign_keys 为 None 表示没有权限读外键声明。

    aliases:{建表用的名字: 源库报出的表名},用来表示只差大小写的两张表(SQLite 自己建不出来);collation 是文本列的排序规则。"""

    def __init__(self, tables, estimates, foreign_keys=(), fail=(), aliases=None, collation="utf8mb4_0900_ai_ci"):
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        for name, (ddl, rows) in tables.items():
            self.con.execute(f"CREATE TABLE {name} ({ddl})")
            self.con.executemany(f"INSERT INTO {name} VALUES ({','.join('?' * len(rows[0]))})", rows)
        self.estimates, self.foreign_keys, self.fail = estimates, foreign_keys, set(fail)
        self.aliases, self.collation = aliases or {}, collation

    def cursor(self):
        return _MySQLCursor(self)

    def close(self):
        pass


def sampled_source(path):
    """外部库只读抽样后的数据源(DR-224)。标准答案取自源库全量数据。

    - 客户、订单都超过抽样上限,各取最新的行:订单引用的客户大多不在本地,源库声明了外键;
    - 设备表估计行数偏小,全量导出触顶;本地设备编号唯一,全量上有旧版本重复——抽样上成立、全量上不成立的假关系;
    - 区域表估计行数偏大,实际已经取全;
    - 订单还按商品编码引用商品表的唯一列(不是主键),有的编码大小写不同,源库按不区分大小写比较;
    - 发货按「订单号 + 行号」引用订单行:只按订单号关联,金额会变成三倍。"""
    import ext_sample
    rnd = random.Random(224)
    tables = {
        "customer": ("id INTEGER PRIMARY KEY, customer_name TEXT", [(i, f"客户{i}") for i in range(1, 301)]),
        "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER, sku TEXT",
                   [(i, rnd.randint(1, 300), 10, f"{'s' if i % 7 == 0 else 'S'}{i % 5 + 1}") for i in range(1, 401)]),
        "device": ("id INTEGER PRIMARY KEY, device_no TEXT", [(i, f"D{i if i > 60 else i + 60:04d}") for i in range(1, 161)]),
        "alarm": ("id INTEGER PRIMARY KEY, device_no TEXT", [(i, f"D{rnd.randint(61, 160):04d}") for i in range(1, 81)]),
        "region": ("id INTEGER PRIMARY KEY, region_name TEXT", [(i, f"区域{i}") for i in range(1, 41)]),
        "store": ("id INTEGER PRIMARY KEY, region_id INTEGER", [(i, rnd.randint(1, 40)) for i in range(1, 61)]),
        "product": ("id INTEGER PRIMARY KEY, sku TEXT", [(i, f"S{i}") for i in range(1, 6)]),
        "order_line": ("order_id INTEGER, line_no INTEGER, PRIMARY KEY (order_id, line_no)", [(o, n) for o in range(1, 31) for n in (1, 2, 3)]),
        "shipment": ("id INTEGER PRIMARY KEY, order_id INTEGER, line_no INTEGER, amount INTEGER",
                     [(o * 10 + n, o, n, 100) for o in range(1, 31) for n in (1, 2, 3)]),
    }
    source = MySQLSource(tables, {"customer": 310, "orders": 390, "device": 90, "alarm": 80, "region": 48, "store": 60},
                         [("orders", "fk_customer", "customer_id", "customer", "id"), ("orders", "fk_product", "sku", "product", "sku"),
                          ("shipment", "fk_line", "order_id", "order_line", "order_id"), ("shipment", "fk_line", "line_no", "order_line", "line_no")])
    ext_sample.sample(ext_sample.open_readonly(source), path, full=100, sample_rows=50)

    def full(sql):
        return source.con.execute(sql).fetchone()[0]
    rel = lambda s, t, ck, pk: {"source": s, "target": t, "verb": "关联", "child_key": ck, "parent_key": pk}      # noqa: E731
    return {"db": path, "orders": full("SELECT COUNT(*) FROM orders"), "stores": full("SELECT COUNT(*) FROM store"),
            "shipped": full("SELECT SUM(amount) FROM shipment"),
            "device_no_unique": full("SELECT COUNT(*) = COUNT(DISTINCT device_no) FROM device"),
            "proposal": {"objects": [{"name": t, "cn": cn, "table": t, "kind": "object"} for t, cn in (
                ("customer", "客户"), ("orders", "订单"), ("device", "设备"), ("alarm", "告警"), ("region", "区域"), ("store", "门店"),
                ("product", "商品"), ("order_line", "订单行"), ("shipment", "发货"))],
                "relations": [rel("orders", "customer", "customer_id", "id"), rel("alarm", "device", "device_no", "device_no"),
                              rel("store", "region", "region_id", "id")]},
            "expect": {("orders", "customer"): ("verified", None), ("alarm", "device"): ("candidate", None),
                       ("store", "region"): ("verified", None), ("orders", "product"): ("verified", None),
                       ("shipment", "order_line"): ("verified", None)}}
