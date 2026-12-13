"""Run directly in an isolated workdir. No online model and no production data."""

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


@contextmanager
def governance_page(evaluate=False):
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        work = Path(tmp) / "work"
        work.mkdir()
        for seed in ("demo_ir.json", "action_types.json"):
            shutil.copyfile(Path(os.environ.get("DATAMIND_TEST_FIXTURES", ROOT / "workdir")) / seed, work / seed)
        db = Path(tmp) / "test.db"
        shutil.copyfile(ROOT / "examples/demo_metrics.db", db)
        os.environ.update(
            DATAMIND_DB=str(db), DATAMIND_WORKDIR=str(work), DATAMIND_ENGINE_DIR=tmp, DATAMIND_OUTPUTS_DIR=tmp
        )
        import server

        server._drv_order = lambda *a, **k: []
        if evaluate:
            server._eval_sql_gen = lambda *a, **k: (
                "SELECT round(sum(amount)/10000,1) FROM fact_sales_order WHERE status<>'returned'",
                "",
            )
            server._run_eval_thread(model="offline", limit=1)
        http = make_server("127.0.0.1", 0, server.app, threaded=True)
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{http.server_port}"
        from tests.browser_runtime import browser_executable

        browser = pw.chromium.launch(executable_path=browser_executable())
        try:
            page = browser.new_page(viewport={"width": 1370, "height": 920}, device_scale_factor=1.5)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
            page.goto(base, wait_until="networkidle")
            page.set_default_timeout(5500)
            page.locator(".nav[data-p=quality]").click()
            page.select_option("#gv_table", "fact_sales_order")
            page.select_option("#gv_column", "amount")
            yield page, base, errors
        finally:
            browser.close()
            http.shutdown()
            worker.join(5)
