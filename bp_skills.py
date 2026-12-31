#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建技能 blueprint(DR-021、DR-022、DR-051、DR-259)。

路由(10):GET /api/build/skills 列表、GET /api/build/skill/<name> 正文,POST save、delete、restore、
from_graph、upload,以及 POST /api/build/skill_compare 对比构建和它的 status、results。
内置技能的改写写成工作目录里的覆盖件,删除只记名字,默认内容不动。"""
import contextvars
import glob
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, jsonify, request

import database_scope
import ir_shape
import skill_registry
from srv_context import DB, WORK, _WRITE_LOCK, _atomic_bytes, _atomic_text, confine
from srv_state import _for_write, _load_json, _public_error

bp_skills = Blueprint("skills", __name__)
_deps: dict = {}
_BUILD_SKILL_D = os.path.join(WORK, "custom_skills")
_BUILD_SKILL_DESC = {
    "ontology-semi-auto": "机器提议→语义复核→数据验证→确定性验收检查→人工复核，关系证据可追溯",
    "ontology-build": "上游兼容技能：从数据库、代码和可解析文档提出本体候选；新任务建议使用 ontology-semi-auto",
    "gov-app-ontology-build": "上游兼容技能：提出对象、动作和事件并绑定治理资产；结论仍须按当前验收规则复核",
    "ontology-forge": "上游兼容技能：生成 RDF/OWL 与 SHACL 候选产物；不自动证明符合行业标准",
    "ontology-agentic": "上游兼容技能：按范围、来源、提议、数据验证、复核和修订分步执行",
    "auto-ontology": "上游兼容技能：查询和补充既有本体；新增语义保持候选状态直至人工确认"}

def configure_skills(**deps):
    """由主应用注入:内置技能目录 roots、文件与图谱读写,以及对比构建用到的取证、抽取和裁决。"""
    _deps.update(deps)


def read_skill_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


@bp_skills.get("/api/build/skills")
def build_skills():
    """内置本体构建技能 + 用户上传的自定义技能说明"""
    out, tombs, builtin_names = [], skill_tombs(), set()
    for item in builtin_skill_entries():
        n = item["name"]; builtin_names.add(n)
        if n in tombs: continue                       # 用户已删除:列表里不再出现
        ov = custom_skill_path(n)                    # 被改写则以覆盖件的描述为准
        desc = _BUILD_SKILL_DESC.get(n) or item["description"]
        desc_en = (item.get("meta") or {}).get("description-en", "")
        if ov:
            txt = read_skill_text(ov)
            meta = skill_registry.front_matter(txt)
            fm = meta.get("description")
            if fm: desc = fm[:140]
            desc_en = meta.get("description-en", "")
        out.append({"name": n, "desc": desc, "desc_en": desc_en[:300], "builtin": True, "runnable": item["runnable"],
                    "editable": True, "overridden": bool(ov)})
    for nm in sorted(custom_skill_names() - builtin_names - tombs):
        f = custom_skill_path(nm)
        if f:
            txt = read_skill_text(f)
            # 摘要一律走注册表的 front matter 解析(单一实现);没写 front matter 的
            # 自定义技能退回正文首段,不去正文里搜 description: —— 那会把字段示例当摘要。
            fm = skill_registry.front_matter(txt).get("description")
            out.append({"name": nm, "desc": (fm or skill_registry.skill_body(txt)[:120]).strip()[:140],
                        "builtin": False, "runnable": False, "editable": True, "overridden": False})
    # 已隐藏的内置技能也回传(带 hidden 标记),否则删完就再也点不到「恢复默认」,
    # 「可恢复」就成了空话。界面把它们收在列表末尾一行,不占正常卡片位。
    for n in sorted(tombs & builtin_names):
        out.append({"name": n, "desc": _BUILD_SKILL_DESC.get(n) or "", "builtin": True,
                    "runnable": False, "editable": True, "overridden": False, "hidden": True})
    return jsonify(out)

# ── 技能管理(DR-021 · DR-051):浏览/新建/编辑/删除;内置可改写与隐藏(覆盖层+墓碑,可恢复默认);
#    技能正文真正注入构建建模规则,改写优先于默认内容 ──
_SKILL_NAME_RE = re.compile(r"^[\w\-]{1,40}$")           # \w 含中文;禁路径字符

def builtin_skill_entries():
    return skill_registry.discover(_deps["roots"])

def builtin_skill_names():
    return {item["name"] for item in builtin_skill_entries()}

def builtin_skill_dir(name):
    item = skill_registry.find(name, _deps["roots"])
    return item["directory"] if item else None

def custom_skill_names():
    return {os.path.splitext(os.path.basename(path))[0]
            for extension in ("*.md", "*.txt")
            for path in glob.glob(os.path.join(_BUILD_SKILL_D, extension)) if os.path.isfile(path)}


def custom_skill_path(name):
    name = _deps["safe_name"](name)
    for ext in (".md", ".txt"):
        p = confine(_BUILD_SKILL_D, name + ext)
        if os.path.exists(p): return p
    return None

_SKILL_TOMB_F = os.path.join(WORK, "skill_deleted.json")

def skill_tombs():
    """被用户删除的技能名集合。

    内置技能的正文随仓分发(skills_seed/)或来自上游引擎目录,直接删文件有两个问题:
    一是仓库文件被改动,下次 git checkout 又回来,用户以为没删掉;二是上游目录不归
    本服务管辖,根本删不得。故删除记为墓碑——列表里消失、构建不再注入,而默认内容
    原样保留,随时可「恢复默认」。自定义技能仍是真删文件。
    """
    v = _load_json(_SKILL_TOMB_F)
    return {str(x) for x in v} if isinstance(v, list) else set()

def _tombs_for_write():
    return _for_write(_SKILL_TOMB_F, "技能删除记录", list, skill_tombs)

def _skill_tombs_save(names):
    _deps["write_json"](_SKILL_TOMB_F, sorted(names))

@bp_skills.get("/api/build/skill/<name>")
def build_skill_get(name):
    """浏览技能内容。自定义与内置一律可编辑;内置额外回传目录清单与是否已被改写。"""
    if not _SKILL_NAME_RE.match(name): return jsonify({"error": "非法技能名"}), 400
    p = custom_skill_path(name)
    if p:
        try:
            content = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return jsonify({"error": "技能说明读取失败"}), 500
        builtin = name in builtin_skill_names()
        return jsonify({"name": name, "builtin": builtin, "editable": True, "content": content,
                        "overridden": builtin})          # 内置且存在覆盖件 = 已被改写,可恢复默认
    d = builtin_skill_dir(name)
    if d:
        sk = os.path.join(d, "SKILL.md")
        content = open(sk, encoding="utf-8", errors="replace").read() if os.path.exists(sk) else "(该内置技能无 SKILL.md 说明)"
        files = sorted(os.path.basename(x) for x in glob.glob(os.path.join(d, "*")))[:20]
        return jsonify({"name": name, "builtin": True, "editable": True, "content": content,
                        "overridden": False, "files": files})
    return jsonify({"error": "技能不存在"}), 404

@bp_skills.post("/api/build/skill/save")
def build_skill_save():
    """新建/编辑技能(在线编辑器)。内置技能同样可改:改动写成 workdir 覆盖件,默认内容保留。"""
    body = request.json or {}
    name = str(body.get("name") or "").strip()
    content = str(body.get("content") or "")
    if not _SKILL_NAME_RE.match(name): return jsonify({"error": "技能名须为 1~40 字中英文/数字/下划线/连字符"}), 400
    if not content.strip(): return jsonify({"error": "技能内容不能为空"}), 400
    if len(content) > 200_000: return jsonify({"error": "技能内容过大(上限 200KB)"}), 400
    # 内置技能同样可编辑:改动写成 workdir 里的覆盖件,默认内容不动,故随时可恢复默认。
    # 直接改 skills_seed/ 会弄脏仓库且下次 checkout 即失效,上游引擎目录更不归本服务管辖。
    builtin = name in builtin_skill_names()
    os.makedirs(_BUILD_SKILL_D, exist_ok=True)
    p = custom_skill_path(name) or confine(_BUILD_SKILL_D, name + ".md")
    with _WRITE_LOCK:
        tombs = _tombs_for_write()      # 先读后写:删除记录读不出时不保存,免得只改了一半
        _atomic_text(p, content)
        if name in tombs:                    # 保存即恢复:被删过的名字重新出现在列表里
            tombs.discard(name); _skill_tombs_save(tombs)
    # 软校验:技能规范要求 YAML front-matter 携带 description(列表与技能摘要都读它)。
    # 缺失不拒绝——正文照常注入构建;但给出提示,否则列表只能截正文前 120 字凑数。
    # 判定走与列表同一个解析器:两处若各写一套正则,就会出现「保存时说缺、列表里却
    # 显示得好好的」这类自相矛盾的反馈。
    hint = ""
    if not skill_registry.front_matter(content).get("description"):
        hint = "建议在文件头加 YAML front-matter(name/description):技能列表与摘要都读 description"
    return jsonify({"ok": True, "name": name, "builtin": builtin, "overridden": builtin,
                    **({"hint": hint} if hint else {})})

@bp_skills.post("/api/build/skill/delete")
def build_skill_delete():
    name = str((request.json or {}).get("name") or "").strip()
    if not _SKILL_NAME_RE.match(name): return jsonify({"error": "非法技能名"}), 400
    builtin = name in builtin_skill_names()
    with _WRITE_LOCK:
        # 存在性在锁内判断:两个删除请求同时到达时,后到的一个看到的是已删除的状态,回 404 而不是 500
        p = custom_skill_path(name)
        tombs = _tombs_for_write() if builtin else set()  # 严格重读:读不出就中止,不用空集合覆盖其余删除记录
        if (not builtin and not p) or (builtin and name in tombs):
            return jsonify({"error": "技能不存在"}), 404
        if p:
            try:
                os.remove(p)                 # 覆盖件是本服务写的,真删
            except FileNotFoundError:
                if not builtin:
                    return jsonify({"error": "技能不存在"}), 404
        if builtin:
            # 默认内容随仓分发或来自上游目录,不动文件,记墓碑即可:列表消失、构建不注入,
            # 但「恢复默认」还能把它找回来。真删文件会弄脏仓库,且对上游目录无权限。
            tombs.add(name); _skill_tombs_save(tombs)
    return jsonify({"ok": True, "restorable": builtin})

@bp_skills.post("/api/build/skill/restore")
def build_skill_restore():
    """恢复内置技能的默认内容:撤销改写与删除。自定义技能无默认版本,不适用。"""
    name = str((request.json or {}).get("name") or "").strip()
    if not _SKILL_NAME_RE.match(name): return jsonify({"error": "非法技能名"}), 400
    if name not in builtin_skill_names():
        return jsonify({"error": "该技能没有默认版本可恢复(自定义技能删除后不可恢复)"}), 400
    with _WRITE_LOCK:
        tombs = _tombs_for_write()
        p = custom_skill_path(name)
        if p: os.remove(p)
        if name in tombs:
            tombs.discard(name); _skill_tombs_save(tombs)
    return jsonify({"ok": True, "name": name})

@bp_skills.post("/api/build/skill/from_graph")
def build_skill_from_graph():
    """#3 构建产物→保存为技能:从图谱提取 动词表/类型分布/定义风格 → 生成自定义技能(确定性,不经 LLM)。"""
    from collections import Counter
    body = request.json or {}
    gk = body.get("graph") or ""
    if _deps["bad_key"](gk): return jsonify({"error": "非法图谱键"}), 400
    ir = _deps["load_graph"](gk)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    rels = ir_shape.rels(ir, create=True)[0]
    verbs = Counter((r.get("verb") or "关联") for r in rels if r.get("status") in ("verified", "asserted"))
    kinds = Counter((o.get("kind") or "object") for o in ir.get("objects", []))
    defs = [(o.get("cn") or o.get("name") or "", (o.get("definition") or "").strip())
            for o in ir.get("objects", []) if (o.get("definition") or "").strip()][:2]
    gname = ir_shape.scenario(ir).get("name") or gk
    gname = str(gname).strip()[:30]
    name = str(body.get("name") or "").strip() or ("from-" + re.sub(r"[^\w\-]+", "-", gk)[:24])
    lines = [f"---\ndescription: 从构建产物「{gname}」保存的建模规范(动词表/类型分布/定义风格)\n---\n",
             f"## 来源\n构建产物 `{gk}`(对象 {len(ir.get('objects', []))} · 已验证/断言关系 {sum(verbs.values())}),保存于 {time.strftime('%Y-%m-%d')}。\n",
             "## 关系动词表(建模时优先沿用)"]
    lines += [f"- {v}({n} 次)" for v, n in verbs.most_common(8)] or ["-(该图谱暂无已验证关系)"]
    lines.append("\n## 对象类型分布(kind 判定参照)")
    lines += [f"- {k}:{n} 个" for k, n in kinds.most_common()]
    if defs:
        lines.append("\n## 定义风格样例(属加种差,非循环)")
        lines += [f"- 「{cn}」:{d[:120]}" for cn, d in defs]
    lines.append("\n## 规范\n1. 关系动词优先复用上表,不新造同义动词;\n2. 单据/台账/目录类信息记录判 kind=ice,勿与物理实体混淆;\n3. 定义用「属加种差」句式,定义体不得复用被定义术语本身。")
    content = "\n".join(lines)
    if not _SKILL_NAME_RE.match(name): return jsonify({"error": "技能名非法"}), 400
    if name in builtin_skill_names(): return jsonify({"error": "技能名与内置冲突,请换名"}), 400
    os.makedirs(_BUILD_SKILL_D, exist_ok=True)
    with _WRITE_LOCK:
        _atomic_text(confine(_BUILD_SKILL_D, name + ".md"), content)
    return jsonify({"ok": True, "name": name, "verbs": dict(verbs.most_common(8)), "chars": len(content)})

