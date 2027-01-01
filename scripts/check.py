#!/usr/bin/env python3
"""Reproducible local/CI checks against disposable fixtures, with no configured LLM.

Usage: .venv/bin/python scripts/check.py --suite all
Reports stay in .check-results; the server and runtime workdir are always cleaned up.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import socket
import signal
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
GOVERNANCE_MODULES = ("bp_governance.py,data_governance.py,governance_worker.py,governance_model.py,"
                      "governance_reports.py,query_evidence.py,metric_choice.py")
ROUTE_LAYER = ("server.py,bp_actions.py,bp_governance.py,bp_engine.py,bp_metrics.py,bp_semantic.py,bp_qa_health.py,bp_eval_set.py,bp_skills.py,bp_eval.py,bp_connections.py,srv_connections.py,srv_fetch.py,srv_state.py,srv_static.py,srv_messages.py,bp_watch.py,srv_build.py,"
               "bp_build.py,bp_build_inputs.py,bp_catalog.py,bp_metric_view.py,bp_ontology_annotate.py,bp_ontology_chat.py,bp_ontology_check.py,bp_ontology_edit.py,bp_ontology_forge.py,bp_ontology_view.py,bp_pages.py,bp_release.py,bp_sparql.py,bp_system.py,bp_viz.py,srv_build_jobs.py,srv_build_proposals.py,srv_graph_edits.py,srv_graph_store.py,bp_decision.py,srv_actions.py,srv_engine.py,"
               "asset_lifecycle.py,bp_robotics.py,bp_robotics_application.py,bp_robotics_review.py,"
               "bp_robotics_task.py,bp_application_contracts.py")


def isolated_env(directory):
    env = dict(os.environ, COVERAGE_REPO_ROOT=str(ROOT))
    for key in tuple(env):
        if key.startswith("DATAMIND_") or key in {
            "CLAW_DRIVER", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ZHIPU_API_KEY",
            "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "DASHSCOPE_API_KEY",
            "HERMES_PROVIDER", "HERMES_MODEL", "CLAUDE_MODEL", "OPENCLAW_MODEL",
        }:
            env.pop(key, None)
    work = directory / "workdir"
    work.mkdir()
    # Only committed fixture bytes: never copy local secrets or the user's edited graphs.
    names = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "HEAD", "workdir"], cwd=ROOT, text=True).splitlines()
    for name in names:
        if Path(name).suffix != ".json":
            continue
        dest = directory / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(subprocess.check_output(["git", "show", "HEAD:" + name], cwd=ROOT))
    env.update(DATAMIND_WORKDIR=str(work), DATAMIND_DB=str(ROOT / "examples/demo_metrics.db"),
               DATAMIND_ENGINE_DIR=str(directory / "no-engine"),
               DATAMIND_OUTPUTS_DIR=str(directory / "no-outputs"),
               DATAMIND_HOST="127.0.0.1", PYTHONUNBUFFERED="1")
    return env


def unit_command(py, reports, workers):
    if workers not in range(1, 5):
        raise ValueError('Unit workers must be between 1 and 4')
    # A partition has no global denominator until HTTP and all unit partitions are merged.
    command = [py, '-m', 'pytest', 'tests/', '-ra', '--cov', '--cov-report=', '--cov-fail-under=0',
               '--cov-config=' + str(ROOT / 'pyproject.toml'), '--durations=30',
               '--junitxml=' + str(Path(reports) / 'unit.xml')]
    if workers > 1:
        command.extend(['-n', str(workers), '--dist', 'worksteal'])
    return command


def missing_parallel_plugins(workers):
    """并行跑单元测试要用的 pytest 插件里,当前环境缺少哪些。串行(workers=1)只要覆盖率插件。"""
    needed = {"pytest_cov": "pytest-cov"}
    if workers > 1:
        needed["xdist"] = "pytest-xdist"
    return [package for module, package in needed.items() if importlib.util.find_spec(module) is None]


def run_check(name, args, env, reports, results):
    start = time.monotonic()
    # Hosted runners also verify the complete RDF build and validation paths under coverage.
    timeout = {"unit": 7200, "unit-shard": 3300, "navigation-browser": 720}.get(name, 600)
    with (reports / f"{name}.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log.write(f"\nFAIL: acceptance process exceeded {timeout} seconds\n")
            code = 124
        finally:
            # 正常返回时 wait 已回收子进程。只在超时或中断时终止未退出的任务。
            if process.poll() is None:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError as exc:
                        log.write(f"无法终止检查进程组，改为终止子进程。{exc}\n")
                        process.kill()
                else:
                    process.kill()
                process.wait()
    results.append({"name": name, "exit_code": code,
                    "seconds": round(time.monotonic() - start, 3), "log": f"{name}.log"})
    (reports / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"{name}: {'PASS' if code == 0 else 'FAIL'} ({results[-1]['seconds']}s)", flush=True)
    if code:
        print((reports / f"{name}.log").read_text()[-8000:], flush=True)
    return code == 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--suite", choices=("unit", "integration", "ui", "all", "serve"), default="all")
    ap.add_argument("--workers", type=int, choices=range(1, 5), default=min(4, os.cpu_count() or 1),
                    help="Bounded unit workers; use 1 for the serial comparison")
    ap.add_argument("--sample", choices=("zh", "en"), default="zh", help="Language of the bundled sample data (serve only)")
    ap.add_argument("--report-dir", type=Path, default=ROOT / ".check-results")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--unit-shard", nargs=2, type=int, metavar=("INDEX", "COUNT"),
                      help="Run a partition of the unit suite and save its branch coverage for CI.")
    mode.add_argument("--combine-unit", nargs="+", type=Path, metavar="COVERAGE_FILE",
                      help="Combine coverage from all successful unit partitions and enforce the floors.")
    args = ap.parse_args()
    if (args.unit_shard or args.combine_unit) and args.suite != "unit":
        ap.error("partition options require --suite unit")
    if args.suite in ("unit", "all") and not args.combine_unit and (missing := missing_parallel_plugins(args.workers)):
        # 否则 pytest 只报 unrecognized arguments: -n,看不出是开发依赖没装全
        ap.error("missing " + ", ".join(missing) + "; run: python -m pip install -r requirements-dev.txt")
    reports = args.report_dir.resolve()
    reports.mkdir(parents=True, exist_ok=True)
    results = []
    (reports / "summary.json").write_text("[]\n")
    with tempfile.TemporaryDirectory(prefix="datamind-check-") as raw:
        env = isolated_env(Path(raw))
        env["COVERAGE_FILE"] = str(reports / ".coverage")
        # DR-147: targeted checks may use different follow-imports settings.
        # Do not reuse their incremental type cache for the full regression gate.
        env["MYPY_CACHE_DIR"] = str(reports / ".mypy_cache")
        py = sys.executable
        if args.unit_shard:
            env["COVERAGE_FILE"] = str(reports / "coverage-data")
            # 分组内同样并行：xdist 各进程独立收集并按相同规则筛选本组用例，pytest-cov 合并覆盖率。
            command = [*unit_command(py, reports, args.workers), "--ci-shard", *map(str, args.unit_shard)]
            return int(not run_check("unit-shard", command, env, reports, results))
        if args.suite in ("unit", "all"):
            inputs = args.combine_unit
            if not inputs:
                # CI 的汇总入口只合并覆盖率；lint 与类型检查由独立的 static 任务承担，不被单测失败遮住。
                run_check("lint", [py, "-m", "ruff", "check", "."], env, reports, results)
                run_check("types", [py, "-m", "mypy", "."], env, reports, results)
                unit_data = reports / "unit-data"
                unit_env = dict(env, COVERAGE_FILE=str(unit_data))
                run_check("unit", unit_command(py, reports, args.workers), unit_env, reports, results)
                if results[-1]["exit_code"] not in (0, 1):
                    return 1
                http = reports / "http"
                if not run_check("http-coverage", [py, "scripts/check.py", "--suite", "integration",
                                                   "--report-dir", str(http)], env, reports, results):
                    return 1
                inputs = [unit_data, http / "coverage-data"]
            for name, command in (
                ("coverage-combine", [py, "-m", "coverage", "combine", "--keep", *map(str, inputs)]),
                ("coverage", [py, "-m", "coverage", "report"]),
                # 分层下限(DR-106):确定性模块与路由层各自不得低于基线,避免高覆盖的小模块掩盖 server.py。
                # 下限取略低于实测值(DR-200);原先的 87/61 远低于全局 99%,任何情况下都不会先于全局下限触发。
                ("coverage-core", [py, "-m", "coverage", "report", "--omit=" + ROUTE_LAYER + ",tests/*,ath_adapter/e2e/*",
                                   "--fail-under=99"]),
                ("coverage-routes", [py, "-m", "coverage", "report", "--include=" + ROUTE_LAYER, "--fail-under=98.5"]),
                ("coverage-governance", [py, "-m", "coverage", "report", "--include=" + GOVERNANCE_MODULES,
                                         "--fail-under=99"]),
            ):
                run_check(name, command, env, reports, results)
                if name == "coverage-combine" and results[-1]["exit_code"]:
                    return 1
        if args.suite in ("integration", "ui", "all", "serve"):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env.update(DATAMIND_PORT=str(port), DATAMIND_URL=f"http://127.0.0.1:{port}")
            if args.suite == "serve":
                env["DATAMIND_SAMPLE_LANG"] = args.sample
            # Raw fragments live only for this run. Never combine a previous server's data.
            measure = args.suite == "integration"
            prefix = [py]
            if measure:
                env["COVERAGE_FILE"] = str(Path(raw) / "coverage-data")
                prefix += ["-m", "coverage", "run", "--parallel-mode"]
            with (reports / "server.log").open("w", encoding="utf-8") as log:
                server = subprocess.Popen([*prefix, "-m", "gunicorn", "-c", "gunicorn.conf.py", "wsgi:application"],
                                          cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline and server.poll() is None:
                        try:
                            with urlopen(env["DATAMIND_URL"] + "/api/db/check", timeout=1) as response:
                                if json.load(response).get("ok"):
                                    break
                        except (OSError, ValueError):
                            pass
                        time.sleep(0.2)
                    else:
                        raise RuntimeError(f"Isolated server failed to start; see {reports / 'server.log'}")
                    print(f"Isolated server: {env['DATAMIND_URL']} (temporary workdir)", flush=True)
                    if args.suite == "serve":
                        try:
                            server.wait()
                        except KeyboardInterrupt:
                            pass
                    if measure:
                        run_check("integration", [*prefix, "test_all.py"], env, reports, results)
                        run_check("strict10", [py, "scripts/test_ontology_strict_10_rounds.py",
                                  "--url", env["DATAMIND_URL"], "--workdir", env["DATAMIND_WORKDIR"],
                                  "--graph", "built_2d74f0", "--report", str(reports / "strict10.json")],
                                  env, reports, results)
                    if args.suite in ("ui", "all"):
                        # 浏览器路径只传给验收客户端，不注入已启动的应用服务。
                        if os.environ.get("DATAMIND_BROWSER_EXECUTABLE"):
                            env["DATAMIND_BROWSER_EXECUTABLE"] = os.environ["DATAMIND_BROWSER_EXECUTABLE"]
                        for name in ("governance-cycle", "governance-journey", "governance-candidates", "governance-register", "quickstart-browser"):
                            run_check(name, [py, f"tests/frontend/{name}.py"], env, reports, results)
                        for name, file in (("master-workflows-browser", "master_workflows_browser.py"),
                                           ("result-scope-browser", "result_scope_browser.py"),
                                           ("business-name-browser", "business_name_browser.py"),
                                           ("state-transition-browser", "state_transition_browser.py"),
                                           ("navigation-browser", "navigation_transitions.py"),
                                           ("representation-browser", "representation_fidelity_browser.py"),
                                           ("page-values-browser", "page_value_contracts.py"),
                                           ("page-sweep-browser", "page_sweep.py")):
                            run_check(name, [py, "-m", "pytest", f"tests/frontend/{file}",
                                             "--junitxml", str(reports / f"{name}.xml")], env, reports, results)
                        run_check("functional-browser", [py, "-m", "pytest", "tests/frontend/functional_workflows.py"],
                                  env, reports, results)
                        run_check("build-webkit-browser", [py, "-m", "pytest", "tests/frontend/build_viewport_browser.py"],
                                  env, reports, results)
                        run_check("qa-history-browser", [py, "-m", "pytest", "tests/frontend/qa_history_browser.py"],
                                  env, reports, results)
                        for name in ("test_ui", "test_ui_ops"):
                            run_check(name, [py, name + ".py"], env, reports, results)
                        run_check("build-browser", [py, "tests/frontend/build-browser.py",
                                  "--url", env["DATAMIND_URL"], "--output", str(reports / "build-browser")],
                                  env, reports, results)
                        # DR-147: owns an enabled server/root, never reuses the legacy server.
                        run_check("robotics-browser", [py, "tests/frontend/robotics-build-browser.py",
                                  "--output", str(reports / "robotics-browser")], env, reports, results)
                        run_check("robotics-review-browser", [py, "tests/frontend/robotics-review-browser.py",
                                  "--output", str(reports / "robotics-review-browser")], env, reports, results)
                        run_check("robotics-task-browser", [py, "tests/frontend/robotics-task-browser.py",
                                  "--output", str(reports / "robotics-task-browser")], env, reports, results)
                        run_check("robotics-design-browser", [py, "tests/frontend/robotics-design-browser.py",
                                  "--output", str(reports / "robotics-design-browser")], env, reports, results)
                        # DR-166: both staged and fixed Ontology graph graphs, geometry and scale.
                        run_check("robotics-interactive-ontology-graph-browser", [py, "tests/frontend/robotics-interactive-ontology-graph-browser.py",
                                  "--output", str(reports / "robotics-interactive-ontology-graph-browser")], env, reports, results)
                        # DR-155: real fixed-version detail, preparation and history navigation.
                        run_check("ontology-detail-browser", [py, "tests/frontend/ontology-detail-browser.py",
                                  "--output", str(reports / "ontology-detail-browser")], env, reports, results)
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
            if measure and all(r["exit_code"] == 0 for r in results):
                env["COVERAGE_FILE"] = str(reports / "coverage-data")
                run_check("http-combine", [py, "-m", "coverage", "combine", raw], env, reports, results)
    (reports / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(result["exit_code"] for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
