"""动作工具的声明、审批权限和返回结果。"""
import pytest

mcp = pytest.importorskip("mcp_action_server")


class TestToolDeclarations:
    def test_required_params_are_declared_in_schema(self):
        by = {t["name"]: t for t in mcp.TOOLS}
        assert set(by["invoke_action"]["inputSchema"]["required"]) == {
            "action_id", "params", "operator"}
        assert by["get_action_status"]["inputSchema"]["required"] == ["id"]

    def test_all_tool_params_have_descriptions(self):
        for tool in mcp.TOOLS:
            for name, schema in tool["inputSchema"]["properties"].items():
                description = schema.get("description", "")
                assert isinstance(description, str) and description.strip(), (
                    f"{tool['name']}.{name} has no parameter description")

    def test_read_only_tools_are_annotated_as_such(self):
        """注解让客户端能做审批分流:读工具免打扰,写工具才需要提示用户。"""
        by = {t["name"]: t["annotations"] for t in mcp.TOOLS}
        assert by["list_actions"]["readOnlyHint"] is True
        assert by["get_action_status"]["readOnlyHint"] is True
        assert by["invoke_action"]["readOnlyHint"] is False

    def test_invoke_is_non_destructive_and_non_idempotent(self):
        """发起动作只追加记录(非破坏),但重复调用会产生两条记录(非幂等)。"""
        a = next(t["annotations"] for t in mcp.TOOLS if t["name"] == "invoke_action")
        assert a["destructiveHint"] is False and a["idempotentHint"] is False


class TestGovernanceBoundary:
    """治理边界:Agent 只能提议改变,不能批准改变。"""

    def test_approval_is_never_exposed_as_a_tool(self):
        names = {t["name"] for t in mcp.TOOLS}
        assert not (names & {"approve_action", "deny_action", "approve", "deny"})
        assert names == {"list_actions", "invoke_action", "get_action_status",
                         "search_concept", "describe_metric", "query_metric", "check_sql",
                         "search_docs", "check_readiness"}
        # DR-055:新增的三个语义工具全部只读;写路径仍然只有 invoke_action
        writers = {t["name"] for t in mcp.TOOLS if not t["annotations"].get("readOnlyHint")}
        assert writers == {"invoke_action"}

    def test_unknown_tool_is_rejected(self):
        text, is_err = mcp.call_tool("approve_action", {"id": "x"})
        assert is_err and "未知工具" in text


class TestErrorSanitization:
    def test_transport_failure_reports_type_not_details(self, monkeypatch):
        """异常消息常含主机名/端口/证书路径;协议通道只给类型,现场留在 stderr。

        夹具里的地址取自 RFC 5737 的文档保留段 192.0.2.0/24,不要换成真实内网
        地址——本仓是开源仓,测试夹具同样会被公开。
        """
        def boom(*a, **k):
            raise ConnectionRefusedError("connect to 192.0.2.10:8092 refused")
        monkeypatch.setattr(mcp.urllib.request, "urlopen", boom)
        monkeypatch.setattr(mcp, "_log", lambda *a: None)
        _, err = mcp._http("GET", "/api/actions")
        assert "192.0.2.10" not in err and "ConnectionRefusedError" in err


class TestLogSanitization:
    def test_control_characters_are_stripped(self, capsys):
        """CWE-117:BASE 与工具名都可能带换行,不净化就能伪造一条日志记录。"""
        mcp._log("正常\n伪造的第二行\r\x1b[2J")
        err = capsys.readouterr().err
        assert err.count("\n") == 1 and "␊" in err