# ── #1 技能对比实验(DR-022):同一构建目标 × 两组技能,各跑一次真实构建,对比产物 ──
_SKILL_CMP_F = os.path.join(WORK, "skill_compare.json")
SKILL_CMP_JOB = {"running": False, "progress": "", "started": ""}

def _build_stats(ir):
    from collections import Counter
    objs = ir.get("objects", [])
    rels = ir_shape.rels(ir, create=True)[0]
    ok_rels = [r for r in rels if r.get("status") in ("verified", "asserted")]
    return {"objects": len(objs), "relations": len(rels),
            "verified": sum(1 for r in rels if r.get("status") == "verified"),
            "verbs": dict(Counter((r.get("verb") or "关联") for r in ok_rels).most_common(6)),
            "kinds": dict(Counter((o.get("kind") or "object") for o in objs).most_common()),
            "def_coverage": round(sum(1 for o in objs if (o.get("definition") or "").strip()) * 100.0 / max(1, len(objs)), 1)}

def _run_skill_compare(query, arms):
    """技能对比线程入口;异常时把任务标回未运行(DR-098),不让它卡在「进行中」。"""
    try:
        _skill_compare(query, arms)
    except Exception as e:                                      # noqa: BLE001
        SKILL_CMP_JOB.update(running=False, progress=_public_error(e, "对比中断"))


