#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""关系数据裁决(DR-260):把模型提议的对象和关系逐条对照真实数据,给出 verified / candidate 和证据。

RelationAdjudicator.run() 按顺序执行:对象归一 → 注释与绑定修正 → 语义复审 → 逐条关系取证 → 声明外键 → 诊断。
每条关系的取证状态放在 _Pair 里,依次尝试单列键、角色键、复合键、类别作用域键。
语义复审要调用大模型,由调用方以函数传入;本模块不依赖智能体引擎和 Web 层。
"""
import collections
import re
import sqlite3
import time
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

import code_contracts
import content_quality
import dao_core
import declared_fk
import key_links
import ontology_grounding
import runtime_join
from data_catalog import qi
from key_values import (_code_like, _column_comments, _comment_core, _poly_condition, _scoped_evidence, _scoped_key,
                        _table_comments)
from sqlite_evidence import relation_signals
from srv_context import ro_connect
from srv_state import _safe_ident

EVIDENCE_SECONDS = 60           # 整次裁决的取证时限
MAX_SIGNAL_CACHE = 4096
MAX_QUERY_ERRORS = 100


def _text(value):
    return (value or "").strip()


@dataclass
class _Pair:
    """一条关系的取证过程:两端的表与列、模型给的键提示、到目前为止的最佳尝试和结论。"""
    proposal: dict
    source: str
    target: str
    role: str
    child_table: str | None
    parent_table: str | None
    child_cols: list = field(default_factory=list)
    parent_cols: list = field(default_factory=list)
    parent_pk: list = field(default_factory=list)
    status: str = "candidate"
    overlap: float | None = None
    note: str = "LLM 提议·待取证"
    evidence: dict | None = None            # 最佳尝试也留结构化证据,不只给 verified 留痕
    best: tuple | None = None               # (重叠率, 状态, 理由, 证据)
    best_single: tuple | None = None        # 同上,只看单列键
    probed: bool = False                    # 至少有一对候选键取到了统计信号
    saw_rows: bool = False

    @property
    def child_hint(self):
        return str(self.proposal.get("child_key") or "").strip()

    @property
    def parent_hint(self):
        return str(self.proposal.get("parent_key") or "").strip()

    def verify(self, overlap, note, evidence):
        self.status, self.overlap, self.note, self.evidence = "verified", overlap, note, evidence

    def saw(self, signal):
        """记下这次取数有没有结果;子列没有非空取值时返回 False。"""
        if signal is not None:
            self.probed, self.saw_rows = True, self.saw_rows or bool(signal["child_distinct"])
        return bool(signal and signal["child_distinct"])


class RelationAdjudicator:
    """产出与 ir_to_graph 兼容的 IR(objects 带 kind/table/attrs;relations 带 status)。

    base_ir:继续构建时的基础本体。提示词要求模型沿用基础本体对象的原 name,因此基础本体对象
    也是合法的关系端点——它们不在本轮 objects 里重复产出(合并时基础本体自会保留),
    表若也在本轮数据源中则照常数据裁决,否则留 candidate 并注明跨源待取证。"""

    def __init__(self, db, extracted, ev, base_ir=None, semantic_review=None, action_types=()):
        self.db, self.extracted, self.ev, self.base_ir = db, extracted, ev, base_ir
        self.semantic_review = semantic_review
        self.registered_actions = {str(item.get("id")): item for item in action_types if item.get("id")}
        self.tab_cols = ev["tab_cols"]
        self.real_table = {t.lower(): t for t in self.tab_cols}
        # 列名在多少张表里出现:同名而父表并不拥有的共享列(模板列 legacy_code、明细表里的 order_id)不算键名依据(DR-074)
        self.col_freq = collections.Counter(c.lower() for cols in self.tab_cols.values() for c, _ in cols)
        self.affixes = key_links.local_affixes(self.tab_cols)
        self.objects: list = []
        self.relations: list = []
        self.table_of: dict = {}                 # 对象名 → 真实表
        self.base_only: dict = {}                # 基础本体对象名 → 其绑定表(可能不在本轮数据源)
        self.valid: set = set()                  # 合法的关系端点
        self.categories: dict = {}
        self.con: Any = None
        self.deadline = 0.0
        self.primary_keys: dict = {}
        self.query_errors: list = []
        self.registry_cache: dict = {}
        self.signal_cache: dict = {}
        self.value_cache: dict = {}              # 本次裁决内的取值缓存(多态、取值形态、作用域编码共用)
        self.ungrounded = {"both": 0, "one": 0}  # 关系两端未绑真实表的计数,用于解释无法裁决的原因
        self.cross_source = 0                    # 端点来自基础本体、其表不在本轮数据源
        self.no_data = 0                         # 两端有表但键列无任何非空取值(只有表结构的来源)

    def run(self, name):
        self._collect_objects()
        self._apply_comments()
        self._rebind_duplicates()
        self._collect_endpoints()
        dropped = self._dropped_endpoints()
        semantic = self._review_semantics()
        self._connect()
        try:
            self._load_primary_keys()
            self._adjudicate_relations()
            if self.con:
                declared_fk.apply(self.con, {"objects": self.objects, "relations": self.relations},
                                  self.record_query_error)
        finally:
            if self.con:
                self.con.close()
        self._apply_semantics(semantic)
        return {"scenario": {"name": name, "style": "multimodal-llm(多源LLM抽取+关系数据验证)",
                             "object_count": len(self.objects), "relation_count": len(self.relations),
                             "query_errors": self.query_errors,
                             "adjudication_diagnostics": self._diagnostics(dropped),
                             "evidence": {"tables": len(self.tab_cols), "docs": self.ev["n_docs"],
                                          "refs": self.ev["refs"]}},
                "objects": self.objects, "relations": self.relations}

    # ── 对象 ────────────────────────────────────────────────────────
    def _collect_objects(self):
        """归一对象:绑定真实表则补 attrs/field_count;非表对象标 candidate。"""
        seen = set()
        for proposal in self.extracted.get("objects", []):
            nm = _text(proposal.get("name"))
            if not nm or nm in seen:
                continue        # LLM 可能重复同名对象,去重防图谱节点 id 冲突
            seen.add(nm)
            obj = self._object(nm, proposal)
            self.objects.append(obj)
            if obj["table"]:
                self.table_of[nm] = obj["table"]

    def _object(self, nm, o):
        tb = o.get("table")
        real = self.real_table.get((tb or "").lower()) or self.real_table.get(nm.lower())
        attrs = [{"col": c, "cn": "", "type": ty} for c, ty in self.tab_cols.get(real, [])] if real else []
        raw_kind = o.get("kind") if o.get("kind") in content_quality.VALID_KINDS else "object"
        kind, kind_reason = content_quality.normalize_kind(
            raw_kind, name=nm, cn=o.get("cn"), table=real or tb, definition=o.get("definition"))
        defn = _text(o.get("definition"))
        if content_quality.definition_conflicts(defn, kind):
            defn = ""
        example = _text(o.get("example"))
        # 表结构只描述字段，不能证明某个业务实例真实存在。实例仅可从用户上传的
        # 文档原文逐字定位，避免把表注释或模型补写内容误标为“已观察事实”。
        example_source = content_quality.locate_example(
            example, (("uploaded_documents", self.ev.get("docs") or ""),)) if example else None
        # 证据来源(IOF-AV provenance):绑定的真实表为 directSource;文档抽取依据入 adaptedFrom
        ev_src = _text(o.get("evidence"))
        doc_src = [ev_src] if (ev_src and not real) else []
        obj = {"name": nm, "cn": o.get("cn") or nm, "kind": kind,
               "table": real, "tables": [real] if real else [], "field_count": len(attrs),
               "attrs": attrs, "candidate": (not bool(real)) if kind != "action" else True,
               "indicators": [], "evidence": {"sources": [ev_src] if ev_src else []},
               "remark": ev_src,
               # ── IOF-AV 机读注释(借鉴 Industrial Ontology Foundry)──
               "bfo": ontology_grounding.KIND_DEFAULTS.get(kind, "MaterialEntity"),
               # 当前构建器不生成必要且充分条件，因此不论是否有自然语言定义均属原始类。
               "definition": defn, "isPrimitive": True,
               "example": example if example_source else "",
               "counterExample": _text(o.get("counterExample")),
               "maturity": "Provisional",                              # 新建产物默认临时,经审可升 Released
               "provenance": {"directSource": real, "adaptedFrom": doc_src, "excerptedFrom": None}}
        obj["definition_status"] = ("model_proposed_pending_review" if defn else
                                    "withheld_kind_conflict" if _text(o.get("definition")) else "missing")
        obj["example_provenance"] = ({"status": "observed", "source": example_source,
                                      "reported_source": _text(o.get("example_source"))}
                                     if example_source else
                                     {"status": "withheld_no_source", "note": "未能在输入证据中逐字定位"})
        if obj["counterExample"]:
            obj["counterexample_status"] = "illustrative_pending_review"
        if kind_reason:
            obj["kind_review"] = {"original": raw_kind, "normalized": kind,
                                  "rule": kind_reason, "status": "deterministic_normalization"}
        if kind == "action":
            self._bind_action(obj, str(o.get("action_id") or "").strip(), ev_src)
        return obj

    def _bind_action(self, obj, proposed_id, requirement):
        registered = self.registered_actions.get(proposed_id)
        obj["action_id"] = proposed_id if registered else ""
        obj["action_spec"] = {
            "action_id": proposed_id if registered else "",
            "execution_mode": "decision_capture" if registered else "unbound_candidate",
            "real_writeback": False,
            "connector_status": "not_connected",
            "invocable": bool(registered and registered.get("enabled") is not False),
            "binding_status": "candidate",
            "source_requirement": requirement,
        }

    def _apply_comments(self):
        """DR-072 库里的字段注释补到对象属性上,问数召回与生成 SQL 才看得到字段含义;库表注释作对象别名。
        模型起的中文名与注释毫无共同字时标记待确认(不改名,模型的措辞常比注释规范)。"""
        self.column_comments = _column_comments(self.db)
        if self.column_comments:
            for o in self.objects:
                for a in o.get("attrs") or []:
                    c = self.column_comments.get((o.get("table"), a.get("col")))
                    if c and not a.get("cn"):
                        a["cn"], a["cn_source"] = c, "库表注释"
        table_comments = _table_comments(self.db)
        for o in self.objects:
            cm = _comment_core(table_comments.get(o.get("table") or "", ""))
            if not cm:
                continue
            have = [str(a) for a in o.get("aliases") or []]
            if cm != o.get("cn") and cm not in have:
                o["aliases"] = have + [cm]
            if o.get("cn") and not (set(_comment_core(o["cn"])) & set(cm)):
                o["cn_review"] = {"original": o["cn"], "table_comment": table_comments.get(o["table"]),
                                  "status": "pending_review", "reason": "中文名与库表注释没有共同字,请确认"}

    def _rebind_duplicates(self):
        """DR-070 重复绑定改绑:本轮表不全时,模型会把「企业」与「企业调研记录」都绑到调研表;
        两个对象绑同一张表、其中一个的名称恰是库里另一张未绑定表的核心名,就改绑过去(数据裁决用全库,不受本轮范围限制)。"""
        bound: dict = {}
        for o in self.objects:
            if o.get("table"):
                bound[o["table"]] = bound.get(o["table"], 0) + 1
        for o in self.objects:
            old = o.get("table")
            if not old or bound.get(old, 0) < 2 or key_links.binding_score(o["name"], old) >= 2:
                continue
            exact = [x for x in self.tab_cols if x not in bound and key_links.binding_score(o["name"], x) == 2]
            if len(exact) != 1:
                continue
            new = exact[0]
            o.update({"rebound_from": old, "table": new, "tables": [new],
                      "attrs": [{"col": c, "cn": self.column_comments.get((new, c), ""), "type": ty}
                                for c, ty in self.tab_cols.get(new, [])]})
            o["field_count"] = len(o["attrs"])
            o["provenance"] = {**(o.get("provenance") or {}), "directSource": new}
            self.table_of[o["name"]] = new
            bound[old] -= 1
            bound[new] = 1

    def _collect_endpoints(self):
        self.valid = {o["name"] for o in self.objects}
        self.categories = {o["name"]: o["bfo"] for o in self.objects}
        for bo in (self.base_ir or {}).get("objects", []) or []:
            bn = _text(bo.get("name"))
            if bn and bn not in self.valid:
                self.base_only[bn] = bo.get("table") or ""
                self.categories[bn] = bo.get("bfo") or ontology_grounding.KIND_DEFAULTS.get(bo.get("kind"),
                                                                                           "MaterialEntity")
                real = self.real_table.get(self.base_only[bn].lower()) if self.base_only[bn] else None
                if real:
                    self.table_of[bn] = real
        self.valid |= set(self.base_only)

    def _dropped_endpoints(self):
        return [f"{_text(r.get('source'))}→{_text(r.get('target'))}" for r in self.extracted.get("relations", [])
                if _text(r.get("source")) not in self.valid or _text(r.get("target")) not in self.valid]

    # ── 语义复审 ────────────────────────────────────────────────────
    def _review_semantics(self):
        """三级控制环第二级先做 schema 语义复审。它只生成软标注,不裁剪提议,因此后续数据裁决
        仍会完整执行并可揭示「语义存疑但数据确实见证」的争议样本。"""
        inputs, seen = [], set()
        for proposal in self.extracted.get("relations", []):
            s, t = _text(proposal.get("source")), _text(proposal.get("target"))
            if not s or not t or s == t or s not in self.valid or t not in self.valid or (s, t) in seen:
                continue
            seen.add((s, t))
            inputs.append({"source_concept": s, "target_concept": t, "verb": proposal.get("verb") or "关联"})
        return self.semantic_review(inputs) if inputs and self.semantic_review else None

    def _apply_semantics(self, semantic):
        """数据证据与语义裁定分轴保存。语义 fail 不抹掉可回放的数据证据，但 CQ/发布检查
        不再把这类 disputed 边当成强业务路径；离线记 not_reviewed，不臆造通过。"""
        for rel in self.relations:
            v = (semantic or {}).get((rel["source_concept"], rel["target_concept"]))
            rel["semantic"] = "pass" if v is True else ("fail" if v is False else "skipped")
            rel["semantic_status"] = ("model_supported" if v is True else
                                      ("disputed" if v is False else "not_reviewed"))
            if v is False and rel["status"] == "verified":
                rel["note"] += ";语义评审存疑(数据证据成立但不得用于验收问题的强路径,须人审)"

    # ── 取数 ────────────────────────────────────────────────────────
    def record_query_error(self, operation, table="", column="", exc=None):
        if len(self.query_errors) < MAX_QUERY_ERRORS:
            self.query_errors.append({"operation": operation, "table": str(table)[:120],
                                      "column": str(column)[:120],
                                      "error_type": type(exc).__name__ if exc else "invalid_identifier"})

    def _connect(self):
        try:
            self.con = ro_connect(self.db)
            self.con.execute("BEGIN")
            self.deadline = time.monotonic() + EVIDENCE_SECONDS
            self.con.set_progress_handler(lambda: int(time.monotonic() > self.deadline), 10000)
        except Exception as exc:
            self.record_query_error("connect", exc=exc)
            if self.con:
                self.con.close()
                self.con = None

    def _load_primary_keys(self):
        """声明主键感知(Burr-Mondial 发现:自然键 schema 的父键不叫 *_id,须查 PK;企业 *_id 命名此前掩盖了该盲区)。"""
        if not self.con:
            return
        for table in {o.get("table") for o in self.objects if o.get("table")}:
            safe = _safe_ident(table)
            self.primary_keys[table] = []
            if not safe:
                self.record_query_error("table_info", table)
                continue
            try:
                self.primary_keys[table] = [r[1] for r in self.con.execute(f'PRAGMA table_info("{safe}")') if r[5]]
            except Exception as exc:
                self.record_query_error("table_info", table, exc=exc)

    def _signals(self, child_table, child_columns, parent_table, parent_columns):
        """两组列的重叠率、唯一性等统计,按参数缓存;relation_signals 会核对列真实存在并给标识符加引号。"""
        cache_key = (child_table, tuple(child_columns), parent_table, tuple(parent_columns))
        if self.con is None or time.monotonic() > self.deadline or len(self.signal_cache) >= MAX_SIGNAL_CACHE:
            self.record_query_error("evidence_budget", child_table, ",".join(child_columns), TimeoutError())
            return None
        if cache_key not in self.signal_cache:
            try:
                self.signal_cache[cache_key] = relation_signals(self.con, *cache_key)
            except Exception as exc:
                self.record_query_error("relation_signals", child_table, ",".join(child_columns), exc)
                self.signal_cache[cache_key] = None
        return self.signal_cache[cache_key]

    # ── 共享列与键的归属 ────────────────────────────────────────────
    def _dense(self, table, col):
        """是否为从小整数起的稠密编号;取数失败(含裁决时限到)按「是」处理,不拿它当证据。"""
        try:
            return runtime_join._dense_small_ints(self.con, table, col)
        except sqlite3.Error as exc:
            self.record_query_error("key_registry", table, col, exc)
            return True

    def _registry(self, col):
        """同名列的登记表(DR-218):带该列的表里,取值唯一且不同取值最多的那一张;并列、或取值是从小整数起的
        稠密编号(值域天然互相包含)时不认。返回 (表名, 不同取值数) 或 None。"""
        low = col.lower()
        if low not in self.registry_cache:
            self.registry_cache[low] = None
            found = []
            holders = [(t, c) for t, cols in self.tab_cols.items() for c, _ in cols if c.lower() == low]
            try:
                for t, c in holders[:200]:
                    n, d = self.con.execute(f"SELECT COUNT({qi(c)}), COUNT(DISTINCT {qi(c)}) FROM {qi(t)}").fetchone()
                    if n and n == d and d >= dao_core.MIN_DISTINCT:
                        found.append((d, t, c))
                found.sort(reverse=True)
                if found and len(holders) <= 200 and (len(found) == 1 or found[0][0] > found[1][0]) \
                        and not self._dense(found[0][1], found[0][2]):
                    self.registry_cache[low] = (found[0][1], found[0][0])
            except sqlite3.Error as exc:
                self.record_query_error("key_registry", "", col, exc)
        return self.registry_cache[low]

    def _key_owner(self, key, parent_table):
        """共享列规则的例外:这列确实归父表所有的依据,没有则 None(DR-218)。只看单列。"""
        stem = key_links._stem(key)
        if "," in str(key) or not stem or stem in ("id", "code", "name", "value", "parent"):
            return None
        if stem == key_links.local_core(parent_table, self.affixes):
            return {"rule": "local_name", "core": stem}
        if stem in key_links._GENERIC:             # order、type 这类泛词只认表名,不凭取值认归属
            return None
        reg = self._registry(key)
        return {"rule": "widest_unique", "distinct": reg[1]} if reg and reg[0] == parent_table else None

    def _shared_cols(self, key, pcol, parent_table):
        """同名且父表并不拥有的共享列(单列或复合):模板列 legacy_code、同粒度汇总表的 (date, dim_emp_id)。"""
        parts = [x.strip().lower() for x in str(key).split(",")]
        if str(key).lower() != str(pcol).lower() or not all(self.col_freq[x] >= 3 for x in parts):
            return False
        core = key_links.table_core(parent_table)
        if all(self.col_freq[x] >= 0.1 * len(self.tab_cols) for x in parts):
            # 一成以上的表都有:模板列;只有父表核心名与键词根完全一致(enterprise 之于 ent_no)才算它的标识,
            # 泛词末尾的「拥有」(contract_type 之于 type_code)不算
            return not any(key_links._stem(x) == core for x in parts)
        return not key_links._is_catalog(parent_table) and not any(key_links._owner_key(core, x) for x in parts)

    # ── 逐条关系 ────────────────────────────────────────────────────
    def _adjudicate_relations(self):
        seen = set()
        for r in self.extracted.get("relations", []):
            s, t = _text(r.get("source")), _text(r.get("target"))
            # 自引用(员工.上级 → 员工、设备.上级设备 → 设备)也要取证:只要子键与父键不是同一列(DR-073)
            child_key = str(r.get("child_key") or "").strip().lower()
            self_ok = s == t and child_key not in ("", str(r.get("parent_key") or "").strip().lower())
            # DR-114 模型可给关系标角色(首道工序/末道工序、流转/返工):同一对对象的不同角色各自取证,不再只留第一条
            role = re.sub(r"[#<>\"'&\s]", "", str(r.get("role") or ""))[:24]
            if (not s or not t or (s == t and not self_ok) or s not in self.valid or t not in self.valid
                    or (s, t, role) in seen):
                continue
            seen.add((s, t, role))
            pair = _Pair(r, s, t, role, self.table_of.get(s), self.table_of.get(t))
            self._note_ungrounded(pair)
            if self.con and pair.child_table and pair.parent_table:
                self._gather_evidence(pair)
            self.relations.append(self._relation(pair))

    def _note_ungrounded(self, pair):
        """数据裁决的前提是两端都落到真实表上。统计未绑定到真实表的情形,好让「verified 0 条」
        可解释——用户否则无从区分「数据源太薄」与「裁决器坏了」。"""
        outside = [x for x in (pair.source, pair.target) if x in self.base_only and not self.table_of.get(x)]
        if outside:
            self.cross_source += 1
            pair.note = (f"端点「{'、'.join(outside)}」来自已有本体,其表不在本轮数据源,"
                         "无法在本轮取证;跨源待取证")
        if not pair.child_table and not pair.parent_table:
            self.ungrounded["both"] += 1
        elif not pair.child_table or not pair.parent_table:
            self.ungrounded["one"] += 1

    def _gather_evidence(self, pair):
        pair.child_cols = [c for c, _ in self.tab_cols.get(pair.child_table, [])]
        pair.parent_cols = [c for c, _ in self.tab_cols.get(pair.parent_table, [])]
        pair.parent_pk = self.primary_keys.get(pair.parent_table) or []
        self._try_single_keys(pair)
        self._collect_role_keys(pair)
        if pair.status != "verified":
            self._try_composite_keys(pair)
        self._try_scoped_key(pair)
        if pair.status != "verified" and pair.best is not None:
            ov, _status, reason, evidence = pair.best
            pair.status, pair.overlap, pair.note, pair.evidence = "candidate", round(ov, 1), reason, evidence
        if pair.status != "verified" and pair.best is None and pair.probed and not pair.saw_rows:
            self.no_data += 1
            pair.note = "两端表的候选键列均无非空取值(表中无数据),无从取证;接入数据后可复核"

    # ── 单列键 ──────────────────────────────────────────────────────
    def _known_pairs(self, pair):
        """键名补提给出的备选键(DR-069)和代码里实际使用的连接(DR-065),先试这些;仍要数据证明。"""
        known = []
        for alt in pair.proposal.get("alt_keys") or []:
            if isinstance(alt, (list, tuple)) and len(alt) == 2 and alt[0] in pair.child_cols \
                    and alt[1] in pair.parent_cols:
                known.append((alt[0], alt[1]))
        for resolved in (self.ev or {}).get("contracts_resolved") or []:
            for c, p in ((resolved["a"], resolved["b"]), (resolved["b"], resolved["a"])):
                if c[0].lower() == pair.child_table.lower() and p[0].lower() == pair.parent_table.lower():
                    known.append((c[1], p[1]))
        return known

    def _child_candidates(self, pair, known):
        """连接键候选(多候选逐一尝试直到验证——Burr 系列实证:首个候选失败不代表无引用):
        ⓪LLM 候选提示(仅排序,先验证列真实存在) ①后缀词干 ②等值 ③前缀 ④与父列同名。"""
        table = pair.parent_table
        stem = re.sub(r"^(dim_|fact_|dws_|dwd_|ods_|agg_)", "", table, flags=re.I).lower()
        parent_low = [x.lower() for x in pair.parent_cols]

        def by_suffix(c):
            return re.search(r"_(id|code)$", c, re.I) and (
                re.sub(r"_(id|code)$", "", c, flags=re.I).lower() in stem or c.lower() in parent_low)

        def by_prefix(c):
            low = c.lower()
            return len(stem) >= 4 and low.startswith(stem) and re.fullmatch(r"[a-z]*\d?", low[len(stem):])

        rules = (by_suffix,
                 lambda c: c.lower() in (stem, table.lower()),
                 by_prefix,
                 lambda c: c.lower() in parent_low and re.search(r"(id|code|key|no)$", c, re.I))
        found = []
        if pair.child_hint and "," not in pair.child_hint:
            found += [c for c in pair.child_cols if c.lower() == pair.child_hint.lower()][:1]
        for rule in rules:
            for c in pair.child_cols:
                if c not in found and rule(c):
                    found.append(c)
        for key, _ in reversed(known):
            if key in found:
                found.remove(key)
            found.insert(0, key)
        return found[:6]

    def _parent_candidates(self, pair, key, known):
        """父列候选序:声明PK优先(Mondial 发现:父表可有与表同名的非键列,同名优先会撞错列)。"""
        cols = pair.parent_cols
        found = [p for c, p in known if c.lower() == key.lower()]
        if pair.parent_hint and "," not in pair.parent_hint:
            found += [x for x in cols if x.lower() == pair.parent_hint.lower()][:1]
        if len(pair.parent_pk) == 1 and pair.parent_pk[0] not in found:
            found.append(pair.parent_pk[0])
        for rule in (lambda x: x.lower() == key.lower(), lambda x: x.lower() == "id",
                     lambda x: re.search(r"_(id|code)$", x, re.I)):
            for x in cols:
                if rule(x) and x not in found:
                    found.append(x)
        return found[:3]

    def _try_single_keys(self, pair):
        known = self._known_pairs(pair)
        disc_col = next((c for c in pair.child_cols if key_links.DISCRIMINATOR.match(dao_core._snake(c))), None)
        for key in self._child_candidates(pair, known):
            poly_disc = disc_col if (disc_col and key_links.POLY_KEY.match(dao_core._snake(key))) else None
            for pcol in self._parent_candidates(pair, key, known):
                if pair.child_table == pair.parent_table and pcol.lower() == key.lower():
                    continue                    # 自引用须是本表的两列;同一列对自己不是关系
                sig = self._signals(pair.child_table, (key,), pair.parent_table, (pcol,))
                if not pair.saw(sig):
                    continue
                status, reason, trial = self._judge_single(pair, key, pcol, sig, poly_disc)
                ov = sig["overlap"]
                if pair.best is None or ov > pair.best[0]:
                    pair.best = (ov, status, reason, trial)
                if pair.best_single is None or ov > pair.best_single[0]:
                    pair.best_single = (ov, status, reason, trial)
                if status == "verified":
                    pair.verify(round(ov, 1), reason, trial)
                    return

    def _name_evidence(self, pair, key, pcol, parent_unique, contract):
        """键名能不能作依据:返回 (能否, 是否共享列, 归属依据)。
        键名不同但代码中按这两列连接(如 zone_sn → zone_id):代码契约可替代键名相容性证据,数据门槛不变。"""
        child, parent, pk = pair.child_table, pair.parent_table, pair.parent_pk
        supported = dao_core.name_ok(key, parent, pcol, child_table=child) or bool(contract)
        shared = not contract and self._shared_cols(key, pcol, parent)
        if shared and len(pk) == 1 and pk[0].lower() == str(pcol).lower():
            shared = False             # 父表声明该列为主键:列归父表所有,不是模板列(cik 之于 companies,DR-085)
        owner = self._key_owner(pcol, parent) if supported and shared and parent_unique else None
        if owner:
            shared = False
        # 同名共享列(模板列、同粒度汇总表的维度键)不是引用依据
        return supported and not shared, shared, owner

    def _judge_single(self, pair, key, pcol, sig, poly_disc):
        """对一对单列键下结论,返回 (状态, 理由, 结构化证据)。"""
        child, parent = pair.child_table, pair.parent_table
        ov, punique, cunique = sig["overlap"], sig["parent_unique"], sig["child_unique"]
        contract = code_contracts.hit((self.ev or {}).get("contracts_resolved"), child, key, parent, pcol)
        named, shared, owner = self._name_evidence(pair, key, pcol, punique, contract)
        reverse = ov >= dao_core.MIN_OVERLAP and dao_core.should_reverse(cunique, punique)
        verdict = dao_core.classify(overlap=ov, parent_unique=punique, name_ok=named,
                                    child_distinct=sig["child_distinct"], min_distinct=1, exclude_pk_child=False)
        status, reason = verdict["status"], verdict["reason"]
        cond = pattern = orphans = None
        if status != "verified" and not reverse and punique and poly_disc:
            # 多态引用(DR-069):obj_no 按 obj_type 指向不同的表,键名本就不同;
            # 按判别值分条件比对,某个取值下重叠达标且父键唯一才成立,问数须带上该条件
            cond = _poly_condition(self.con, child, key, parent, pcol, poly_disc, cache=self.value_cache)
            if cond:
                status = "verified"
                reason = (f"多态引用:{cond['column']} = {cond['value']} 时重叠 {cond['overlap']}%"
                          f"·父键唯一(判别列代替键名证据)")
        if status != "verified" and not reverse and not cond:
            if not named and ov >= 90 and not shared:   # 共享模板列的编码各表自编,形态相同不算证据
                # DR-070 取值形态:字母数字编码 95% 以上精确落在父列,稠密自增 id 碰巧重叠的风险不适用
                pattern = _code_like(self.con, self.value_cache, child, key, overlap=ov)
                if pattern:
                    named = True
                    verdict = dao_core.classify(overlap=ov, parent_unique=punique, name_ok=True,
                                                child_distinct=sig["child_distinct"], min_distinct=1,
                                                exclude_pk_child=False)
                    status = verdict["status"]
                    reason = verdict["reason"] + (f"·取值形态({pattern['distinct']} 个字母数字编码,重叠 {ov:.0f}%)"
                                                  "代替键名证据")
            if status != "verified" and self._is_orphan_reference(pair, key, pcol, sig):
                orphans = {"overlap": round(ov, 1), "orphan_rate": round(1 - ov / 100.0, 3)}
                reason = (f"父表标识键·父键唯一·重叠 {ov:.0f}%,其余 {100 - ov:.0f}% 为孤儿记录(父表中找不到);"
                          f"未达 {dao_core.MIN_OVERLAP:.0f}%,不由数据直接认定,交人工判断")
        if contract:
            reason += f"·代码契约({contract['file'].split(':')[-1].split('/')[-1]})"
        child_pk = self.primary_keys.get(child) or []
        if reverse:
            status = "candidate"
            reason = (f"{key}→{parent}.{pcol} 方向反证:子列唯一而目标列不唯一,"
                      "不能把唯一侧指向多侧升级为 verified")
        elif (status == "verified" and not contract and child != parent and len(child_pk) == 1
              and dao_core.own_key_coincidence(key, child_pk[0])):
            status = "candidate"          # DR-215 主键对上另一张表的键,取值重合说明不了引用
            reason = (f"{key} 是 {child} 自己的主键,与 {parent}.{pcol} 取值重合多半是两表各自从 1 编号,"
                      "不由数据直接认定,交人工判断")
        trial = self._trial(sig, key, pcol, "key_overlap", named, reverse, reason, status,
                            name_score=dao_core.name_score(key, parent, pcol))
        if contract:
            trial["contract"] = {"code": contract["code"], "file": contract["file"]}
        if cond:
            trial["condition"] = {"column": cond["column"], "value": cond["value"]}
            trial["condition_overlap"] = cond["overlap"]
        if pattern:
            trial["value_pattern"] = pattern
        if owner:
            trial["key_owner"] = owner
        if (shared and punique and ov >= dao_core.MIN_OVERLAP and key_links._stem(pcol) not in key_links._GENERIC
                and not self._dense(parent, pcol)):
            trial["owner_unclear"] = True   # 归属定不下来的共享键(两张表登记得一样全):不是编号巧合,留给人判断(DR-218)
        if orphans:
            trial["orphans"] = orphans
        return status, reason, trial

    def _is_orphan_reference(self, pair, key, pcol, sig):
        """子键就是父表标识键、父键唯一,重叠不足多半是子表引用了父表里没有的记录(孤儿记录)。
        DR-070 曾据此直接判 verified;DR-100 改为保持候选:重叠率不到阈值时,数据本身分不清
        「引用了已删除的记录」和「根本不是引用」,孤儿比例写进证据,由人工判断。"""
        ov, columns = sig["overlap"], self.tab_cols.get(pair.child_table)
        # DR-074 子表自己的主键(首列且唯一)对上另一张表的主键是值域碰巧重合,不按孤儿容忍
        own_pk = bool(sig["child_unique"]) and bool(columns) and columns[0][0].lower() == key.lower()
        return bool(sig["parent_unique"] and dao_core.WEAK_FLOOR <= ov < dao_core.MIN_OVERLAP
                    and (sig.get("matched_distinct") or 0) >= dao_core.MIN_DISTINCT
                    and key_links.identifier_reference(key, pair.parent_table, pcol)
                    and dao_core.name_ok(key, pair.parent_table, pcol, child_table=pair.child_table) and not own_pk
                    # 编码列对上 id 列(account_code → account_id)不按孤儿容忍:后缀不同说明取值体系不同
                    and (pcol.lower() == "id"
                         or key.lower().rsplit("_", 1)[-1] == pcol.lower().rsplit("_", 1)[-1]))

    @staticmethod
    def _trial(sig, child_key, parent_key, source, named, reverse, reason, status, **extra):
        cunique, punique = sig["child_unique"], sig["parent_unique"]
        return {**sig, "child_key": child_key, "parent_key": parent_key, "overlap": round(sig["overlap"], 1),
                "source": source, "parent_unique": bool(punique), "child_unique": bool(cunique),
                "name_ok": bool(named), **extra, "theta": dao_core.MIN_OVERLAP,
                "direction": ("reverse" if reverse else
                              ("ambiguous" if cunique and punique else "child_to_parent")),
                "decision": reason, "adjudication_status": status}

    def _collect_role_keys(self, pair):
        """DR-080 角色键:同一子表的其他列也指向这个父表(eye/hair/skin_colour_id → colour.id)。
        每对表只保留一条关系,其余键名有据、且通过同样数据判据的键记在 role_keys。"""
        if pair.status != "verified" or not pair.evidence or pair.role \
                or "," in str(pair.evidence.get("child_key") or ","):
            return
        used, parent_key = str(pair.evidence["child_key"]).lower(), pair.evidence["parent_key"]
        roles = []
        for c in pair.child_cols:
            if c.lower() == used or not dao_core._KEY_SUF_RE.search(dao_core._snake(c)):
                continue
            if not dao_core.name_ok(c, pair.parent_table, parent_key, child_table=pair.child_table):
                continue
            sig = self._signals(pair.child_table, (c,), pair.parent_table, (parent_key,))
            if sig and sig["overlap"] >= dao_core.MIN_OVERLAP and sig["parent_unique"] is True:
                roles.append({"child_key": c, "parent_key": parent_key,
                              "overlap": round(sig["overlap"], 1), "child_distinct": sig["child_distinct"]})
        if roles:
            pair.evidence = {**pair.evidence, "role_keys": roles[:6]}

    # ── 复合键与作用域键 ────────────────────────────────────────────
    @staticmethod
    def _composite_candidates(pair):
        """优先模型提示和声明的复合主键，再尝试最多四列的同名列组合。"""
        child_of = {c.lower(): c for c in reversed(pair.child_cols)}
        parent_of = {c.lower(): c for c in reversed(pair.parent_cols)}
        shared = [c for c in pair.child_cols if c.lower() in parent_of][:4]
        found = []
        hints = [[x.strip().lower() for x in h.split(",")] for h in (pair.child_hint, pair.parent_hint)]
        if len(hints[0]) == len(hints[1]) and len(hints[0]) >= 2:
            columns = tuple(child_of.get(x) for x in hints[0]), tuple(parent_of.get(x) for x in hints[1])
            if all(columns[0] + columns[1]):
                found.append(columns)
        if len(pair.parent_pk) >= 2 and all(p.lower() in child_of for p in pair.parent_pk):
            own = [child_of[p.lower()] for p in pair.parent_pk]
            shared = (own + [c for c in shared if c not in own])[:4]
            if (tuple(own), tuple(pair.parent_pk)) not in found:
                found.append((tuple(own), tuple(pair.parent_pk)))
        for width in range(2, min(4, len(shared)) + 1):
            for picked in combinations(shared, width):
                both = picked, tuple(parent_of[c.lower()] for c in picked)
                if both not in found:
                    found.append(both)
        return found[:16]

    def _try_composite_keys(self, pair):
        """复合键联合裁决：单列未通过时尝试，元组整体计算重叠率和父键唯一性。"""
        child, parent = pair.child_table, pair.parent_table
        for child_columns, parent_columns in self._composite_candidates(pair):
            if child == parent and [c.lower() for c in child_columns] == [c.lower() for c in parent_columns]:
                continue                    # 本表同一组列对自己不是关系
            sig = self._signals(child, child_columns, parent, parent_columns)
            if not pair.saw(sig):
                continue
            ov = sig["overlap"]
            child_key, parent_key = ",".join(child_columns), ",".join(parent_columns)
            named = dao_core.key_name_ok(child_key, parent_key) and not self._shared_cols(child_key, parent_key, parent)
            verdict = dao_core.classify(overlap=ov, parent_unique=sig["parent_unique"], name_ok=named,
                                        child_distinct=sig["child_distinct"], min_distinct=1, exclude_pk_child=False)
            reverse = ov >= dao_core.MIN_OVERLAP and dao_core.should_reverse(sig["child_unique"], sig["parent_unique"])
            status = "candidate" if reverse else verdict["status"]
            reason = "复合键方向反证:子侧成对唯一而目标侧不唯一,送审" if reverse else verdict["reason"]
            trial = self._trial(sig, child_key, parent_key, "composite_key", named, reverse, reason, status)
            if pair.best is None or ov > pair.best[0]:
                pair.best = (ov, status, reason, trial)
            if status == "verified":
                pair.verify(round(ov, 1), f"复合键({child_key})→{parent} · {reason}", trial)
                return

    def _try_scoped_key(self, pair):
        """DR-070 类别作用域编码:编码只在类别内唯一,按(类别列, 编码)复合键再试。
        用单键的最佳尝试判断,模型给了复合键提示(重叠更高)时也要试。"""
        if pair.status == "verified" or pair.best_single is None or pair.best_single[0] < dao_core.MIN_OVERLAP:
            return
        single = pair.best_single[3]
        if not single.get("name_ok") or single.get("parent_unique") is not False:
            return
        found = _scoped_key(self.con, self.value_cache, pair.child_table, single["child_key"], pair.parent_table,
                            single["parent_key"], pair.child_cols, pair.parent_cols)
        if found:
            pair.verify(found["overlap"], found["note"], _scoped_evidence(found["evidence"]))

    # ── 输出 ────────────────────────────────────────────────────────
    def _relation(self, pair):
        r, verb = pair.proposal, pair.proposal.get("verb", "关联")
        # 模型给出的 founded_relation 必须参与判定,否则接地恒为 0:from_verb 只查
        # VERB_RELATIONS 这张 10 词表,而模型提的是自由业务动词(面向/订购物项/归入…),
        # 一律落到 unmapped。normalize 会核对官方关系名与定义域/值域,填错照样拒绝,
        # 所以采信模型的提名不等于放松校验——只是给它一个能被校验的入口。
        grounding = ontology_grounding.normalize(
            r.get("founded_relation"), r.get("temporal"), verb,
            self.categories.get(pair.source), self.categories.get(pair.target))
        rel = {"source_concept": pair.source, "target_concept": pair.target, "verb": verb,
               "status": pair.status, "evidence_status": pair.status,
               "overlap": pair.overlap, "note": pair.note,
               "founded_relation": grounding["relation"],
               "grounding_iri": grounding["iri"],
               "grounding_status": grounding["status"],
               "grounding_reason": grounding["reason"],
               "temporal": grounding["temporal"],
               "proposal": {"rationale": str(r.get("rationale") or "")[:500],
                            "child_key_hint": pair.child_hint,
                            "parent_key_hint": pair.parent_hint,
                            **({"origin": r["origin"]} if r.get("origin") else {})}}
        if pair.evidence:
            rel["evidence"] = pair.evidence      # DR-033 结构化 JOIN 键:自建本体要能驱动问数
        if pair.role:
            rel["role"] = pair.role
        return rel

    def _diagnostics(self, dropped):
        """无法进入数据裁决的原因诊断:关系两端必须都绑定到真实表才谈得上取值重叠与父键唯一。
        数据源只有一两张表时,LLM 从文档抽出的对象大多没有对应表,关系必然全部停在 candidate。
        这不是裁决器失效,但必须说清楚,否则用户只看到「verified 0 条」无从判断。"""
        total, tables = len(self.relations), len(self.tab_cols)
        bound = sum(1 for o in self.objects if o.get("table"))
        diag = {"tables": tables, "objects": len(self.objects), "objects_bound": bound,
                "relations": total,
                "verified": sum(1 for r in self.relations if r["status"] == "verified"),
                "unadjudicable_both_unbound": self.ungrounded["both"],
                "unadjudicable_one_unbound": self.ungrounded["one"],
                "cross_source_endpoints": self.cross_source,
                "no_data_relations": self.no_data,
                "dropped_unknown_endpoint": len(dropped),
                "dropped_samples": dropped[:10]}
        if diag["verified"] or not total:
            return diag
        blocked, half = self.ungrounded["both"] + self.ungrounded["one"], max(1, total // 2)
        if tables <= 1:
            diag["reason"] = (f"数据源仅 {tables} 张表,关系两端无法同时绑定到真实表,"
                              "数据裁决不具备前提;关系只能停在 candidate。"
                              "接入含多表且有外键/共享取值的数据源后可获得 verified。")
        elif self.no_data >= half:
            diag["reason"] = (f"{self.no_data}/{total} 条关系两端的表中无数据(候选键列没有任何非空取值),"
                              "只有表结构的来源无法做取值重叠验证;关系保持 candidate,接入数据后可复核。")
        elif blocked >= half:
            diag["reason"] = (f"{blocked}/{total} 条关系至少有一端未绑定真实表"
                              f"(共 {len(self.objects)} 个对象,仅 {bound} 个绑到表)。"
                              "这些对象来自文档抽取而非库表,无表可查即无从取证。")
        else:
            diag["reason"] = ("关系两端已绑表但均未通过判据:取值重叠未达阈值、"
                              "父键不唯一或键名不相容。逐条依据见各关系的 note 与 evidence。")
        return diag