class TestCallToolRendering:
    """工具回文是模型唯一能读到的东西:参数名、风险级、审批状态必须原样传达。

    渲染错了不会报错,只会让外部 Agent 拿错参数名反复调用,或把 pending 当成已执行。
    """

    @pytest.fixture
    def types_payload(self):
        return {"types": [
            {"id": "dispatch", "cn": "派工", "object": "工单表", "risk": "high",
             "desc": "把检查项派给产线", "params": [
                 {"name": "line", "cn": "产线", "required": True},
                 {"name": "level", "cn": "级别", "options": ["A", "B"]}]},
            {"id": "note", "cn": "记录备注", "object": "-", "risk": "low",
             "desc": "留痕", "params": []}],
            "pending": 2, "executed": 40}

    def test_list_actions_exposes_param_names_and_risk(self, monkeypatch, types_payload):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (types_payload, None))
        text, err = mcp.call_tool("list_actions", {})
        assert not err
        assert "id=dispatch" in text and "line(产线,必填)" in text
        assert "可选值:A/B" in text                      # 枚举值要给出,否则只能猜
        assert "高风险,须人审批" in text and "低风险,直接登记" in text
        assert "待审批 2" in text and "已完成 40" in text
        assert "未写回业务系统" in text

    def test_invoke_pending_says_agent_cannot_bypass(self, monkeypatch):
        """高风险回文必须写明「须由人批准」——模型据此决定是等待还是改走人工。"""
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: ({"id": "a1", "status": "pending"}, None))
        text, err = mcp.call_tool("invoke_action",
                                  {"action_id": "dispatch", "params": {}, "operator": "张三"})
        assert not err and "id=a1" in text
        assert "pending" in text and "批准" in text

    def test_invoke_executed_reports_audit(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: ({"id": "a2", "status": "executed"}, None))
        text, err = mcp.call_tool("invoke_action",
                                  {"action_id": "note", "params": {}, "operator": "张三"})
        assert not err and "executed" in text and "审计" in text

    def test_invoke_forwards_operator_and_params(self, monkeypatch):
        """operator 必须原样送达服务端——审计记录靠它认人。"""
        seen = {}
        def fake(method, path, payload=None):
            seen.update(method=method, path=path, payload=payload)
            return {"id": "x", "status": "executed"}, None
        monkeypatch.setattr(mcp, "_http", fake)
        mcp.call_tool("invoke_action", {"action_id": "d", "params": {"line": "一线"},
                                        "operator": "李四"})
        assert seen["method"] == "POST" and seen["path"] == "/api/action/invoke"
        assert seen["payload"] == {"action_id": "d", "params": {"line": "一线"}, "operator": "李四"}

    def test_invoke_missing_params_defaults_to_empty_object(self, monkeypatch):
        """漏传 params 时送空对象,让服务端的必填校验去报错,而不是在此处崩掉。"""
        seen = {}
        monkeypatch.setattr(mcp, "_http",
                            lambda m, p, payload=None: (seen.update(payload=payload),
                                                        ({"id": "x", "status": "executed"}, None))[1])
        mcp.call_tool("invoke_action", {"action_id": "d", "operator": "李四"})
        assert seen["payload"]["params"] == {}

    def test_status_renders_approval_and_effects(self, monkeypatch):
        log = {"items": [{"id": "a1", "action_cn": "派工", "status": "executed",
                          "operator": "张三", "ts": "2026-09-03 10:00",
                          "approver": "王五", "approve_comment": "同意",
                          "effects": ["工单已创建", "已通知"]}]}
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (log, None))
        text, err = mcp.call_tool("get_action_status", {"id": "a1"})
        assert not err
        assert "审批人:王五" in text and "同意" in text
        assert "工单已创建 / 已通知" in text

    def test_status_pending_tells_agent_to_wait(self, monkeypatch):
        log = {"items": [{"id": "a1", "action_cn": "派工", "status": "pending",
                          "operator": "张三", "ts": "t"}]}
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (log, None))
        text, _ = mcp.call_tool("get_action_status", {"id": "a1"})
        assert "Agent 无法批准" in text

    def test_status_unknown_id_is_an_error(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: ({"items": []}, None))
        text, err = mcp.call_tool("get_action_status", {"id": "nope"})
        assert err and "未找到" in text

    @pytest.mark.parametrize("args", [{}, {"id": ""}, {"id": "   "}, {"id": "\t"}])
    def test_status_rejects_blank_id_without_http(self, monkeypatch, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"items": []}, None))
        text, err = mcp.call_tool("get_action_status", args)
        assert err is True and text == "参数 id 必填" and not calls

    @pytest.mark.parametrize("args", [{}, {"action_id": ""}, {"action_id": "   "}, {"action_id": "\t"}])
    def test_invoke_rejects_blank_action_id_without_http(self, monkeypatch, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"id": "x", "status": "executed"}, None))
        text, err = mcp.call_tool("invoke_action", {"params": {}, "operator": "张三", **args})
        assert err is True and text == "参数 action_id 必填" and not calls

    @pytest.mark.parametrize("args", [{}, {"operator": ""}, {"operator": "   "}, {"operator": "\t"}])
    def test_invoke_rejects_blank_operator_without_http(self, monkeypatch, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"id": "x", "status": "executed"}, None))
        text, err = mcp.call_tool("invoke_action", {"action_id": "d", "params": {}, **args})
        assert err is True and text == "参数 operator 必填" and not calls

    @pytest.mark.parametrize("tool,args", [
        ("list_actions", {}),
        ("invoke_action", {"action_id": "d", "params": {}, "operator": "x"}),
        ("get_action_status", {"id": "a1"}),
    ])
    def test_upstream_error_is_surfaced_as_tool_error(self, monkeypatch, tool, args):
        """服务不可达时三个工具都要报错,不能假装成功回一段空文本。"""
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (None, "DataMind 服务不可达"))
        text, err = mcp.call_tool(tool, args)
        assert err and "不可达" in text


class TestBaseResolution:
    def test_wildcard_host_falls_back_to_loopback(self, monkeypatch):
        """服务端绑 0.0.0.0 时,客户端仍应走回环——0.0.0.0 不是可连接地址。"""
        monkeypatch.setenv("DATAMIND_HOST", "0.0.0.0")
        monkeypatch.setenv("DATAMIND_PORT", "9001")
        assert mcp._default_base() == "http://localhost:9001"

    def test_host_and_port_compose(self, monkeypatch):
        monkeypatch.setenv("DATAMIND_HOST", "example.internal")
        monkeypatch.setenv("DATAMIND_PORT", "8100")
        assert mcp._default_base() == "http://example.internal:8100"