def _skill_compare(query, arms):
    """两组顺序真实构建(LLM 抽取+关系数据验证,不走降级路径);每组落一个 built_* 产物。"""
    out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "query": query, "arms": []}
    for i, skills in enumerate(arms):
        label = chr(65 + i)
        SKILL_CMP_JOB["progress"] = f"{label} 组构建中(技能:{'、'.join(skills) or '无'})"
        ev = _deps["gather_evidence"](_deps["active_db"]())
        # 默认参数绑定当轮的 ev/skills:_bounded 超时后守护线程仍在跑,若下一轮重新赋值,
        # 闭包按引用取值会读到下一轮的证据。绑定后每轮各用各的,与循环推进解耦。
        extracted = _deps["bounded"](lambda ev=ev, skills=skills: _deps["extract"](query, ev, skills), 640)
        arm = {"label": label, "skills": skills, "ok": False}
        if extracted and extracted.get("objects"):
            key = "built_" + uuid.uuid4().hex[:6]
            ir = _deps["adjudicate"](_deps["active_db"](), f"技能对比-{label}组", extracted, ev)
            ir["build_manifest"] = {"source": {"id": (_deps["active_source"]() or {}).get("id") or "demo", "name": (_deps["active_source"]() or {}).get("name") or database_scope.main_source(DB)["name"]}}
            _deps["write_json"](os.path.join(WORK, key + ".json"), ir)
            arm.update(ok=True, key=key, stats=_build_stats(ir))
        else:
            arm["error"] = "未提取到本体对象，可能是模型调用失败或超时"
        out["arms"].append(arm)
        _deps["write_json"](_SKILL_CMP_F, out)               # 每组落盘
    SKILL_CMP_JOB.update(running=False, progress="完成")

