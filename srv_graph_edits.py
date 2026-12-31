#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图谱的人工修改(DR-259):修改记录、按名称查找对象与关系、逐条应用和重放。"""
import json
import logging
import os
import re
from types import SimpleNamespace
from typing import Any

import ir_shape
import observability
from srv_context import WORK, confine
from graph_view import _graph_uses_object_names
from srv_graph_store import _IR_PIN, _bad_gkey, _pinned, load_ir
from srv_state import _read_record, _ReadProblem

_LOG = logging.getLogger("datamind")
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_graph_edits


def configure_graph_edits(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


# ══ M1: serve_claw 能力原生吸收(不依赖 8091) ══
def _edits_path(key):
    if _bad_gkey(key): key = "__invalid__"      # 非法键落到固定安全名,绝不逃逸 WORK 目录(防写穿越)
    return confine(WORK, f"edits_{key}.json")  # sink 处再裁一次,纵深防御


def _load_edits(key):
    # 与图谱快照同一个严格读取:容忍 BOM,区分不存在、损坏、无权限和被占用;
    # 损坏时报错而不是当成空 —— 追加编辑的路径读完就写回,当成空会丢掉全部历史编辑
    path = _edits_path(key)
    # 多数图谱没有编辑文件且每次请求要读多次:先判存在,免得严格读取为等并发改名而反复小睡
    doc = _read_record(path, "编辑记录") if os.path.exists(path) else None
    if doc is None:
        return {"version": 1, "ops": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("ops"), list):
        raise _ReadProblem("编辑记录格式错误，应包含编辑列表", 422)
    return doc


REVIEW_OPS = ("confirm_relation", "reject_relation", "confirm_semantic", "reject_semantic")
# DataMind 本地算子:apply_any 里自己实现、完全不依赖上游引擎的那些。
# 引擎离线时这些必须照常放行 —— 曾经只列了 set_alias,导致本地已实现的改动词/改基数/
# 增删关系被 503 挡回「编辑引擎未就绪」,而它们根本不需要引擎。test_all.py 的
# QS11 用 AST 核对本表与 apply_any 的实际分支一致,防止再次漂移。
LOCAL_OPS = ("set_alias", "add_alias", "confirm", "remove_object", "verb", "set_card",
             "remove_relation", "add_relation")


def _rels(ir):
    """关系列表 + 端点键名(IR 形状兼容规则收于 ir_shape,此处保留 create 语义)。"""
    return ir_shape.rels(ir, create=True)


def _okey(ir, s):
    """把对象的任意指代(主键/中文名/表名/别名)规范化为主键;找不到就原样返回。"""
    o = _find_obj_any(ir, s)
    return str(o.get("id") or o.get("name")) if o else str(s)


def _find_rel_any(ir, rid):
    """按 rel:<源>-><目标>[#<角色>] 找关系。没写角色而这对对象之间有多条关系时抛 ValueError,
    不替调用方挑一条(DR-114):评审结论落到哪种业务关系上必须是明确的。"""
    ref = ir_shape.parse_rel_ref(rid)
    if not ref: return None
    return _relation_by_role(ir, *ref)


def _relation_by_role(ir, source, target, role):
    """未指定角色时优先取唯一的无角色关系，其他多重匹配均需明确角色。"""
    src, dst = _okey(ir, source), _okey(ir, target)
    rows, ks, kt = ir_shape.rels(ir)
    names = ir_shape.object_aliases(ir.get("objects") or [])
    found = [row for row in rows
             if names.get(row.get(ks), row.get(ks)) == src and names.get(row.get(kt), row.get(kt)) == dst]
    if role is not None:
        found = [row for row in found if ir_shape.rel_role(row) == role.strip()]
    elif len(found) > 1:
        plain = [row for row in found if not ir_shape.rel_role(row)]
        if len(plain) == 1:
            return plain[0]
    if len(found) > 1:
        raise ValueError(f"{src} 与 {dst} 之间有多条匹配关系，请核对关系角色和重复记录。"
                         + "、".join(ir_shape.rel_ref(row) for row in found))
    return found[0] if found else None


def _find_obj_any(ir, oid):
    """按主键定位对象;主键不中时再按中文名、表名、业务别名找。

    对话式改本体时,人和模型都会用中文名指代(如 obj:销售订单),而主键是英文
    (SalesOrder)—— 只认主键会让「照着助手的提议点确认」直接报「对象不存在」。
    仅在主键无匹配时才降级匹配,避免中文名重名时抢掉精确命中。"""
    key = str(oid); low = key.lower()
    objs = ir.get("objects", [])
    # 按条件分轮,而不是逐对象把三种条件一起试:后者会让靠前对象的表名
    # 压过靠后对象的中文名,命中谁取决于对象顺序,不可预期
    # 主键唯一,直接命中;中文名、表名、别名可能被多个对象共用:同一轮命中多个时报错并列出候选,
    # 不按对象顺序替调用方挑一个(否则改别名、确认、删除会落到排在前面的那个对象上)
    for probe in (lambda o: str(o.get("id") or o.get("name")) == key,
                  lambda o: str(o.get("cn") or "") == key,
                  lambda o: str(o.get("table") or "").lower() == low,
                  lambda o: any(str(a) == key for a in (o.get("aliases") or []))):
        hits = [o for o in objs if probe(o)]
        if len(hits) > 1:
            raise ValueError(f"「{key}」对应多个对象,请用主键指明:"
                             + "、".join(str(o.get("id") or o.get("name")) for o in hits))
        if hits: return hits[0]
    return None


def _stamp_review(x, op):
    """把评审人/意见/时间盖到元素上(op 内字段随编辑日志持久化,回放确定)"""
    reason = (op.get("reason") or "").strip()
    if reason: x["review_reason"] = reason
    if op.get("reviewer"): x["review_by"] = op["reviewer"]
    if op.get("ts"): x["review_time"] = op["ts"]


def apply_any(ir, op):
    """白名单编辑统一入口:关系类算子(人审通过/否决 + 动词/基数/增删)与对象确认/删除本地实现、
    两种 IR 形状通吃;其余算子(属性类等)沿用平台 apply_op。人审规范:人只产生 asserted,永不冒充 verified(错误关系控制)。"""
    kind = op.get("op"); t = op.get("target", "")
    params = op.get("params") or {}; reason = (op.get("reason") or "").strip()
    if kind in ('confirm_semantic', 'reject_semantic'):
        import workload_concepts
        if not op.get('reviewer'):
            raise ValueError('业务语义确认须填写评审人')
        if kind == 'reject_semantic' and not reason:
            raise ValueError('否决须填写原因')
        parts = str(t).split(':')
        if len(parts) != 3 or parts[0] != 'semantic' or parts[1] not in ('concepts', 'themes', 'derived', 'caveats'):
            raise ValueError('语义目标格式错误')
        c = next((c for c in ir.get(parts[1]) or [] if workload_concepts.proposal_id(parts[1], c) == parts[2]), None)
        if c is None:
            raise ValueError('语义提议不存在或绑定已改变，请刷新后复核')
        c['status'] = 'asserted' if kind == 'confirm_semantic' else 'rejected'
        c['semantic_status'] = 'approved' if kind == 'confirm_semantic' else 'rejected'
        c['human_review'] = c['semantic_status']
        _stamp_review(c, op)
        return
    if kind == "confirm":                      # 确认候选对象(两种形状)
        o = _find_obj_any(ir, t.replace("obj:", "", 1))
        if not o: raise ValueError(f"对象不存在: {t}")
        o["confirmed"] = True
        if "candidate" in o: o["candidate"] = False
        _stamp_review(o, op)
        return
    if kind == "set_alias":                    # DR-027 业务别名:让业务用语可锚定到本体对象
        o = _find_obj_any(ir, t.replace("obj:", "", 1))
        if not o: raise ValueError(f"对象不存在: {t}")
        raw = params.get("aliases")
        if isinstance(raw, str): raw = [x for x in re.split(r"[,，、;；\s]+", raw) if x]
        if not isinstance(raw, list): raise ValueError("params.aliases 需为列表或分隔字符串")
        # 上限在去重前校验:否则「21 个相同别名」去重后剩 1 个而绕过限制,
        # 大批量输入即可绕开防线(去重是清洗,不是防线)
        if len(raw) > 20: raise ValueError("别名过多(上限 20)")
        seen, out = set(), []
        for a in raw:
            a = str(a).strip()[:40]
            # 与对象自身名称重复的别名无意义(锚定本就能命中),去重后丢弃
            if not a or a in seen or a in (o.get("cn"), o.get("name"), o.get("id"), o.get("table")):
                continue
            seen.add(a); out.append(a)
        o["aliases"] = out
        _stamp_review(o, op)
        return
    if kind == "add_alias":                    # DR-242 在已有别名后追加一个,不改动其他别名
        o = _find_obj_any(ir, t.replace("obj:", "", 1))
        if not o: raise ValueError(f"对象不存在: {t}")
        alias = str(params.get("alias") or "").strip()[:40]
        if not alias: raise ValueError("params.alias 不能为空")
        owner = next((x for x in ir.get("objects") or [] if x is not o and alias in ir_shape.obj_names(x)), None)
        if owner: raise ValueError(f"「{alias}」已经是对象「{owner.get('cn') or owner.get('name')}」的名称")
        existing = o.get("aliases") or []
        existing = [existing] if isinstance(existing, str) else list(existing)
        if alias not in ir_shape.obj_names(o):
            if len(existing) >= 20: raise ValueError("别名过多(上限 20)")
            o["aliases"] = [*existing, alias]
        _stamp_review(o, op)
        return
    if kind == "remove_object":                # 删对象(两种形状),级联删其关系
        o = _find_obj_any(ir, t.replace("obj:", "", 1))
        if not o: raise ValueError(f"对象不存在: {t}")
        # 用对象自身的主键做级联,不能用调用方传来的指代 —— 传中文名时二者不同,
        # 拿中文名去筛关系会一条都匹配不上,删完对象留下悬空关系
        oid = str(o.get("id") or o.get("name"))
        ir["objects"].remove(o)
        rels, ks, kt = _rels(ir)
        rels[:] = [l for l in rels if str(l.get(ks)) != str(oid) and str(l.get(kt)) != str(oid)]
        return
    if kind in ("confirm_relation", "reject_relation", "verb", "set_card", "remove_relation", "add_relation"):
        rels, ks, kt = _rels(ir)
        if kind == "add_relation":
            m = re.match(r"^(.+?)->(.+)$", t.replace("rel:", "", 1))
            if not m: raise ValueError("add_relation 目标格式: rel:<source>-><target>")
            src, dst = _okey(ir, m.group(1)), _okey(ir, m.group(2))
            ids = {str(o.get("id") or o.get("name")) for o in ir.get("objects", [])}
            if src not in ids or dst not in ids: raise ValueError("源/目标对象不存在")
            if src == dst: raise ValueError("不允许自环关系")
            if _find_rel_any(ir, t): raise ValueError("该关系已存在")
            verb = (params.get("verb") or "关联").strip()
            if not verb or len(verb) > 12 or re.search(r"[<>\"'&]", verb): raise ValueError("verb 1~12字, 不含 < > \" ' &")
            card = params.get("card") if params.get("card") in ("1:N", "N:1", "1:1", "N:N") else "N:1"
            nl = {ks: src, kt: dst, "verb": verb, "card": card, "status": "asserted",
                  "human_review": "approved", "review_reason": reason or "人工新增"}
            _stamp_review(nl, op)
            rels.append(nl)
            return
        l = _find_rel_any(ir, t)
        if not l: raise ValueError(f"关系不存在: {t}(格式 rel:<source>-><target>,同一对对象有多条关系时追加 #<角色>)")
        if kind == "confirm_relation":     # 人审通过:candidate/gap/rejected → asserted;verified 只记通过、不动状态
            l.setdefault("review_prior_status", l.get("status"))   # 原判在此刻定格:改写 status 后就再也反推不出来
            if l.get("status") != "verified": l["status"] = "asserted"
            l["human_review"] = "approved"
            _stamp_review(l, op)
            return
        if kind == "reject_relation":      # 人审否决:标 rejected,渲染剔除;记录留痕,可撤销
            l.setdefault("review_prior_status", l.get("status"))   # 同上:先存原判,再改写
            l["status"] = "rejected"; l["human_review"] = "rejected"
            _stamp_review(l, op)
            return
        if kind == "verb":
            verb = (params.get("verb") or "").strip()
            if not verb or len(verb) > 12 or re.search(r"[<>\"'&]", verb): raise ValueError("verb 需要 1~12 字中文动词, 不含 < > \" ' &")
            l["verb"] = verb
            _stamp_review(l, op)
            return
        if kind == "set_card":
            card = params.get("card")
            if card not in ("1:N", "N:1", "1:1", "N:N"): raise ValueError("card 须为 1:N/N:1/1:1/N:N")
            l["card"] = card
            return
        if kind == "remove_relation":
            rels.remove(l)
            return
    return _apply_upstream_edit(ir, op)


def _apply_upstream_edit(ir, op):
    import serve_claw as SC
    if op.get("op") != "rename" or not _graph_uses_object_names(ir):
        return SC.apply_op(ir, op)
    # 构建图谱用 name 定位对象。为上游编辑器提供 id，同时保留其校验和人工修改依据。
    from copy import deepcopy
    key = op.get("target", "").removeprefix("obj:")
    obj = next((o for o in ir["objects"] if o.get("name") == key), None)
    if obj is None:  # 兼容按 id 记录的历史操作
        obj = next((o for o in ir["objects"] if o.get("id") == key), None)
    if obj is None:
        raise ValueError(f"对象不存在: {key}")
    edited = deepcopy(obj)
    edited.update(id=key, cn=obj.get("cn") or key)
    previous = SC.apply_op({**ir, "objects": [edited]}, op)
    obj["cn"] = edited["cn"]
    if "evidence" in edited:
        obj["evidence"] = edited["evidence"]
    return previous


# 回放失败的编辑操作(DR-097):图谱键 → [{index, op, target, error}]。每次回放后整体替换。
_EDIT_REPLAY_FAILED: dict[str, list] = {}


def edit_replay_failures(key):
    """最近一次回放该图谱编辑记录时没能应用的操作;全部应用成功时为空列表。"""
    return list(_EDIT_REPLAY_FAILED.get(key) or [])


def load_ir_edited(key):
    """IR + 编辑日志回放(草案层,不动构建产物;与 serve_claw 同机制)

    某条操作应用不上(目标关系已不在图谱里、记录文件损坏)时,其余操作照常应用,
    失败的那条记入 edit_replay_failures(key) 并计数(DR-097)。此前异常被直接吞掉:
    人工确认过的结论从视图里消失,接口照常返回 200,没有任何线索。"""
    import asset_lifecycle
    fixed=asset_lifecycle.effective(_host.QA_HOST,key)
    if fixed is not None:return fixed
    ir = load_ir(key)
    if not ir: return None
    ir = json.loads(json.dumps(ir))
    failed = []
    try:
        ops = _load_edits(key)["ops"]
    except Exception as e:                                      # noqa: BLE001
        ops = []
        failed.append({"index": -1, "op": "(编辑记录)", "target": "", "error": "编辑记录无法读取:" + type(e).__name__})
    if _pinned(key):
        ops = ops[:_IR_PIN.get()[key]]  # type: ignore[index]
    return _replay_ir(key, ir, ops, failed)


def _replay_ir(key, ir, ops, failed=None):
    """DR-158: one replay path for raw files, fixed versions and feedback pins."""
    failed = [] if failed is None else failed
    for i, op in enumerate(ops):
        try: apply_any(ir, op)
        except Exception as e:                                  # noqa: BLE001
            _op = op if isinstance(op, dict) else {}
            failed.append({"index": i, "op": str(_op.get("op") or "?")[:40], "target": str(_op.get("target") or "")[:120],
                           "error": (str(e) or type(e).__name__)[:160]})
    if failed and failed != _EDIT_REPLAY_FAILED.get(key):       # 同一批失败只记一次,不随每次读取重复计数
        observability.count("ontology.edit_replay_failed", len(failed))
        _LOG.warning("图谱 %s 有 %d 条编辑操作回放失败,首条:%s %s", key, len(failed), failed[0]["op"], failed[0]["error"])
    if failed: _EDIT_REPLAY_FAILED[key] = failed
    else: _EDIT_REPLAY_FAILED.pop(key, None)
    return ir


def _reviewed_relations(key):
    """人工在该图谱上做过决定的关系:{(源对象, 目标对象, 角色): approved|rejected}(读编辑记录回放后的视图)。"""
    ir = load_ir_edited(key) if key else None
    if not ir: return {}
    rels, _ks, _kt = _rels(ir)
    return {ir_shape.rel_id(l): l["human_review"] for l in rels if isinstance(l, dict) and l.get("human_review")}