class TestSemanticReadTools:
    """DR-055:只读语义工具;query_metric 只放行 certified 指标。"""

    def test_query_metric_refuses_uncertified(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda method, path, payload=None: (
            {"metric": {"name": "销售金额", "status": "verified"}, "layer": "atomic"}, None))
        text, err = mcp.call_tool("query_metric", {"name": "销售金额"})
        assert err and "certified" in text

    def test_describe_metric_flags_uncertified_and_shows_caliber(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda method, path, payload=None: (
            {"metric": {"name": "销售金额", "status": "verified", "table": "t"}, "layer": "atomic",
             "caliber": "SUM(amount)", "compiled_sql": "SELECT SUM(amount) FROM t",
             "allowed_dimensions": {"columns": ["status"], "objects": [{"object": "customer"}, {"object": "customer", "role": "送达方"}]}}, None))
        text, err = mcp.call_tool("describe_metric", {"name": "销售金额"})
        assert not err and "计算规则:SUM(amount)" in text and "尚未经业务确认" in text and "customer、customer（送达方）" in text

    def test_search_concept_renders_hits(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda method, path, payload=None: (
            {"hits": [{"key": "order"}], "rendered": ["对象 销售订单(fact_sales_order)"]}, None))
        text, err = mcp.call_tool("search_concept", {"q": "订单"})
        assert not err and text.startswith("对象 销售订单")

    @pytest.mark.parametrize("args", [{}, {"q": ""}, {"q": "   "}, {"q": "\t"}])
    def test_search_concept_rejects_blank_q_without_http(self, monkeypatch, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"hits": []}, None))
        text, err = mcp.call_tool("search_concept", args)
        assert err is True and text == "参数 q 必填" and not calls

    @pytest.mark.parametrize("tool", ["describe_metric", "query_metric"])
    @pytest.mark.parametrize("args", [{}, {"name": ""}, {"name": "   "}, {"name": "\t"}])
    def test_metric_tools_reject_blank_name_without_http(self, monkeypatch, tool, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"metric": {}}, None))
        text, err = mcp.call_tool(tool, args)
        assert err is True and text == "参数 name 必填" and not calls


# ── DR-134:check_sql 是只读工具,把 /api/ont/check 的结论和依据交给外部智能体 ──

def test_check_sql_it_is_read_only_and_reports_the_verdict(monkeypatch):
    tool = next(t for t in mcp.TOOLS if t["name"] == "check_sql")
    assert tool["annotations"]["readOnlyHint"] is True and tool["inputSchema"]["required"] == ["sql"]
    seen = []
    monkeypatch.setattr(mcp, "_http", lambda method, path, payload=None: seen.append((method, path, payload)) or (
        {"ok": False, "reason": "JOIN 键 a.x=b.y 不在本体已验证关系上", "tables": ["a", "b"],
         "joins": [{"left": "a.x", "right": "b.y", "relation": None}]}, None))
    text, err = mcp.call_tool("check_sql", {"sql": "SELECT 1 FROM a JOIN b ON a.x = b.y", "graph": "g1"})
    assert not err and "不通过" in text and "JOIN 键" in text and "a.x = b.y(未经验证)" in text
    assert seen == [("POST", "/api/ont/check", {"sql": "SELECT 1 FROM a JOIN b ON a.x = b.y", "graphs": ["g1"]})]

def test_check_sql_a_passing_query_lists_the_relations_it_relies_on(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: (
        {"ok": True, "reason": "", "tables": ["a", "b"], "joins": [{"left": "a.x", "right": "b.x", "relation": "verified"}]}, None))
    text, err = mcp.call_tool("check_sql", {"sql": "SELECT 1"})
    assert not err and text.startswith("通过") and "a.x = b.x(verified)" in text

def test_check_sql_upstream_errors_are_tool_errors(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: (None, "DataMind 服务不可达"))
    text, err = mcp.call_tool("check_sql", {"sql": "SELECT 1"})
    assert err and "不可达" in text


@pytest.mark.parametrize("args", [{}, {"sql": ""}, {"sql": "   "}, {"sql": "\t"}])
def test_check_sql_rejects_blank_sql_without_http(monkeypatch, args):
    calls = []
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({"ok": True}, None))
    text, err = mcp.call_tool("check_sql", args)
    assert err is True and text == "参数 sql 必填" and not calls

def test_status_not_found_with_truncated_log_hints_at_200_record_window(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: ({"items": [], "truncated": True}, None))
    text, err = mcp.call_tool("get_action_status", {"id": "old1"})
    assert err is True and "old1" in text and "200" in text and "可能在最近 200 条之外" in text


def test_status_not_found_without_truncation_stays_plain(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: ({"items": [], "truncated": False}, None))
    text, err = mcp.call_tool("get_action_status", {"id": "nope"})
    assert err is True and text == "未找到动作记录 nope"
