"""本体对话与根因诊断取数(DR-252)。

模型只提出查询,由服务端核对范围和连接条件、只读执行,再把结果交给模型。
不要求引擎自己访问接口:有的引擎没有工具,有工具的也不应绕过这些检查。
"""
import os

MAX_ROUNDS = 2                        # 第二轮用来改写没有通过的查询,或顺着结果再查一次
MAX_QUERIES = 4

SYSTEM_NOTE = ("你由 DataMind 调用。回答需要的本体内容和查询结果都写在消息里。"
               "不要访问其他服务,不要自行读取文件或数据库,不要修改任何内容。"
               "需要更多数据时,按消息里写明的格式提出查询,由 DataMind 执行后把结果交给你。"
               "消息里没有的数据就说没有,不编造。按消息要求的格式作答。")

ASK_RULE = ('{"queries":[{"why":"查什么","sql":"SELECT …"}]}。'
            f"一次最多 {MAX_QUERIES} 条,SQLite 方言的只读 SELECT,每条只返回前 20 行,明细多时先汇总。"
            "只用上面列出的表和列,联表只用列出的 ⋈ 关联键。"
            "涉及时间时先看数据里实际的日期范围,不要假定是今天。")


def attach(runtime):
    """换掉上游引擎自带的系统说明:它让智能体访问另一个服务的端口,并介绍修改本体的接口。
    部署方用环境变量指定了服务地址或说明文件时不改。"""
    if os.environ.get("ONTOLOGY_API") or os.environ.get("CLAUDE_SKILL_FILE"):
        return False
    if not hasattr(runtime, "_skill_system_prompt"):
        return False
    runtime._skill_system_prompt = lambda: SYSTEM_NOTE
    for cls in vars(runtime).values():
        if isinstance(cls, type) and hasattr(cls, "_REMINDER"):
            cls._REMINDER = "（接上文继续。）\n\n"
    return True


def requested(data):
    """模型回复里的查询 → [(说明, SQL)]。"""
    items = data.get("queries") if isinstance(data, dict) else None
    return [(str(x.get("why") or "")[:80], x["sql"].strip()) for x in (items if isinstance(items, list) else [])
            if isinstance(x, dict) and isinstance(x.get("sql"), str) and x["sql"].strip()][:MAX_QUERIES]


def run(items, runner, found):
    """执行查询,结果接在 found 后面,编号从 1 开始连续。相同的语句不重复执行。"""
    seen = {x["sql"] for x in found}
    for why, sql in items:
        if sql in seen:
            continue
        seen.add(sql)
        text = str(runner(sql))
        found.append({"n": len(found) + 1, "why": why, "sql": sql, "result": text,
                      "ok": not text.startswith(("拒绝:", "错误:"))})


def render(found, last=False):
    if not found:
        return ""
    text = "\n\n[查询结果]\n" + "\n\n".join(f"查询 {x['n']}:{x['why']}\n{x['sql']}\n=> {x['result']}" for x in found)
    return text + ("\n\n不能再提出查询,现在给出结论。没有执行成功的查询不能作为依据。" if last else "")


def used(value, found):
    """原因引用的查询编号,只保留执行成功的。"""
    good = {x["n"] for x in found if x["ok"]}
    return sorted({n for n in (value if isinstance(value, list) else []) if type(n) is int and n in good})
