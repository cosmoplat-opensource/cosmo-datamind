"""Shared isolated site and Chromium for the browser acceptance suite."""
import sys
from threading import Thread

import pytest
from werkzeug.serving import make_server


def pytest_collection_modifyitems(items):
    if sys.platform != "linux":
        return
    skip = pytest.mark.skip(reason="Linux WebKit 构建页已移出验收范围")
    for item in items:
        params = item.callspec.params if hasattr(item, "callspec") else {}
        device = params.get("device", ())
        webkit = params.get("scope_browser") == "webkit" or device[:1] == ("webkit",)
        if item.path.name == "build_viewport_browser.py" or (params.get("key") == "build" and webkit):
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def allow_test_sqlite_dirs(tmp_path_factory, monkeypatch):
    """验收用例把临时 SQLite 库建在 pytest 的临时目录里；服务只允许登记允许目录内的文件，
    这里把本次测试的临时根目录(连同子目录)加入允许范围，只影响测试进程。"""
    import os
    extra = [p for p in os.environ.get("DATAMIND_SQLITE_DIRS", "").split(os.pathsep) if p]
    monkeypatch.setenv("DATAMIND_SQLITE_DIRS", os.pathsep.join([*extra, str(tmp_path_factory.getbasetemp())]))


@pytest.fixture(scope="module")
def site():
    # tests/conftest.py 在导入应用前准备临时工作目录、示例库与离线引擎。
    from server import app

    with make_server("127.0.0.1", 0, app, threaded=True) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    from tests.browser_runtime import browser_executable

    with sync_playwright() as pw, pw.chromium.launch(executable_path=browser_executable()) as chromium:
        yield chromium
