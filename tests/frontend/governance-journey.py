"""Run directly in an isolated workdir. No online model and no production data."""

import json
import os
from pathlib import Path
from playwright.sync_api import expect

from governance_browser import governance_page


def test_governance_journey():
    with governance_page(evaluate=True) as (page, _, errors):
        page.click("[data-op=profile]")
        expect(page.locator("#gv_profile")).to_contain_text("完整度")
        page.click("#gv_new > summary")
        assert page.input_value("#gv_kind") == "reference"
        page.select_option("#gv_kind", "required")
        page.fill("#gv_name", "销售订单金额")
        page.fill("#gv_aliases", "销单金额")
        page.fill("#gv_owner", "业务复核组")
        page.fill("#gv_definition", "销售订单的原始金额")
        page.fill("#gv_unit", "元")
        page.locator("#gv_new details summary").click()
        page.fill("#gv_sql", "SELECT SUM(amount) AS total FROM fact_sales_order WHERE status='delivered'")
        page.click("[data-op=lineage]")
        expect(page.locator("#gv_parse")).to_contain_text("fact_sales_order.status")
        expect(page.locator("#gv_parse")).to_contain_text("status = 'delivered'")
        page.click("[data-op=draft]")
        expect(page.locator("#gv_records")).to_contain_text("待复核")
        page.locator("#gv_records input[aria-label=复核人]").fill("测试")
        page.locator("[data-op=publish]").click()
        expect(page.locator("#gv_total")).to_contain_text("1 项已发布")
        page.click("#gv_new > summary")
        page.click("[data-op=impact]")
        expect(page.locator("#gv_impact")).to_contain_text("销售订单金额")
        page.click("[data-op=scan]")
        expect(page.locator("#gv_status")).to_contain_text("检查完成")
        expect(page.locator("#quality_fields")).to_contain_text("已检查字段 1 个，其中异常 0 个")
        if os.environ.get("DATAMIND_PROOF_DIR"):
            page.locator("#gov_workspace").first.screenshot(
                animations="disabled", path=str(Path(os.environ["DATAMIND_PROOF_DIR"]) / "workspace.png")
            )
        page.locator(".nav[data-p=glossary]").click()
        page.fill("#gl_q", "销单金额")
        expect(page.locator("#gl_list")).to_contain_text("销单金额")
        page.locator(".nav[data-p=qaeval]").click()
        page.select_option("#qe_repeats", "1")
        page.click("#qe_t_set")
        page.click("#qe_check")
        # 逐题组织上下文后才有结果,机器忙时会超过默认的 5 秒
        expect(page.locator("#qe_coverage")).to_contain_text("当前参考表列覆盖情况", timeout=20000)
        page.click("#qe_t_results")
        expect(page.locator("#qe_body")).to_contain_text("范围待核对")
        assert page.locator("#qe_body tr:not(.qe-detail) td").count() == 5
        expect(page.locator("#qe_kpis .n").last).to_have_text("0/1")
        expect(page.locator("#qe_body")).not_to_contain_text("✓")
        if os.environ.get("DATAMIND_PROOF_DIR"):
            page.locator("#p_qaeval").first.screenshot(
                animations="disabled", path=str(Path(os.environ["DATAMIND_PROOF_DIR"]) / "evaluation.png")
            )
        page.evaluate("""async () => {
            const d=await J('/api/eval/results');
            d.repeats=2;
            for(const arm of Object.values(d.items[0].arms)){
                const first=arm.runs[0];
                arm.runs.push({...first,scope_match:true,accepted:true});
            }
            qeRender(d);
        }""")
        expect(page.locator("#qe_kpis .n").last).to_have_text("50.0%")
        expect(page.locator("#qe_body")).to_contain_text("范围一致 1/2")
        page.locator(".nav[data-p=quality]").click()
        page.locator(".nav[data-p=chat]").click()
        page.locator("#chat_q").fill("2025 年各产品线的销售额和毛利率是多少？")
        page.locator("#chat_btn").click()
        expect(page.locator("#dq_stream")).to_contain_text("实际毛利率或标准毛利率")
        expect(page.locator("#dq_stream .dq-res")).to_have_count(0)
        page.locator("#chat_q").fill("已交付订单，实际毛利率")
        page.locator("#chat_btn").click()
        expect(page.locator("#dq_stream")).to_contain_text("已回答")
        expect(page.locator("#dq_stream .dq-res h4").first).to_contain_text("2025年已交付订单")
        expect(page.locator("#dq_stream")).to_contain_text("1 条适用规则通过")
        expect(page.locator("#dq_stream")).to_contain_text("fact_sales_order.gross_profit_actual")
        expect(page.locator("#dq_stream")).not_to_contain_text("DWS_ORG_PERFORMANCE_DAILY.gross_profit_actual")
        expect(page.locator("#dq_stream .dq-res canvas").first).to_be_visible()
        chart = page.locator("#dq_stream .dq-res .chart").first
        axes = chart.evaluate("""e=>{
            const options = echarts.getInstanceByDom(e).getOption();
            return [options.yAxis.map(y=>y.name),options.series.map(s=>[s.yAxisIndex,s.data.length])];
        }""")
        assert axes == [["金额（元）", "实际毛利率（%）"], [[0, 4], [1, 4]]], axes
        original_size = page.viewport_size
        page.set_viewport_size({"width": 320, "height": 720})
        chart.evaluate("""e=>{
            const c=echarts.getInstanceByDom(e);
            c.resize({animation:{duration:0}});
            c.getZr().flush();
        }""")
        labels = chart.evaluate("""e=>{
            const c=echarts.getInstanceByDom(e), o=c.getOption();
            const bounds=c.getZr().storage.getDisplayList().filter(t=>t.type==='tspan').map(t=>{
                const r=t.getBoundingRect().clone();
                if(t.transform)r.applyTransform(t.transform);
                return [t.style.text,r.x,r.x+r.width];
            });
            return [o.xAxis[0].data,bounds,c.getWidth()];
        }""")
        lines, bounds, width = labels
        spans: dict = {}
        for name, start, end in bounds:  # 坐标轴名先于同名图例绘制,取先出现的一个
            spans.setdefault(name, (start, end))
        assert all(line in spans for line in lines) and len(lines) == 4, labels
        left, right = (spans[title] for title in axes[0])
        assert 0 <= left[0] < left[1] < right[0] < right[1] <= width, labels
        page.set_viewport_size(original_size)
        chart.evaluate("e=>e.scrollIntoView({block:'center'})")
        if os.environ.get("DATAMIND_PROOF_DIR"):
            page.locator("#dq_stream .dq-res:has(.chart)").first.screenshot(
                animations="disabled", path=str(Path(os.environ["DATAMIND_PROOF_DIR"]) / "by-line.png")
            )
        # 按列名单位后缀分轴（含历史记录中的「_万」写法），不得把金额和比率绘制在同一数轴上。
        units = page.evaluate("""() => {
            const el = document.createElement("div");
            el.style.cssText = "width:300px;height:260px";
            document.body.append(el);
            const render = y => {
                const data = {columns:["月", ...y], rows:[{月:"2026-04", 收入_万:120, 毛利_万:24, 毛利率_pct:20}]};
                dqChart(el, {chart:{x:"月",y},data});
                const opt = echarts.getInstanceByDom(el).getOption();
                return [opt.yAxis.map(a=>a.name),opt.series.map(s=>[s.name,s.yAxisIndex||0,s.data[0]])];
            };
            try {return [render(["收入_万"]),render(["毛利_万","毛利率_pct"])];}
            finally {echarts.dispose(el); el.remove();}
        }""")
        assert units[0][1] == [["收入（万元）", 0, 120]]
        assert units[1] == [["金额（万元）", "毛利率（%）"], [["毛利（万元）", 0, 24], ["毛利率（%）", 1, 20]]]
        page.locator(".nav[data-p=quality]").click()
        page.set_viewport_size({"width": 390, "height": 820})
        expect(page.locator("#gv_total")).to_contain_text("1 项已发布")
        page.locator("#gv_records details > summary").first.click()
        page.locator("#gv_records input[aria-label=复核人]").fill("测试")
        page.locator("[data-op=retire]").click()
        expect(page.locator("#gv_total")).to_contain_text("0 项已发布")
        assert page.locator("#gov_workspace").evaluate("(e)=>e.scrollWidth<=e.clientWidth+1")
        assert not errors, errors
        print(json.dumps({"review": "passed", "mobile": "passed", "errors": errors}))


if __name__ == "__main__":
    test_governance_journey()