@bp_skills.post("/api/build/skill_compare")
def skill_compare_run():
    """启动技能对比:{query?, skills_a:[], skills_b:[]};后台跑两次真实构建(约 4-10 分钟)。"""
    body = request.json or {}
    query = body.get("query", "")
    arms = [body.get(k, []) for k in ("skills_a", "skills_b")]
    if not isinstance(query, str) or any(
        not isinstance(group, list) or len(group) > 5 or any(not isinstance(s, str) for s in group)
        for group in arms
    ):
        return jsonify({"error": "查询须为文字，每组最多选择五项技能"}), 400
    query = query.strip() or "从当前数据库自动识别核心对象、事件与关系，构建一张可审计的企业本体"
    known = (builtin_skill_names() | custom_skill_names()) - skill_tombs()
    bad = [s for group in arms for s in group if s not in known]
    if bad:
        return jsonify({"error": f"技能不存在: {', '.join(bad)}"}), 400
    ctx = contextvars.copy_context()
    worker = threading.Thread(target=ctx.run, args=(_run_skill_compare, query, arms), daemon=True)
    with _WRITE_LOCK:
        if SKILL_CMP_JOB["running"]:
            return jsonify({"error": "对比实验进行中", "job": SKILL_CMP_JOB}), 409
        SKILL_CMP_JOB.update(running=True, progress="启动", started=time.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            worker.start()
        except RuntimeError:
            SKILL_CMP_JOB.update(running=False, progress="启动失败")
            raise
    return jsonify({"ok": True}), 202

@bp_skills.get("/api/build/skill_compare/status")
def skill_compare_status(): return jsonify(SKILL_CMP_JOB)

@bp_skills.get("/api/build/skill_compare/results")
def skill_compare_results():
    try: return jsonify(json.load(open(_SKILL_CMP_F)))
    except Exception: return jsonify({"empty": True})

@bp_skills.post("/api/build/skill/upload")
def build_skill_upload():
    """上传自定义技能说明(仅收 .md/.txt 的 SKILL 说明,不收可执行文件,防任意代码)"""
    os.makedirs(_BUILD_SKILL_D, exist_ok=True); saved = []
    for f in request.files.getlist("files"):
        # 与另外两个上传入口(build_upload / 聊天附件)统一走 _safe_fname + _confined。
        # 这里原有的 basename + 白名单正则 + 强制后缀本身已挡住穿越,但各写各的意味着
        # 一旦有人放宽那条正则,防线就随之失守;裁决收在一处才不会各自漂移。
        fn = _deps["safe_name"](f.filename or "skill.md")
        if not re.match(r"^[\w\-. ]+$", fn): continue
        if not fn.lower().endswith((".md", ".txt")): fn = re.sub(r"\.\w+$", "", fn) + ".md"
        try:
            _atomic_bytes(confine(_BUILD_SKILL_D, fn), f.read()); saved.append(fn)
        except (OSError, ValueError):        # ValueError = _confined 判定越界
            pass
    return jsonify({"saved": saved})
