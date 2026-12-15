"""Run directly in an isolated workdir. No online model and no production data."""

import json
import os
from pathlib import Path
from playwright.sync_api import expect

from governance_browser import governance_page


def test_governance_cycle():
    with governance_page() as (page, base, errors):
        page.click("#gv_new > summary")
        for key, value in {
            "cde_code": "SALE.AMT",
            "domain": "销售",
            "name": "已交付订单金额",
            "owner": "核算组",
            "definition": "状态为已交付的订单金额之和",
            "version": "v1",
            "unit": "元",
            "value": "50000",
            "technical": "按 status = delivered 筛选后汇总 amount",
            "source": "验收示例（非业务标准）",
        }.items():
            page.fill("#gv_" + key, value)
        page.select_option("#gv_data_type", "金额")
        page.select_option("#gv_kind", "minimum")
        page.select_option("#gv_scope_column", "status")
        page.fill("#gv_scope_value", "delivered")
        page.select_option("#gv_asset_type", "指标")
        page.click("#gv_new details summary")
        page.fill("#gv_document", "已交付订单金额（别名：交付订单金额、回款金额）")
        page.fill("#gv_sql", "SELECT SUM(amount) AS total FROM fact_sales_order WHERE status='delivered'")

        def review(select_alias=False):
            page.click("[data-op=draft]")
            expect(page.locator("[data-op=publish]")).to_be_disabled()
            if select_alias:
                page.check('[data-alias="交付订单金额"]')
            page.fill('[aria-label="技术复核人"]', "数据同事")
            page.click("[data-op=technical]")
            expect(page.locator("[data-op=publish]")).to_be_enabled()
            page.locator('#gv_records details[open] [aria-label="复核人"]').first.fill("业务同事")

        review(select_alias=True)
        expect(page.locator('[aria-label="核对业务口径"]')).to_have_attribute("readonly", "")
        expect(page.locator('[data-alias="交付订单金额"]')).to_have_count(0)
        page.click("[data-op=publish]")
        expect(page.locator("#gv_alerts")).to_contain_text("待处理")
        expect(page.locator("#quality_kpis")).to_contain_text("错误级检查项")
        expect(page.locator("#quality_kpis .n").last).to_have_text("1")
        page.fill('[aria-label="处理人"]', "值班同事")
        page.click("[data-op=ack]")
        expect(page.locator("#gv_alerts")).to_contain_text("已认领")
        for interval in ("15", "0"):
            page.select_option("#gv_interval", interval)
            page.click("[data-op=monitor]")
            expect(page.locator("#gv_schedule")).to_contain_text("下次" if interval != "0" else "未开启")

        def proof(name):
            if os.environ.get("DATAMIND_PROOF_DIR"):
                selector = {"alerts": "#gov_workspace", "terms": "#gl_list", "lineage": "#g_evidence"}[name]
                target = page.locator(selector)
                if name == "lineage":
                    target = target.locator("..")
                target.screenshot(
                    animations="disabled", path=str(Path(os.environ["DATAMIND_PROOF_DIR"]) / (name + ".png"))
                )

        page.click("#gv_new > summary")
        page.locator("#gov_workspace").evaluate("e=>e.scrollIntoView()")
        proof("alerts")
        page.click(".nav[data-p=glossary]")
        page.fill("#gl_q", "SALE.AMT")
        expect(page.locator("#gl_list")).to_contain_text("销售")
        expect(page.locator("#gl_list")).to_contain_text("交付订单金额")
        expect(page.locator("#gl_list")).not_to_contain_text("回款金额")
        proof("terms")
        page.click(".nav[data-p=graph]")
        expect(page.locator("#g_canvas canvas").first).to_be_visible()
        for kind, word in [("annotation", "交付订单金额"), ("constraint", "检查"), ("lineage", "计算输出")]:
            page.select_option("#g_layer", kind)
            expect(page.locator("#g_evidence")).to_contain_text(word)
            if kind == "constraint":
                page.click("#g_evidence button")
                expect(page.locator("#g_detail")).to_contain_text("50000")
                expect(page.locator("#g_detail")).to_contain_text("核算组")
            expect(page.locator("#g_canvas canvas").first).to_be_visible()
        page.click("#g_evidence button")
        expect(page.locator("#g_detail")).to_contain_text("已交付订单金额")
        page.wait_for_function("""() => {
            if (!gChart || !gChart.__layoutReady || gChart.getNodes().length!==4) return false;
            const width=document.querySelector('#g_canvas').clientWidth;
            return gChart.getNodes().every(n=>{
                const {x,y}=n.getModel();
                const cx=gChart.getCanvasByPoint(x,y).x;
                return cx>0 && cx<width;
            });
        }""")
        canvas = page.locator("#g_canvas").bounding_box()
        panel = page.locator("#g_detail").bounding_box()
        assert canvas["x"] + canvas["width"] <= panel["x"], "治理依据不应遮住血缘输出"
        boxes = page.evaluate("""() => {
          const ns = gChart.getNodes().map(n => n.getBBox());
          const es = gChart.getEdges().map(e => e.getContainer().find(s => s.get('type')==='text').getCanvasBBox());
          const touches=(a,b)=>a.minX<b.maxX&&b.minX<a.maxX&&a.minY<b.maxY&&b.minY<a.maxY;
          return [ns.length,es.length,es.some((a,i)=>es.slice(i+1).some(b=>touches(a,b))),
            gChart.getNodes().some(n=>{
              const text=n.getContainer().find(s=>s.get('type')==='text').getCanvasBBox();
              const box=n.getKeyShape().getCanvasBBox();
              return text.minX<box.minX||text.minY<box.minY||text.maxX>box.maxX||text.maxY>box.maxY||es.some(e=>touches(box,e));
            })];
        }""")
        assert boxes == [4, 3, False, False], boxes
        palette = page.evaluate("""() => Object.keys(KIND).map(k => {
          const style=GKIND[k], label=KNM(k);
          const tag=[...document.querySelectorAll('#g_legend .tag')].find(t=>t.textContent===label);
          const ref=document.createElement('span');
          ref.style.color=KCOL(k);
          return [k,KCOL(k),style.stroke,style.text,!tag||tag.style.color===ref.style.color];
        })""")
        assert len(palette) == len({row[1] for row in palette}) == 6
        assert all(c == stroke == text and match for _, c, stroke, text, match in palette), palette
        proof("lineage")
        page.select_option("#g_layer", "business")
        expect(page.locator("#g_evidence")).to_be_hidden()
        page.click(".nav[data-p=quality]")
        page.set_viewport_size({"width": 390, "height": 820})
        page.click("#gv_records details > summary")
        page.click("[data-op=revise]")
        expect(page.locator("#gv_revision")).to_contain_text("正在修订")
        expect(page.locator("#gv_cde_code")).to_have_value("SALE.AMT")
        page.fill("#gv_version", "v2")
        page.fill("#gv_value", "0")
        review()
        page.click("[data-op=publish]")
        expect(page.locator("#gv_records")).to_contain_text("已停用")
        expect(page.locator("#gv_alerts")).to_contain_text("已关闭")
        data = page.request.get(base + "/api/governance").json()
        (active,) = [i for i in data["items"] if i["state"] == "published"]
        assert active["version"] == "v2" and active["expression"] == "SUM(amount)"
        assert active["aliases"] == ["交付订单金额"] and active["check"]["state"] == "passed"
        assert page.locator("#gov_workspace").evaluate("(e)=>e.scrollWidth<=e.clientWidth+1")
        assert not errors, errors
        print(json.dumps({"cycle": "passed", "errors": errors}))


if __name__ == "__main__":
    test_governance_cycle()
