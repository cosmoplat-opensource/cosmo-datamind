"""Run directly in an isolated workdir. No online model and no production data."""

from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


@contextmanager
def governance_page(evaluate=False, *, tutorial=False):
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as cleanup:
        work = Path(tmp) / "work"
        work.mkdir()
        if not tutorial:
            for seed in ("demo_ir.json", "action_types.json"):
                shutil.copyfile(Path(os.environ.get("DATAMIND_TEST_FIXTURES", ROOT / "workdir")) / seed, work / seed)
        db = work / "demo.db" if tutorial else Path(tmp) / "test.db"
        if tutorial:
            for key in tuple(os.environ):
                if key.startswith("DATAMIND_LLM_") or key in {"CLAW_DRIVER", "DATAMIND_PIN_DRIVER"}:
                    del os.environ[key]
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript((ROOT / "examples/sample_db.sql").read_text())
        else:
            shutil.copyfile(ROOT / "examples/demo_metrics.db", db)
        os.environ.update(
            DATAMIND_DB=str(db), DATAMIND_WORKDIR=str(work), DATAMIND_ENGINE_DIR=tmp, DATAMIND_OUTPUTS_DIR=tmp
        )
        if tutorial:
            import quick_build

            metrics = json.loads((ROOT / "examples/sample_metrics.json").read_text(encoding="utf-8"))
            ir = quick_build.build(str(db), str(work / "built_myfirst.json"), "我的第一张本体", metrics=metrics)
            assert len(ir["objects"]) == len(ir["relations"]) == 6
            assert sum(r["status"] == "verified" for r in ir["relations"]) == 4
        # 环境变量设好之后再导入:工作目录在导入时确定。
        import bp_eval
        import server

        # 在临时库被清理前停止构建和设计任务，避免轮询已删除的数据库。
        cleanup.callback(server.app.extensions['robotics'].close)

        if not tutorial:
            server._drv_order = lambda *a, **k: []
        if evaluate:
            bp_eval._eval_sql_gen = lambda *a, **k: (
                "SELECT round(sum(amount)/10000,1) FROM fact_sales_order WHERE status<>'returned'",
                "",
            )
            bp_eval._run_eval_thread(model="offline", limit=1)
        http = make_server("127.0.0.1", 0, server.app, threaded=True)
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        cleanup.callback(http.server_close)
        cleanup.callback(worker.join, 5)
        cleanup.callback(http.shutdown)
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
            if not tutorial:
                page.locator(".nav[data-p=quality]").click()
                page.select_option("#gv_table", "fact_sales_order")
                page.select_option("#gv_column", "amount")
            yield page, base, errors
        finally:
            browser.close()
