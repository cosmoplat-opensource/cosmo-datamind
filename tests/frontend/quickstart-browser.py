"""按快速入门建库、问数并核对图表和读表范围。可选保存浏览器原图。"""

import os
from pathlib import Path

from playwright.sync_api import expect

from governance_browser import governance_page


def test_quickstart():
    with governance_page(tutorial=True) as (page, _, errors):
        directory = os.environ.get("DATAMIND_PROOF_DIR")
        if directory:
            Path(directory).mkdir(parents=True, exist_ok=True)

        def proof(name, selector):
            item = page.locator(selector).first
            expect(item).to_be_visible()
            if directory:
                page.locator("#app_toast").wait_for(state="detached")
                item.screenshot(path=str(Path(directory) / (name + ".png")), animations="disabled")

        def graph(name, highlight=False):
            canvas = page.locator("#g_canvas canvas").first
            expect(canvas).to_be_visible()
            page.wait_for_function("() => gChart?.getNodes().length === 6 && gChart.getEdges().length === 6")
            page.wait_for_function("() => gChart.getZoom() > 0 && gChart.getZoom() < 1.01")
            page.locator("#app_toast").wait_for(state="detached")
            page.wait_for_function("""() => !gChart.isAnimating?.() &&
                new Set(gChart.getNodes().map(n=>n.getBBox().centerX)).size >= 4 &&
                gChart.getNodes().every(n => {
                const p = n.getBBox();
                const left = gChart.getCanvasByPoint(p.minX,p.minY);
                const right = gChart.getCanvasByPoint(p.maxX,p.maxY);
                return left.x > 15 && left.y > 15 && right.x < gChart.getWidth()-15
                    && right.y < gChart.getHeight()-15;
            })""")
            page.wait_for_function("""() => new Promise(resolve => {
                const centers = () => gChart.getNodes().map(n => n.getBBox().centerX).join(',');
                const start = centers();
                setTimeout(() => resolve(centers() === start), 150);
            })""")
            bounds = page.evaluate("""() => {
                const boxes = gChart.getNodes().map(node => {
                    const box = node.getBBox();
                    const p = gChart.getCanvasByPoint(box.minX, box.minY);
                    const q = gChart.getCanvasByPoint(box.maxX, box.maxY);
                    return {left:p.x, top:p.y, right:q.x, bottom:q.y};
                });
                return boxes;
            }""")
            frame = canvas.bounding_box()
            assert frame
            for i, a in enumerate(bounds):
                assert 0 <= a["left"] < a["right"] <= frame["width"], a
                assert 0 <= a["top"] < a["bottom"] <= frame["height"], a
                for b in bounds[i + 1:]:
                    assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                            or a["bottom"] <= b["top"] or b["bottom"] <= a["top"]), (a, b)
            if directory:
                top = frame["y"] + min(b["top"] for b in bounds) - 28
                bottom = frame["y"] + max(b["bottom"] for b in bounds) + 80
                if highlight:
                    top = page.locator("#g_hlbar").bounding_box()["y"]
                clip = dict(x=frame["x"], y=top, width=frame["width"], height=bottom - top)
                page.screenshot(path=str(Path(directory) / (name + ".png")), clip=clip, animations="disabled")

        page.set_viewport_size({"width": 1440, "height": 648})
        page.click(".nav[data-p=graph]")
        page.select_option("#g_sel", "built_myfirst")
        graph("01-ontology-graph")
        page.click("#g_ask")
        page.fill("#chat_q", "按订单月份统计销售毛利率")
        expect(page.locator("#dqv_deep h1").first).to_contain_text("我的第一张本体")
        proof("02-pick-ontology", "#dqv_deep")
        page.set_viewport_size({"width": 1440, "height": 1460})
        page.click("#chat_btn")
        chart = page.locator("#dq_stream .dq-res .chart").first
        expect(chart.locator("canvas").first).to_be_visible(timeout=15000)
        options = chart.evaluate("""e => {
            const o = echarts.getInstanceByDom(e).getOption();
            return [o.series[0].name, o.series[0].data.map(v => v?.value ?? v),
                    o.yAxis[0].axisLabel.formatter, o.xAxis[0].data];
        }""")
        assert options == [
            "毛利率（%）", [34.4, 33.85, 34.52, 34.1, 14.97, 14.71], "{value}%",
            ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05"],
        ]
        stream = page.locator("#dq_stream").inner_text()
        assert "引擎未响应" not in stream and stream.count("毛利率为 14.71%") == 1, stream[:500]
        chart.evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
        proof("03-qa-result", "#dq_stream .dq-res:has(.chart)")
        bar = page.locator("#dq_ancbar")
        bar.locator(".qa-link").first.click()
        expect(bar.locator(".qa-object")).to_have_count(1)
        expect(bar.locator(".qa-object")).to_contain_text("fact_sales_order")
        expect(bar.locator(".qa-proof-flow")).to_contain_text("6 张候选表")
        expect(bar.locator(".qa-proof-flow")).to_contain_text("0 个 JOIN")
        proof("04-anchor-chain", "#dq_ancbar .qa-proof")
        page.set_viewport_size({"width": 1440, "height": 648})
        bar.locator(".qa-link").last.click()
        expect(page.locator("#g_hlbar")).to_contain_text("1 个对应 SQL 使用的表")
        graph("05-graph-highlight", highlight=True)
        # 仅验证本机配置流程。缺少密钥时在本地返回错误，不调用模型。
        page.click(".nav[data-p=enginecfg]")
        settings = page.locator("#eg_llm")
        expect(settings.locator("h3")).to_contain_text("未配置")
        proof("06-engine-empty", "#eg_llm")
        page.fill("#eg_l_base", "http://127.0.0.1:8095/v1")
        page.fill("#eg_l_model", "local-demo-model")
        settings.get_by_role("button", name="测试连接", exact=True).click()
        expect(page.locator("#eg_l_out")).to_contain_text("端点地址与 API Key 缺一不可")
        proof("07-engine-test", "#eg_llm")
        page.fill("#eg_l_key", "local-config-only-DEMO")
        settings.get_by_role("button", name="保存并启用", exact=True).click()
        expect(settings.locator("h3")).to_contain_text("已配置")
        expect(page.locator("#eg_l_key")).to_have_value("")
        assert "local-config-only" not in settings.inner_html()
        assert "已就绪" not in settings.inner_text()
        proof("08-engine-ready", "#eg_llm")
        assert not errors, errors


if __name__ == "__main__":
    test_quickstart()
