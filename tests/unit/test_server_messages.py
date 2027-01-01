"""服务端提示的英文(DR-266):对照表覆盖全部提示,转换不改动名称和数据。"""
import ast
import glob
import json
import re

import pytest

import server
import srv_messages

CJK = re.compile("[一-龥]")
RAISES = re.compile(r"Error|Refused|Problem|Exception|Conflict|public_error|_err$|^fail")
CATALOG = json.load(open(srv_messages.CATALOG, encoding="utf-8"))


def _text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return ("{}" if left is None else left) + ("{}" if right is None else right)
    return None


def _texts(node):
    found = _text(node)
    if found is not None:
        yield found
    elif isinstance(node, ast.IfExp):
        yield from _texts(node.body)
        yield from _texts(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _texts(value)


def messages():
    """源码里作为 error 返回或随异常抛出的中文提示 → {原文: 文件}。"""
    out = {}
    for path in [*glob.glob("*.py"), *glob.glob("domain_runs/*.py"), *glob.glob("ontology_assets/*.py")]:
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            values = []
            if isinstance(node, ast.Dict):
                values = [v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and k.value == "error"]
            elif isinstance(node, ast.Call):
                values = [k.value for k in node.keywords if k.arg == "error"]
                if RAISES.search(getattr(node.func, "id", getattr(node.func, "attr", ""))):
                    values += node.args
            out.update({t: path for v in values for t in _texts(v) if CJK.search(t)})
    return out


def test_every_message_has_english():
    missing = {t: f for t, f in messages().items() if t not in CATALOG}
    assert not missing, f"在 server_messages_en.json 里补上英文:{missing}"
    stale = set(CATALOG) - set(messages())
    assert not stale, f"源码里已没有这些提示,请从 server_messages_en.json 删除:{stale}"


def test_catalog_is_plain_english_with_the_same_slots():
    for zh, en in CATALOG.items():
        assert en.strip() and zh.count("{}") == en.count("{}"), zh
        assert not CJK.search(en) and "—" not in en, zh


def test_names_are_kept_and_nested_messages_are_translated():
    assert srv_messages.english("指标不存在") == "The metric does not exist"
    assert srv_messages.english("「订单」没有可读的表") == '"订单" has no readable table'
    assert srv_messages.english("第 3 条应用失败: 关系不存在") == "Item 3 could not be applied: The relation does not exist"
    assert srv_messages.english("没有登记过的提示") == "没有登记过的提示"
    assert srv_messages.english("x" * 5000 + "不存在") == "x" * 5000 + "不存在"


@pytest.mark.parametrize("cookie,english", [("en", True), ("zh", False), (None, False), ("fr", False)])
def test_language_follows_the_cookie(cookie, english):
    client = server.app.test_client()
    if cookie:
        client.set_cookie(srv_messages.COOKIE, cookie)
    replies = [client.post("/api/watch", json={"graph": "none"}), client.get("/api/watch/breakdown?month=x"),
               client.post("/api/sql/query", json=[1])]
    for reply in replies:
        assert reply.status_code >= 400
        assert bool(CJK.search(reply.json["error"])) is not english, reply.json
    assert replies[1].json["code"] == "invalid_month"                 # 其余字段不变


def test_data_is_never_changed():
    client = server.app.test_client()
    client.set_cookie(srv_messages.COOKIE, "en")
    plain = server.app.test_client().get("/api/metric/options?graph=demo")
    assert client.get("/api/metric/options?graph=demo").json == plain.json


def test_nested_error_object_keeps_its_code():
    with server.app.test_request_context("/", headers={"Cookie": "datamind_lang=en"}):
        reply = server.jsonify({"error": {"code": "gone", "message": "本体不存在"}})
        reply.status_code = 404
        assert srv_messages.translate_errors(reply).json == {"error": {"code": "gone", "message": "The ontology does not exist"}}


def test_pages_write_the_language_cookie():
    source = open("ui/modules/i18n.js", encoding="utf-8").read()
    assert source.count("remember();") == 2 and f"{srv_messages.COOKIE}=${{lang}}" in source       # 打开页面和切换语言时各写一次
