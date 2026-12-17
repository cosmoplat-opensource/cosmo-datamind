"""问数口径核对只认本体里登记的指标契约:不写死表名、字段或业务词,任何图谱登记了什么就核对什么。"""
import intent_check
import qa_measure as measure


def contract(name, table, col, agg="sum", date="biz_date", **extra):
    return {"id": "t." + name, "name": name, "table": table, "measure": {"col": col, "agg": agg},
            "time": {"col": date, "grain": "day"}, "status": "candidate", **extra}


def graph(*metrics, objects=()):
    return {"objects": list(objects), "metric_layers": {"atomic": list(metrics)}}


TICKETS = contract("工单处理量", "ops_ticket", "", agg="count", date="opened_at", synonyms=["处理工单数"])
WAIT = contract("平均等待时长", "ops_ticket", "wait_minutes", agg="avg", date="opened_at")
CUSTOMERS = contract("服务客户数", "ops_ticket", "customer_id", agg="count_distinct", date="opened_at")
ENERGY = contract("能耗", "meter_reading", "kwh", date="read_at", unit="千瓦时", synonyms=["用电量"])


def test_any_registered_contract_becomes_a_source_without_code_changes():
    ir = graph(ENERGY, TICKETS)
    src = measure.source("上月用电量是多少", ir)
    assert (src.table, src.value, src.date, src.label, src.unit) == ("meter_reading", "kwh", "read_at", "能耗", "千瓦时")
    assert not measure.problem("上月用电量", "SELECT SUM(kwh) FROM meter_reading", src, None)
    assert measure.problem("上月用电量", "SELECT MAX(kwh) FROM meter_reading", src, None) == "能耗应按 meter_reading.kwh 字段求和。"
    assert "meter_reading" in measure.guidance(src, None) and "kwh" in measure.guidance(src, None)


def test_contracts_that_cannot_be_checked_are_ignored():
    suspended = {**ENERGY, "status": "deprecated"}
    invalid = {**ENERGY, "name": "能" * 81}
    no_time = {**ENERGY, "time": {}}
    odd = contract("能耗", "meter_reading", "kwh", agg="median")
    for metric in (suspended, invalid, no_time, odd):
        assert measure.source("本月能耗", graph(metric)) is None
    assert measure.source("本月能耗", graph({"name": "能耗"})) is None       # 只有名称的指标不核对
    assert measure.sources("本月能耗", graph(ENERGY), columns=lambda table: ["read_at"]) == []
    assert measure.sources("本月能耗", graph(ENERGY), columns=lambda table: 1 / 0) == []
    assert measure.sources("本月能耗", graph(ENERGY), columns=lambda table: ["read_at", "kwh"])


def test_non_sum_contracts_are_checked_by_their_own_aggregation():
    ir = graph(TICKETS, WAIT, CUSTOMERS)
    count = measure.source("本月工单处理量", ir)
    assert not measure.problem("本月工单处理量", "SELECT COUNT(*) FROM ops_ticket", count, None)
    assert measure.problem("本月工单处理量", "SELECT SUM(1) FROM ops_ticket", count, None) == "工单处理量应按 ops_ticket.记录 计数。"
    wait = measure.source("平均等待时长", ir)
    assert not measure.problem("平均等待时长是多少", "SELECT AVG(wait_minutes) FROM ops_ticket", wait, None)
    assert measure.problem("等待时长", "SELECT AVG(other) FROM ops_ticket", wait, None)
    assert not measure.problem("等待时长", "SELECT x FROM (SELECT AVG(wait_minutes) AS x FROM ops_ticket) t", wait, None)
    # 子查询里的聚合不冒充外层结果;多部分问题里以本指标命名的结果列不当作「回答另一部分」
    nested = "SELECT COUNT(*) FROM ops_ticket WHERE wait_minutes > (SELECT AVG(wait_minutes) FROM ops_ticket)"
    assert measure.problem("等待时长", nested.replace("COUNT(*)", "MAX(wait_minutes)"), wait, None)
    assert measure.problem("等待时长和工单处理量", "SELECT COUNT(*) AS 平均等待时长 FROM ops_ticket", wait, None)
    people = measure.source("服务客户数", ir)
    assert not measure.problem("服务客户数", "SELECT COUNT(DISTINCT customer_id) FROM ops_ticket", people, None)
    assert measure.problem("服务客户数", "SELECT COUNT(customer_id) FROM ops_ticket", people, None)


def test_overlapping_names_resolve_to_the_longest_registered_wording():
    short = contract("工单", "ops_ticket", "", agg="count", date="opened_at")
    ir = graph(short, TICKETS)
    assert [s.label for s in measure.sources("处理工单数和工单处理量", ir)] == ["工单处理量"]
    assert measure.sources("", ir) == [] and measure.sources("用电量", {}) == []
    assert not measure.reads("SELECT )", measure.source("工单处理量", ir))


def test_intent_check_prefers_registered_homes_over_object_aliases():
    meters = {"name": "meter", "cn": "电表读数", "table": "meter_reading"}
    rollup = {"name": "daily", "cn": "能耗日报", "table": "energy_daily", "aliases": ["用电量"],
              "supported_metrics": ["用电量"]}
    ir = graph(ENERGY, objects=[meters, rollup])
    tables = {o["table"] for o in intent_check.declared_intent("上月用电量", ir)["objects"]}
    assert tables == {"meter_reading"}
    tables = {o["table"] for o in intent_check.declared_intent("上月用电量和能耗日报对比", ir)["objects"]}
    assert tables == {"meter_reading", "energy_daily"}
    # 指标的来源表不在图谱对象里时,不凭空补对象
    assert intent_check.declared_intent("上月用电量", graph(ENERGY, objects=[rollup]))["objects"] == []


def test_a_year_month_between_the_same_month_is_a_whole_month():
    import datetime as dt
    src = measure.source("能耗", graph(ENERGY))
    sql = "SELECT SUM(kwh) FROM meter_reading WHERE substr(read_at,1,7) BETWEEN '2026-05' AND '2026-05'"
    assert not measure.problem("2026年5月能耗", sql, src, dt.date(2026, 5, 1))
    assert measure.problem("2026年5月能耗", sql.replace("AND '2026-05'", "AND '2026-06'"), src, dt.date(2026, 5, 1))
