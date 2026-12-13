"""Review local suggestions without submitting any candidate automatically."""

from playwright.sync_api import expect
from governance_browser import governance_page


def test_governance_candidates():
    with governance_page() as (page, base, errors):
        page.select_option("#gv_column", "order_id")
        page.click("[data-op=profile]")
        expect(page.locator("#gv_suggestions")).to_contain_text("主键")
        page.click("[data-op=apply-cde]")
        expect(page.locator("#gv_kind")).to_have_value("unique")
        expect(page.locator("#gv_cde_code")).to_have_value("")
        page.select_option("#gv_column", "amount")
        page.click("#gv_new details summary")
        page.fill(
            "#gv_sql",
            "SELECT SUM(amount) AS total, MAX(order_id) AS last_id FROM fact_sales_order WHERE status='delivered'",
        )
        page.fill("#gv_output", "total")
        page.click("[data-op=caliber]")
        expect(page.locator("#gv_definition")).to_have_value(
            "对 fact_sales_order.amount 求和，适用条件为 WHERE status = 'delivered'"
        )
        assert "SUM(amount)" in page.input_value("#gv_technical")
        assert "order_id" not in page.input_value("#gv_technical")
        page.fill("#gv_definition", "已由业务人员修正的口径")
        page.click("[data-op=caliber]")
        expect(page.locator("#gv_status")).to_contain_text("保留")
        assert page.input_value("#gv_definition") == "已由业务人员修正的口径"
        assert not page.request.get(base + "/api/governance").json()["items"]
        assert not errors, errors
        print("CDE and ETL suggestions passed")


if __name__ == "__main__":
    test_governance_candidates()
