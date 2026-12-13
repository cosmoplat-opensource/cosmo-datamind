"""Review a revised rule, filter and export its register, and inspect field changes."""

import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect

from governance_browser import governance_page


def test_register_and_review():
    with governance_page() as (page, base, errors), TemporaryDirectory() as out:

        def send(op, **fields):
            response = page.request.post(base + "/api/governance", data={"op": op, **fields})
            assert response.ok, response.text()
            return response.json()["item"]

        def proof(node, name):
            if os.environ.get("DATAMIND_PROOF_DIR"):
                page.locator(node).screenshot(
                    path=str(Path(os.environ["DATAMIND_PROOF_DIR"]) / (name + ".png")), animations="disabled"
                )

        common = dict(
            name="已交付订单金额",
            owner="销售核算组",
            domain="销售",
            asset_type="指标",
            table="fact_sales_order",
            column="amount",
            kind="minimum",
            scope_column="status",
            scope_value="delivered",
            unit="元",
            aliases=["交付单金额"],
            technical="按交付状态筛选后汇总订单金额",
        )
        origin = send(
            "draft",
            **common,
            value=50000,
            version="v1",
            sql="SELECT SUM(amount) AS total FROM fact_sales_order WHERE status='delivered'",
        )
        send("publish", id=origin["id"], reviewer="业务复核员")
        other = send(
            "draft",
            table="fact_sales_order",
            column="amount",
            asset_type="数据产品",
            owner="目录维护组",
            domain="财务",
            name="全部订单金额",
            kind="reference",
            aliases=["订单金额"],
        )
        send("publish", id=other["id"], reviewer="财务复核员")
        second = send(
            "draft",
            **common,
            value=0,
            version="v2",
            replaces=origin["id"],
            document="已交付订单金额（别名：订单金额）",
        )
        page.reload(wait_until="networkidle")
        page.locator(".nav[data-p=quality]").click()
        expect(page.locator("#gv_alerts")).to_contain_text("低于下限 1")
        page.locator("#gv_register > summary").click()
        page.select_option("#gvr_domain", "销售")
        page.select_option("#gvr_outcome", "failed")
        page.fill("#gvr_q", "交付单金额")
        page.click("#gvr_filter")
        expect(page.locator("#gvr_result")).to_contain_text("筛选出 1 / 3")
        expect(page.locator("#gv_records > details:visible")).to_have_count(1)
        with page.expect_download() as download:
            page.click("#gvr_export")
        path = Path(out) / "records.csv"
        download.value.save_as(path)
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1 and rows[0]["版本"] == "v1" and rows[0]["异常分类"] == "低于下限 1"
        proof("#gv_register", "register")
        page.click("#gvr_reset")
        expect(page.locator("#gv_records > details:visible")).to_have_count(3)
        row = page.locator(f'#gv_records > details[data-id="{second["id"]}"]')
        row.locator("summary").first.click()
        row.locator("[data-review]").click()
        review = row.locator(".gvr-review")
        expect(review).to_contain_text("阈值或允许值")
        expect(review).to_contain_text("低于下限")
        expect(review).to_contain_text("财务 · 全部订单金额")
        expect(review).to_contain_text("待确认")
        proof("#gv_records > details[open] .gvr-review", "version-comparison")
        page.locator("#gvr_impact > summary").click()
        page.fill(
            "#gvr_fields", "fact_sales_order.amount\nfact_sales_order.status\nfact_sales_order.no_such_column"
        )
        page.click("#gvr_analyze")
        expect(page.locator("#gvr_paths")).to_contain_text("已交付订单金额")
        expect(page.locator("#gvr_paths")).to_contain_text("未查到已登记依赖")
        page.fill("#gvr_fields", "fact_sales_order.amount\nfact_sales_order.status")
        page.click("#gvr_analyze")
        expect(page.locator("#gvr_paths")).not_to_contain_text("no_such_column")
        expect(page.locator("#gvr_paths")).to_contain_text("fact_sales_order.status")
        proof("#gvr_impact", "batch-impact")
        for size in [390, 1280]:
            page.set_viewport_size({"width": size, "height": 840})
            assert page.evaluate("""() => ['#gv_register','.gvr-review:not([hidden])','#gvr_impact'].every(s=>{
              const e=document.querySelector(s);return e&&e.scrollWidth<=e.clientWidth+1;
            })""")
        send("retire", id=other["id"], reviewer="财务复核员")
        page.click("#gvr_filter")
        expect(page.locator("#gvr_result")).to_contain_text("台账已更新")
        assert not errors, errors
        print("Register, version history, quality breakdown and dependency review passed")


if __name__ == "__main__":
    test_register_and_review()
