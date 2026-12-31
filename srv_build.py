#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对话式本体构建的执行流程(DR-260)。

BuildRequest 是校验过的请求;BuildRun 按 STEPS 的顺序逐步执行,每一步是一个产出 SSE 事件的生成器,
中间结果放在 BuildRun 的属性里。步骤中途失败时先发出 error 事件,再抛 _Stopped 结束整个流程。
模型调用、图谱读写等由主应用通过 configure_build 传入,本模块不导入 server。
"""
import copy
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import action_ontology
import build_cleaning
import build_inputs
import build_quality
import build_references
import code_contracts
import concept_hints
import dao_core
import governance_model
import ir_shape
import key_links
import metric_pipeline
import observability
import relation_triage
import workload_concepts
from build_assembly import (
    _attach_arithmetic,
    _attach_build_manifest,
    _attach_data_catalog,
    _bind_fallback_objects,
    _build_rule_summary,
    _codebook_relations,
    _dedupe_parents,
    _disambiguate_cn,
    _fill_uncovered_tables,
    _keep_reviewed,
    _mark_sample_limited,
    _merge_ir,
    _overlap_probe,
    _stability_annotate,
    _used_child_keys,
    _value_link_proposals,
)
from build_evidence import _gather_evidence
from key_values import _column_comments, _table_comments
from srv_actions import load_action_types as _load_ats
from srv_build_proposals import (
    _build_intent,
    _build_summary,
    _concept_inputs,
    _data_grounding,
    _llm_extract_ontology,
    _skill_method_text,
    _workload_concepts,
)
from srv_connections import _resolve_src, _sqlite_tables
from srv_context import _WRITE_LOCK, HERE, WORK, confine
from srv_graph_edits import _reviewed_relations
from graph_view import ir_to_graph
from srv_graph_store import load_ir
from srv_state import _load_json, _public_error, _safe_argv, _stat_sig

_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_build


def configure_build(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


class _Stopped(Exception):
    """错误事件已经发出,结束本次构建。"""


@dataclass
class BuildRequest:
    q: str
    source: str
    name: str
    skills: list
    cqs: list
    workload: list
    workload_meta: dict
    stability: bool                 # M1 opt-in:二次独立生成量化一致性(构建耗时翻倍)
    include_actions: bool
    tables: list
    references: dict
    references_explicit: bool
    base_graph: str                 # 给定则不新建图谱,而是把本轮结果并入该图(见 _merge_ir 的两条规则)
    actor: str = ""
    request_id: str = ""


def _pair_of(relation):
    return str(relation.get("source") or "").strip(), str(relation.get("target") or "").strip()


def _dicts(items):
    return [x for x in items or [] if isinstance(x, dict)]


@dataclass
class BuildRun:
    req: BuildRequest
    job: dict | None = None                         # 所属的构建作业,启动后由路由填入
    started: float = field(default_factory=time.time)
    obs: Any = None                                 # DR-066:本次构建的追踪
    finished: bool = False
    # 数据源与命名
    db: str = ""
    source_name: str = ""
    scope: list = field(default_factory=list)       # 本轮所选的表
    plan: dict = field(default_factory=dict)
    title: str = ""
    references: dict = field(default_factory=dict)
    # 基础本体与输出位置
    base_ir: dict | None = None
    base_sig: Any = None                            # 读基础本体时的指纹:收尾时据此发现并行的另一轮
    key: str = ""
    out_path: str = ""
    # 证据与产物
    ev: dict = field(default_factory=dict)
    hints: dict = field(default_factory=dict)
    extracted: Any = None
    stability: dict | None = None
    method: str = "LLM 辅助提议"
    ir: Any = None
    grounded: dict | None = None
    merge: dict | None = None
    reviewed: dict = field(default_factory=dict)    # 人工做过决定的关系,并入后的副本
    quality: dict = field(default_factory=dict)
    conflict: bool = False                          # 基础本体在构建期间被别的作业改过,本轮结果另存

    # ── 事件与追踪 ──────────────────────────────────────────────────
    def send(self, event):
        if self.obs is not None and event.get("type") in ("done", "error") and not self.finished:
            self.finished = True
            st = event.get("stats") or {}
            self.obs.finish("ok" if event.get("type") == "done" else "error", error=event.get("error"),
                            objects=st.get("objects"), relations=st.get("links"), verified=st.get("verified"),
                            quality=st.get("quality_result"), method=event.get("method"))
        return _host.sse_event(event)

    def push(self, step, ok, info=""):
        self.obs.step(step, ok)
        if step == "llm_extract" and not ok:
            observability.count("build.fallback")      # 模型超时 / 离线,回退纯数据驱动
        return self.send({"type": "step", "step": step, "ok": ok, "info": info, "ts": time.strftime("%H:%M:%S")})

    def status(self, text):
        return self.send({"type": "status", "text": text})

    def log(self, text):
        return self.send({"type": "log", "text": text, "ts": time.strftime("%H:%M:%S")})

    def fail(self, error, **extra):
        yield self.send({"type": "error", "error": error, **extra})
        raise _Stopped

    def tick(self):
        return self.send({"type": "tick", "elapsed": round(time.time() - self.started, 1)})

    def events(self):
        """整个构建过程的事件流。没有走到 done/error 就结束(客户端断开或异常)时,追踪也记一次结束。"""
        try:
            yield from self._run()
        except GeneratorExit:
            self._finish("aborted")
            raise
        except Exception as exc:
            self._finish("error", error=type(exc).__name__)
            raise

    def _finish(self, state, **detail):
        if self.obs is not None and not self.finished:
            self.finished = True
            self.obs.finish(state, **detail)

    def _run(self):
        self.started = time.time()
        req = self.req
        self.scope, self.references = req.tables, req.references
        kind = req.source if req.source in ("demo", "uploads") else "conn"
        self.obs = observability.Run("build", skills=len(req.skills), scoped=bool(self.scope),
                                     rounds_scope=len(self.scope), iterate=bool(req.base_graph), source_kind=kind)
        try:
            for step in self.STEPS:
                yield from step(self)
        except _Stopped:
            return

    # ── 准备:数据源、意图、基础本体 ─────────────────────────────────
    def resolve_scope(self):
        if not self.req.q:
            yield from self.fail("请输入构建诉求")
        self.db, self.source_name = _resolve_src(self.req.source)
        if not self.db or not os.path.exists(self.db):
            yield self.push("scope_source", False, f"「{self.source_name}」不可用，请先连接数据库或完成本地抽样")
            yield from self.fail("当前数据源没有可用的本地数据库")
        available = _sqlite_tables(self.db)
        if not available:
            yield self.push("scope_source", False, f"「{self.source_name}」无可读表,请先上传/建表")
            yield from self.fail("数据源为空")
        try:
            self.scope = build_inputs.resolve(self.req.q, available, self.req.tables)
        except build_inputs.ScopeError as exc:
            yield from self.fail(exc.public_message, field="tables")

    def read_intent(self):
        req, skills = self.req, self.req.skills
        yield self.push("intake", True, f"接收构建诉求 · 数据源「{self.source_name}」· 编排技能 {len(skills)} 个")
        if req.cqs:
            yield self.push("cq_holdout", True, f"验收问题 {len(req.cqs)} 条已留出；不进入模型提议，仅在构建后盲测")
        yield self.status("多智能体引擎解析建模意图与范围…")
        self.plan = _host.bounded(lambda: _build_intent(req.q, self.source_name, skills), 30) or {}
        # 本体名同时来自用户输入与 LLM 生成,且会作为 argv 传给 quick_build 子进程:
        # 先裁成安全 argv(去控制字符/shell 元字符、限长、不以 - 开头)再往下走。
        self.title = _safe_argv(req.name or self.plan.get("name") or (req.q[:14] + "本体"), cap=60,
                                default="未命名本体")
        yield self.push("intent", True, f"意图解析 · 目标本体「{self.title}」· "
                                        f"策略:{self.plan.get('strategy', 'LLM 候选提议 + 数据验证')}")
        if skills:
            yield self.push("orchestrate", True, "编排技能建模规则:" + "、".join(skills[:5]))
            text = _skill_method_text(skills)          # #2 技能注入痕迹:建模规则进 prompt 在流水线里可见
            yield self.push("skill_inject", bool(text),
                            f"技能注入 · {_host.known_skill_count(skills)} 段建模规则并入抽取 prompt(共 {len(text)} 字)"
                            if text else "技能注入 · 选中技能无可注入正文(内容为空?)")

    def load_base(self):
        """在已有本体上迭代时读入基础本体,否则分配新的图谱编号。"""
        base_graph = self.req.base_graph
        if base_graph:
            self.base_sig = _stat_sig(confine(WORK, base_graph + ".json"))
            self.base_ir = load_ir(base_graph)
            if not self.base_ir:
                yield self.push("scope_base", False, f"本体「{base_graph}」不存在,无法迭代")
                yield from self.fail("待迭代的本体不存在")
            self.key = base_graph
            old_name = ir_shape.scenario(self.base_ir).get("name")
            if not self.req.name:                       # 继续构建沿用基础本体名称,不由模型重新命名(DR-069)
                self.title = _safe_argv(str(old_name or self.title), cap=60, default=self.title)
            self._inherit_references()
            yield self.push("scope_base", True,
                            f"在已有本体「{old_name or base_graph}」上迭代 · "
                            f"现有对象 {len(self.base_ir.get('objects') or [])} 个 · "
                            f"关系 {len(self.base_ir.get('relations') or [])} 条(本轮只增补与升级,不删除既有结论)")
        else:
            self.key = "built_" + uuid.uuid4().hex[:6]
        yield self.push("reference_profile", True,
                        "构建参照 · " + build_references.selected_summary(self.references))
        self.out_path = confine(WORK, self.key + ".json")

    def _inherit_references(self):
        """旧/程序化客户端不传 references 时，迭代默认继承基础本体最近一轮配置；
        显式传 none 或新配置则以本轮选择为准。"""
        inherited = ((self.base_ir or {}).get("build_manifest") or {}).get("references")
        if self.req.references_explicit or not isinstance(inherited, dict):
            return
        try:
            self.references = build_references.normalize(inherited)
        except ValueError:
            self.references = self.req.references

    # ── 取证 ────────────────────────────────────────────────────────
    def gather_evidence(self):
        """多源证据聚合(库结构 + 上传文档/代码 + 图像引用)。"""
        yield self.status("聚合多源证据(库表结构 / 建表代码 / 业务文档 / 图像引用)…")
        cq_text = " ".join((c.get("q") or c.get("question") or "") if isinstance(c, dict) else str(c)
                           for c in self.req.cqs)
        ev = self.ev = _gather_evidence(self.db, query=f"{self.req.q} {cq_text}", focus=self.scope or None)
        ntab = len(ev["tab_cols"])
        if self.scope:
            unknown = [t for t in self.scope if t not in ev["tab_cols"]]
            if unknown:
                yield from self.fail("本轮所选表已变化，请重新核对：" + "、".join(unknown[:5]))
            yield self.push("round_scope", True, f"本轮选择 {len(self.scope)} 张表，数据源共有 {ntab} 张表")
        yield self.push("gather_evidence", True, "取证:" + f"库表 {ntab} 张"
                        + (f" · 文档/代码证据 {ev['n_docs']} 份" if ev["n_docs"] else "")
                        + (f" · 引用资产 {len(ev['refs'])} 项" if ev["refs"] else ""))
        yield from self._add_contracts()
        yield from self._add_concept_hints()
        yield from self._report_documents()

    def _prompt_scope(self):
        return self.ev.get("scope") or list(self.ev["tab_cols"])[:400]

    def _prepend_schema(self, text):
        """附在结构文本前面:结构文本超长时会被截尾。"""
        self.ev["schema"] = text + "\n\n" + (self.ev.get("schema") or "")

    def _add_contracts(self):
        """代码契约(DR-065):从上传代码中抽取的连接、码表与字段含义,附在结构文本前给提议模型。"""
        contracts, resolved = self.ev.get("contracts") or {}, self.ev.get("contracts_resolved") or []
        if not any(contracts.get(k) for k in ("joins", "codebooks", "apis", "dicts")):
            return
        text = code_contracts.text_for_prompt(contracts, resolved, scope=self._prompt_scope())
        if text:
            self._prepend_schema(text)
        yield self.push("code_contracts", True, code_contracts.summary_text(contracts, resolved)
                        + " · 连接契约在裁决中可替代键名相容性证据(数据门槛不变)")

    def _add_concept_hints(self):
        """概念层线索(DR-064):表与概念不是一一对应——表族合并、类别拆分、版本重复。
        只读、确定性;附在结构文本前给提议模型,构建后再把同族成员表挂到同一个对象上。"""
        self.hints = _host.bounded(lambda: concept_hints.collect(self.db), 60) or {}
        text = concept_hints.text_for_prompt(self.hints, scope=self._prompt_scope())
        if text:
            self._prepend_schema(text)
            yield self.push("concept_hints", True, concept_hints.summary_text(self.hints) + " · 已附给提议模型")

    def _report_documents(self):
        ds = self.ev.get("doc_stats") or {}
        if ds.get("chunks"):
            yield self.push(
                "long_doc", True,
                f"长文取证 · {ds['files']} 份文档共 {ds['chars_total']:,} 字 → {ds['chunks']} 块,"
                f"选入 {ds['selected']} 块({ds['chars']:,} 字)· 按表锚定覆盖 {ds['anchors_covered']}/{ds['anchors']} 张表"
                + (f" · 预算不足未锚定 {ds['anchors_unbudgeted']} 张(可调大 DATAMIND_DOC_BUDGET 或拆小本轮范围)"
                   if ds.get("anchors_unbudgeted") else "")
                + (f" · 文档里未找到:{'、'.join(ds['anchors_missing'][:5])}" if ds.get("anchors_missing") else ""))

    # ── 提议 ────────────────────────────────────────────────────────
    def propose(self):
        """LLM 综合数据库结构和已解析文档提出候选本体;拿不到提议时改走数据驱动构建。"""
        yield self.status("智能引擎正在根据表结构与已解析文档提出对象和关系(约 2-4 分钟)…")
        self.extracted = yield from self._extract()
        if not self._has_proposals():
            # DR-070 正常抽取 25~35 秒;一次超时多为连接卡住。先重试一次,仍失败才降级为数据驱动构建——
            # 降级产物只有表级对象,后续轮次在它上面继续构建,核心关系会大量缺失(实测 14 条只剩 4 条)
            yield self.log("模型抽取未返回,重试一次")
            self.extracted = yield from self._extract()
        if self._has_proposals():
            yield from self._complete_proposals()
            yield from self._adjudicate()
        else:
            yield from self._build_from_data()
        if not isinstance(self.ir, dict) or not self.ir.get("objects"):
            yield from self.fail("构建失败(无产物)")

    def _has_proposals(self):
        return bool(self.extracted and self.extracted.get("objects"))

    def _extract(self, budget=300):
        """把 LLM 抽取过程流出去：log → 过程输出面板；tick → 已用时长。返回抽取结果。"""
        got = None
        req = self.req
        for item in _host.bounded_stream(
                lambda lg: _llm_extract_ontology(req.q, self.ev, req.skills, req.cqs, log=lg,
                                                      base_ir=self.base_ir, references=self.references), budget):
            if item[0] == "log":
                yield self.log(item[1])
            elif item[0] == "tick":
                yield self.send({"type": "tick", "elapsed": item[1]})
            else:
                _, got, err, timed_out = item
                if err:
                    yield self.log(f"抽取异常：{type(err).__name__}: {str(err)[:160]}")
                if timed_out:
                    yield self.log(f"抽取超时({budget}s),放弃本次等待")
        return got

    def _complete_proposals(self):
        """补齐模型提议:一致性比较、范围内没覆盖到的表、按键名推出的关系候选。"""
        found = self.extracted
        yield self.push("llm_extract", True, f"LLM 抽取 · 对象 {len(found.get('objects', []))} 个 · "
                                             f"提议关系 {len(found.get('relations', []))} 条")
        if self.req.stability:      # M1:再独立生成一次,用 Jaccard 量化提议一致性(不作否决,仅记录+提示人审)
            yield from self._compare_second_proposal()
        # DR-072 本轮范围内模型没覆盖到的表补一个基础对象(名称取库表注释),否则这些表上的关系无从建立
        if self.scope:
            build_inputs.restrict(found, self.scope, self.base_ir)
        filled = _fill_uncovered_tables(found, self.scope, self.base_ir, _table_comments(self.db))
        if filled:
            yield self.push("coverage_fill", True,
                            f"覆盖补齐 · 本轮 {filled} 张表模型未建对象,按库表注释补建基础对象(待审)")
        try:
            links, base_names = self._propose_key_links()
            yield self.push("key_links", True,
                            f"键名补提 · 关系候选 {len(links)} 条(连接已有对象 "
                            f"{sum(1 for p in links if p['source'] in base_names or p['target'] in base_names)} 条 · "
                            f"多态引用 {sum(1 for p in links if p['rationale'].startswith('多态'))} 条)· 交数据验证")
        except Exception as exc:                     # 补提失败不影响模型提议的裁决
            yield self.push("key_links", False, f"键名补提失败:{type(exc).__name__}")

    def _compare_second_proposal(self):
        yield self.status("正在再次生成关系候选，以比较两次结果…")
        second = yield from self._extract()
        if second and second.get("relations") is not None:
            self.stability, _both = _stability_annotate(self.extracted, second)
            yield self.push("stability", True,
                            f"关系候选的 Jaccard 相似度为 {self.stability['jaccard']} · "
                            f"两次均提出 {self.stability['both']}/{self.stability['union']} 条"
                            f"。相似度只供复核，不改变数据验证状态。")
        else:
            yield self.push("stability", False, "未取得第二次生成的关系候选，无法计算相似度。")

    def _propose_key_links(self):
        """DR-069 按键名补提关系候选:后续轮次的模型看不到前几轮表的列,跨轮关系、关联表与多态引用由此补上。
        候选直接并入 extracted;返回 (新增候选, 基础本体的对象名)。"""
        found = self.extracted
        base = [{"name": o.get("name"), "table": o.get("table")} for o in (self.base_ir or {}).get("objects") or []]
        objects = _dicts(found.get("objects")) + base
        tables = self.scope or [o.get("table") for o in _dicts(found.get("objects"))]
        links = key_links.propose(
            self.ev["tab_cols"], objects, tables,
            existing={_pair_of(r) for r in _dicts(found.get("relations"))},
            probe=_overlap_probe(self.db),
            used_keys=_used_child_keys(found),
            labels=_table_comments(self.db), col_labels=_column_comments(self.db, cap=80),
            explicit=[(r["a"][0], r["a"][1], r["b"][0]) for r in self.ev.get("contracts_resolved") or []
                      if r.get("file") == "库表注释"])
        used = _used_child_keys(found) | {(p["child_table"], p["child_key"]) for p in links}
        have = {(p["source"], p["target"]) for p in links} | {_pair_of(r) for r in _dicts(found.get("relations"))}
        links += [p for p in _value_link_proposals(self.db, self.ev, objects, tables, used)
                  if (p["source"], p["target"]) not in have]
        by_pair = {_pair_of(r): r for r in _dicts(found.get("relations"))}
        for p in links:
            if p.get("alternative"):
                by_pair[(p["source"], p["target"])].setdefault("alt_keys", []).append([p["child_key"], p["parent_key"]])
        links = [p for p in links if not p.get("alternative")]
        found.setdefault("relations", []).extend(links)
        return links, {o["name"] for o in base if o.get("name")}

    # ── 关系裁决 ────────────────────────────────────────────────────
    def _adjudicate(self):
        yield self.status("关系数据验证:用真实数据校验每条提议关系(取值重叠 / 父键唯一)…")
        self.ir = _host.adjudicate_ir(self.db, self.title, self.extracted, self.ev, base_ir=self.base_ir)
        yield from self._drop_weak_key_links()
        diag = ir_shape.scenario(self.ir).get("adjudication_diagnostics") or {}
        if diag.get("dropped_unknown_endpoint") or diag.get("cross_source_endpoints") or diag.get("no_data_relations"):
            # 这三类会使提议条数与入图条数不一致,在构建步骤中列出各自数量
            yield self.push("relation_intake", not diag.get("dropped_unknown_endpoint"),
                            f"关系入图:端点不存在而舍弃 {diag.get('dropped_unknown_endpoint', 0)} 条"
                            + (f"(如 {'、'.join(diag.get('dropped_samples', [])[:3])})" if diag.get("dropped_samples") else "")
                            + f" · 指向已有本体且跨源待取证 {diag.get('cross_source_endpoints', 0)} 条"
                            + f" · 表中无数据待复核 {diag.get('no_data_relations', 0)} 条")
        if self.stability:
            self.ir["stability"] = self.stability          # M1 一致性指标随图谱留档,供论文与人审引用
        marks = [r.get("semantic", "skipped") for r in self.ir.get("relations", [])]
        passed, failed = marks.count("pass"), marks.count("fail")
        yield self.push("semantic_review", True,
                        f"语义评审:{passed} 通过 · {failed} 存疑(建议人工复核)" if passed + failed
                        else "语义评审:引擎不可用,已跳过(不臆造)")

    def _drop_weak_key_links(self):
        """DR-069 键名补提的候选:有键名依据的保留弱重叠(≥20%,多为样本里的孤儿记录,送人工复核);
        多态候选没有键名依据,重叠须达标才保留。其余是机器猜测,不进图。"""
        def weak(r):
            overlap = r.get("overlap") if isinstance(r.get("overlap"), (int, float)) else -1
            poly = str((r.get("proposal") or {}).get("rationale") or "").startswith("多态")
            return r.get("status") != "verified" and overlap < (dao_core.MIN_OVERLAP if poly else dao_core.WEAK_FLOOR)
        links = [r for r in self.ir.get("relations", []) if (r.get("proposal") or {}).get("origin") == "key_match"]
        if not links:
            return
        dropped = [r for r in links if weak(r)]
        verified = sum(1 for r in links if r.get("status") == "verified")
        self.ir["relations"] = [r for r in self.ir["relations"] if not any(r is w for w in dropped)]
        yield self.push("key_links", True,
                        f"键名补提裁决 · 成立 {verified} 条 · 待人工复核 {len(links) - len(dropped) - verified} 条 · "
                        f"重叠不足未入图 {len(dropped)} 条")

    def _build_from_data(self):
        """降级:LLM 离线/超时 → 纯数据驱动 quick_build(仍是数据验证规则)。"""
        self.method = "数据驱动(LLM 离线降级)"
        yield self.push("llm_extract", False, "LLM 引擎超时/离线 → 回退纯数据驱动构建(数据验证规则)")
        yield self.status("数据驱动构建本体中(读表 / 主外键推断 / 取值重叠验证)…")
        # 构建进程只写临时文件。主进程核对范围并完成合并后再发布。
        pending = confine(WORK, "pending_" + uuid.uuid4().hex + ".json")
        try:
            args = [sys.executable, confine(HERE, "quick_build.py"), self.db, pending, self.title, ""]
            proc = subprocess.Popen(args + ([json.dumps(self.scope)] if self.scope else []),
                                    cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                for line in iter(proc.stdout.readline, ""):  # type: ignore[union-attr]
                    line = line.strip()
                    if line and pending not in line:      # 临时文件的路径不发给页面
                        yield self.push("construct", True, line[:120])
                if proc.wait(timeout=10) == 0:
                    self.ir = _load_json(pending)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
        except Exception as e:
            yield self.push("construct", False, _public_error(e, "构建异常"))
        finally:
            try:
                os.remove(pending)
            except FileNotFoundError:
                pass
        if isinstance(self.ir, dict):
            _bind_fallback_objects(self.ir, self.ev, _table_comments(self.db), _column_comments(self.db))

    # ── 标注与构建记录 ──────────────────────────────────────────────
    def annotate(self):
        """字段含义、表族、治理规则和注册动作。"""
        ir, ev = self.ir, self.ev
        build_inputs.apply_dictionary(ir, ev.get("dictionary") or {})
        if ev.get("contracts_resolved") or ev.get("contracts_codebooks"):
            # 代码契约随产物保存:交叉复核据码表契约判断分组编码,复核与审阅也能看到出处
            ir_shape.ensure_scenario(ir)["code_contracts"] = {
                "joins": ev.get("contracts_resolved") or [], "codebooks": ev.get("contracts_codebooks") or []}
        filled = self._apply_code_labels(ev.get("contracts_labels") or {})
        if filled:
            yield self.push("code_labels", True, f"字段含义 · 按代码注释补全 {filled} 个字段的中文名(只补空缺)")
        if self.hints.get("families"):
            joined = concept_hints.attach_families(ir, self.hints, scope=set(self.scope))
            if joined["objects"] or joined["duplicates"]:
                yield self.push("concept_families", True,
                                f"表族归并 · {joined['objects']} 个对象挂上同族成员表"
                                + (f" · {joined['duplicates']} 个对象与已有对象同族,已标注待合并"
                                   if joined["duplicates"] else ""))
        governance_model.attach(ir, ev.get("governed") or [])
        actions = action_ontology.project_registered_actions(
            ir, _load_ats() if self.req.include_actions else [], bound_only=True)
        if actions["added_nodes"] or actions["enriched_nodes"]:
            yield self.push("action_projection", True,
                            f"动作注册表投影 · 动作节点 {ir['scenario']['action_count']} 个 · "
                            f"对象绑定 {actions['added_relations']} 条；执行方式为决策记录，不声称真实写回")
        build_references.apply_profile(ir, self.references)

    def _apply_code_labels(self, labels):
        """术语契约:湖仓表常没有字段注释,代码里的注释给出字段含义(zone_sn = 线别ID);只补空缺,不覆盖。"""
        filled = 0
        for o in (self.ir.get("objects") or []) if labels else []:
            for table in (o.get("tables") or [o.get("table")]):
                for a in o.get("attrs") or []:
                    label = labels.get((table, a.get("col")))
                    if label and not a.get("cn"):
                        a["cn"], a["cn_source"] = label, "代码注释"
                        filled += 1
        return filled

    def record_manifest(self):
        req, ev, ir = self.req, self.ev, self.ir
        _attach_build_manifest(
            ir, q=req.q, source_id=req.source, source_name=self.source_name, skills=req.skills, cqs=req.cqs,
            stability=req.stability, method=self.method,
            evidence={"tables": len(self.scope) or len(ev["tab_cols"]), "docs": ev["n_docs"], "refs": ev["refs"],
                      "files": ev["files"]},
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), references=self.references)
        ir["build_manifest"]["scope"] = {"tables": self.scope, "include_actions": req.include_actions}
        ir["build_history"][-1]["scope"] = ir["build_manifest"]["scope"]
        if req.actor or req.request_id:
            who = {"actor": req.actor, "request_id": req.request_id, "job_id": (self.job or {}).get("id", "")}
            ir["build_manifest"]["initiated_by"] = who
            ir["build_history"][-1]["initiated_by"] = who
        yield from ()

    def merge_base(self):
        """迭代模式:并入既有本体。放在验收检查之前,好让质量评估针对合并后的完整本体,
        而不是只评估本轮增量——否则「本轮没提到的部分」会被算成缺失。"""
        if self.base_ir is None:
            return
        self.ir, mg = _merge_ir(self.base_ir, self.ir)
        # DR-097 人工做过决定的关系:留一份并入后的副本,后续步骤不得把它们移出图谱或改写
        decided = _reviewed_relations(self.req.base_graph)
        self.reviewed = {ir_shape.rel_id(r): json.loads(json.dumps(r)) for r in _dicts(self.ir.get("relations"))
                         if ir_shape.rel_id(r) in decided}
        mg["cn_disambiguated"] = _disambiguate_cn(self.ir)
        self.merge = mg
        # 本轮选择作用于合并后的整张图，避免基础本体残留上一次标准的专用字段。
        build_references.apply_profile(self.ir, self.references)
        yield self.push("merge", True,
                        f"并入已有本体 · 新增对象 {mg['objects_added']} 个 · 补全字段 {mg['objects_enriched']} 处 · "
                        f"改绑对象 {mg.get('objects_rebound', 0)} 个 · 同名概念注明表名 {mg.get('cn_disambiguated', 0)} 个 · "
                        f"新增关系 {mg['relations_added']} 条 · 证据升级 {mg['relations_upgraded']} 条 · "
                        f"保留原结论 {mg['relations_kept']} 条(已确立的 verified/asserted 不被覆盖)")

    # ── 数据目录、命名与业务概念 ────────────────────────────────────
    def catalog(self):
        """只读的名称—取值目录,LLM 和离线两条路径都执行。"""
        try:
            named, documented = _attach_data_catalog(self.db, self.ir)
            yield self.push("data_catalog", True, f'字段文档 {documented} 张表 · 名称—取值目录 {named} 张表；多单位保留歧义')
        except Exception as exc:
            yield self.push("data_catalog", False, f'目录整理未完成:{type(exc).__name__}；不影响关系产物')

    def ground_names(self):
        """DR-136 按数据命名与术语接地(名称不透明、没有字典的库)。
        起名要调模型,放到有界线程里并发心跳;在副本上改,超时放弃时后台线程不会再改动正在构建的 ir,
        也不再发起新的模型调用(DR-140)。"""
        try:
            work: dict = copy.deepcopy(self.ir)
            result: Any = None
            for item in _host.cancellable_stream(
                    lambda _log, cancel: _data_grounding(self.db, work, self.req.workload, cancel=cancel), 270):
                if item[0] == 'tick':
                    yield self.tick()
                elif item[0] == 'done':
                    if item[2] is not None:
                        raise item[2]
                    if item[3]:
                        raise TimeoutError("data_grounding")
                    result = self.grounded = item[1]
            self.ir.clear()
            self.ir.update(work)
            naming = result["naming"]
            yield self.push("data_grounding", True,
                            f"按数据核对用语与命名 · 口径说明里的用语 → 列 {len(result['groundings'])} 条(数据核验)· "
                            f"取值反查 {len(result['values'])} 条 · "
                            f"候选名:表 {naming['tables_named']}/{naming['tables_considered']}、列 {naming['columns_named']} · "
                            f"理由在数据里找不到而未采用 {len(naming['rejected'])} 条")
            meanings = naming.get("meanings") or {}
            if meanings.get("columns_considered"):
                yield self.push("column_meaning", True,
                                f"列含义 · {meanings['columns_named']}/{meanings['columns_considered']} 列补上候选中文名(待审)· "
                                f"同表重名未采用 {meanings['ambiguous']} 列")
        except Exception as exc:                 # noqa: BLE001
            yield self.push("data_grounding", False,
                            f"按数据核对用语与命名未完成:{type(exc).__name__};不影响关系产物")

    def propose_concepts(self):
        ir, workload, meta = self.ir, self.req.workload, self.req.workload_meta
        brief, repair = _concept_inputs(self.grounded)
        if workload or any(ir.get(k) for k in ('concepts', 'themes', 'derived', 'caveats')):
            yield self.status('核验业务概念与主题的取数依据；业务含义仍需确认…')
            found = None
            for item in _host.cancellable_stream(
                    lambda _log, cancel: _workload_concepts(self.db, ir, workload, brief, repair, cancel), 250):
                if item[0] == 'tick':
                    yield self.tick()
                elif item[0] == 'done':
                    found = item[1]
            if found is not None:
                yield self._apply_concepts(found)
            else:
                ir['semantic_report'] = {**meta, 'questions_processed': 0, 'incomplete': True}
                yield self.push("workload_concepts", False, '概念核验超时或失败；保留已有内容，不声明完成')
        if self.grounded and self.grounded["concepts"]:  # DR-136 数据核验成立的「用语 → 列」并入概念层(与模型提议去重)
            ir.update(workload_concepts.merge_layers(ir, {"concepts": self.grounded["concepts"]}))

    def _apply_concepts(self, found):
        total = len(self.req.workload)
        self.ir.update(found.pop('layers'))
        self.ir['semantic_report'] = {**found, **self.req.workload_meta}
        observability.count('build.semantic_proposals', found['proposed'])
        repair = found.get('repair') or {}
        return self.push(
            "workload_concepts",
            not found['batches_failed'] and not found['budget_exhausted'] and found['questions_processed'] == total,
            f"业务问题 {found['questions_processed']}/{total} 条 · 提议 {found['proposed']} 条 · "
            f"取数依据成立 {found['accepted']} 条 · 未保留 {found['dropped']} 条 · "
            + (f"重提后成立 {repair['recovered']} 条 · " if repair.get("rounds") else "")
            + f"旧绑定失效 {found['previous_stale']} 条；定义和公式待确认")

    def witness_arithmetic(self):
        """DR-135 算术见证:与派生公式核对;失败不影响关系产物。"""
        try:
            held, verified = _attach_arithmetic(self.db, self.ir)
            yield self.push("arithmetic_witness", True,
                            f"列间算术关系 · {held} 条逐行成立(如金额 = 数量 × 单价)· 派生公式核验通过 {verified} 条")
        except Exception as exc:                 # noqa: BLE001
            yield self.push("arithmetic_witness", False,
                            f"列间算术关系核对未完成:{type(exc).__name__};不影响关系产物")

    def record_workload(self):
        meta = self.req.workload_meta
        record = {**meta, 'questions_processed': (self.ir.get('semantic_report') or {}).get('questions_processed', 0)}
        self.ir['build_manifest']['workload'] = record
        self.ir['build_history'][-1]['workload'] = record
        if meta['questions_omitted'] or meta['invalid_questions'] or meta['cq_excluded']:
            # 输入整理只是补充说明，不改写概念提议阶段的完成状态。
            yield self.status(f"输入整理 · 超出上限未处理 {meta['questions_omitted']} 条 · "
                              f"无效输入 {meta['invalid_questions']} 条 · 与验收问题重复排除 {meta['cq_excluded']} 条")

    def mine_metrics(self):
        """指标反解与核验(DR-054):历史 SQL / 指标定义表 / 已保存的 SQL / 参考基准 → 契约 → 只读执行 → 与参照比对。
        指标自此与关系同等:verified 只来自可回放证据;失败不影响关系产物,但如实留痕。"""
        try:
            mined = metric_pipeline.run(self.db, self.ir, self.ev.get("tab_cols"), *_host.metric_inputs())
            report = mined["report"]
            self.ir["metric_layers"], self.ir["metric_report"] = mined["metric_layers"], report
            src = report["sources"]
            yield self.push("metric_mining", True,
                            f"指标反解 · 候选 {report['candidates']} 条(历史 SQL {src['sql']} · 指标定义表 {src['dashboard']} · "
                            f"已保存的 SQL {src['qa_skill']} · 参考基准 {src['gold']}) · 含 JOIN 待人工拆解 {len(report['skipped'])} 条")
            yield self.push("metric_adjudication", True,
                            f"指标核验 · verified {report['verified']} 条 · 可执行未核验 {report['executable_unverified']} 条 · "
                            f"未绑定计算规则 {report['unbound']} 条")
        except Exception as e:
            yield self.push("metric_mining", False, f"指标反解失败:{str(e)[:90]}(关系产物不受影响)")

    # ── 复核 ────────────────────────────────────────────────────────
    def cross_check(self):
        """构建后自动复核(DR-063):选中 ontology-cross-check 技能时,用它的脚本在裁决之后复核关系、
        生成清洗规则。放在验收检查之前,验收针对复核后的状态。在副本上运行,超时或失败都不影响产物。"""
        if build_cleaning.SKILL not in self.req.skills:
            return
        directory = _host.builtin_skill_dir(build_cleaning.SKILL)
        if not build_cleaning.available(directory):
            yield self.push("cross_check", False, "交叉复核技能缺少脚本,已跳过")
            return
        work = copy.deepcopy(self.ir)
        found, err, timed_out = _host.bounded_ex(lambda: build_cleaning.run_after_build(work, self.db, directory), 240)
        if found is None:
            yield self.push("cross_check", False, "交叉复核" + ("超时" if timed_out else f"失败:{str(err)[:80]}")
                            + ",本轮产物保持数据裁决结果")
            return
        self.ir = work
        yield self.push("cross_check", True, build_cleaning.build_step_text(found))
        yield self.push("data_clean", True, build_cleaning.clean_step_text(found))
        try:                                   # DR-070 码表判定转成本体关系(按字典分组关联)
            added = _codebook_relations(self.ir, self.db)
            yield self.push("codebook_links", True, f"码表关系 · 新增 {added} 条(编码字段 → 字典,按分组关联)")
        except Exception as exc:
            yield self.push("codebook_links", False, f"码表关系生成失败:{type(exc).__name__}")

    def triage(self):
        """重复父表、抽样不全和自相矛盾的证据降为候选,再凭已记录的证据分流。"""
        ir = self.ir
        repeated = _dedupe_parents(ir)
        if repeated:
            yield self.push("codebook_links", True,
                            f"同一子键指向多个父表 · {repeated} 条改为候选(保留名称最吻合的父表)")
        limited = _mark_sample_limited(ir, self.db)
        if limited:
            yield self.push("relation_triage", True,
                            f"抽样截断 · {limited} 条关系的一端在本地没有取全,证据标为不完整;"
                            "其中在抽样上成立的转为候选,须由人在源库核对后确认")
            if (at_source := _host.recheck_at_source(ir, self.db)):
                yield self.push("relation_triage", True,
                                f"源库全表核对 · {at_source['verified']} 条恢复为已验证,{at_source['refuted']} 条在全表上不成立,"
                                f"{at_source['failed']} 条未能核对,后两类保持候选")
        isolated = build_quality.isolate_contradictions(ir)
        if isolated:
            yield self.push("relation_triage", True,
                            f"证据自相矛盾 · {isolated} 条已验证关系降为候选,交人工判断,不影响其余关系")
        # DR-073 候选分流:凭已记录的证据自动驳回明显不成立的、暂缓无数据的,其余按证据强弱排出审阅顺序
        sorted_out = relation_triage.triage(ir, keep=set(self.reviewed))
        yield self.push("relation_triage", True,
                        f"候选分流 · 自动驳回 {sorted_out['rejected']} 条 · 无数据暂缓 {sorted_out['deferred']} 条 · "
                        f"待人工审阅 {sorted_out['review']} 条(已按证据强弱排序)")
        if self.reviewed:
            kept = _keep_reviewed(ir, self.reviewed)
            yield self.push("review_kept", True,
                            f"人审结论保留 · 人工决定过的关系 {len(self.reviewed)} 条留在图谱 · "
                            f"放回 {kept['restored']} 条 · 恢复被改写的 {kept['reverted']} 条")

    def verify_scope(self):
        if not self.scope:
            return
        kin = [m for f in self.hints.get("families") or [] if f["representative"] in self.scope for m in f["members"]]
        try:
            build_inputs.verify(self.ir, self.scope, self.base_ir, self.req.include_actions, kin=kin)
        except build_inputs.ScopeError as exc:           # 只接本模块自己的范围核查说明,其余异常不把原文回给调用方
            yield from self.fail(_host.scope_rejection(exc, self.ir, self.scope, self.base_ir))

    # ── 验收、保存与总结 ────────────────────────────────────────────
    def publish(self):
        """验收检查(图结构 + verified 证据契约 + 定义质量 + CQ 可达性)后写入图谱文件。"""
        ir = self.ir
        ir_shape.ensure_scenario(ir).update(object_count=len(ir["objects"]), relation_count=len(ir.get("relations", [])))
        quality = self.quality = build_quality.evaluate(ir, self.req.cqs)
        ir["build_quality"], ir["gaps"] = quality, quality["gaps"]
        with _WRITE_LOCK:
            # 继续构建期间基础本体被另一轮改过(并行的继续构建):不覆盖它,本轮结果另存为一张草案,两份都留着
            if self.base_ir is not None and _stat_sig(self.out_path) != self.base_sig:
                self.conflict = True
                self.key = "built_" + uuid.uuid4().hex[:6]
                self.out_path = confine(WORK, self.key + ".json")
                ir_shape.ensure_scenario(ir)["forked_from"] = self.req.base_graph
            _host.atomic_json(self.out_path, ir)
        if self.conflict:
            yield self.push("merge_conflict", False,
                            f"本轮构建期间「{self.req.base_graph}」已被另一轮构建更新,为避免覆盖,本轮结果另存为草案 {self.key};"
                            "请比较两份后决定保留哪些内容")
        summary = quality["summary"]
        yield self.push("critic", quality["result"] != "fail",  # SSE 类型名为兼容旧客户端保留
                        f"验收检查:{build_quality.result_text(quality['result'])} · 阻断问题 {summary['blocking_issues']} · "
                        f"待审 {summary['review_items']} · {build_quality.cq_status_text(quality['cq'])}")

    def summarize(self):
        ir, req, quality = self.ir, self.req, self.quality
        graph = ir_to_graph(self.key, ir)
        kinds = [o.get("kind") for o in ir.get("objects", [])]
        relations = ir.get("relations", [])
        events, actions = kinds.count("event"), kinds.count("action")
        verified = sum(1 for r in relations if r.get("status") == "verified")
        candidate = len(relations) - verified
        yield self.push("verify", True, f"关系数据验证 · verified {verified} 条 · candidate/其它 {candidate} 条 · "
                                        f"事件对象 {events} 个 · 动作节点 {actions} 个")
        # verified 为 0 时把成因一并说清。多数情况不是裁决失效,而是数据源里没有可对证的表;
        # 只报一个 0 会让用户以为系统坏了,并且不知道下一步该做什么。
        diag = ir_shape.scenario(ir).get("adjudication_diagnostics") or {}
        if diag.get("reason"):
            yield self.push("verify_diagnosis", True, "未产生 verified 关系的原因:" + diag["reason"])
        yield self.status("智能引擎生成本体说明与建模摘要…")
        text = (_host.bounded(lambda: _build_summary(req.q, self.title, ir), 35)
                or _build_rule_summary(self.title, ir))
        yield self.push("narrate", True, f"生成本体说明 · {len(text)} 字")
        stats = {"objects": len(graph["nodes"]), "events": events, "actions": actions,
                 "links": len(graph["edges"]), "verified": verified, "candidate": candidate,
                 "quality_result": quality["result"], "quality_gate": quality["result"]}
        stats.update({k: len(ir.get(k) or []) for k in ('concepts', 'themes', 'derived', 'caveats')})
        yield self.send({
            "type": "done", "graph_key": self.key, "name": self.title, "stats": stats, "summary": text,
            # 迭代信息随 done 一起回传:完成卡要能说清「并入了哪张图、并入了多少」,
            # 否则用户只看到「构建完成」,分不出这轮是新建了一张还是并进了原图。
            "iterated": self.base_ir is not None,
            "conflict": self.conflict,
            "base_graph": req.base_graph or "", "merge": self.merge,
            "iterations": ir_shape.scenario(ir).get("iterations"),
            "method": self.method,
            "evidence": {"tables": len(self.ev["tab_cols"]), "docs": self.ev["n_docs"], "refs": self.ev["refs"]},
            "references": self.references,
            "quality": {"result": quality["result"], "gate": quality["result"], "summary": quality["summary"],
                        "cq": quality["cq"], "references": quality["references"]},
            "note": self.plan.get("note", ""), "elapsed": round(time.time() - self.started, 1)})

    STEPS = (resolve_scope, read_intent, load_base, gather_evidence, propose, annotate, record_manifest, merge_base,
             catalog, ground_names, propose_concepts, witness_arithmetic, record_workload, mine_metrics,
             cross_check, triage, verify_scope, publish, summarize)
