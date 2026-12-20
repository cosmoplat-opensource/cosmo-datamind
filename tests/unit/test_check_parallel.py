"""Bounded workers and CI partitions retain dependencies and coverage gates — DR-168."""
from importlib import import_module
import os
import runpy
import subprocess
import sys

import pytest
import yaml


@pytest.fixture
def ci_jobs():
    module = import_module('scripts.check')
    return yaml.safe_load((module.ROOT / '.github/workflows/ci.yml').read_text())['jobs']


def test_unit_command_keeps_all_tests_and_explicit_parallel_coverage(tmp_path):
    module = import_module('scripts.check')
    command = module.unit_command(sys.executable, tmp_path, 4)
    assert command[:3] == [sys.executable, '-m', 'pytest']
    assert 'tests/' in command and '-ra' in command
    assert command[command.index('-n') + 1] == '4'
    assert command[command.index('--dist') + 1] == 'worksteal'
    assert '--cov' in command and '--cov-report=' in command
    assert any(arg.startswith('--junitxml=') for arg in command)
    assert '--durations=30' in command
    serial = module.unit_command(sys.executable, tmp_path, 1)
    assert '-n' not in serial and '--cov' in serial and 'tests/' in serial
    for workers in (0, 5, -1):
        with pytest.raises(ValueError):
            module.unit_command(sys.executable, tmp_path, workers)


@pytest.mark.parametrize('workers', [1, 2])
def test_design_browser_entry_keeps_full_suite_and_bounded_isolated_workers(tmp_path, monkeypatch, workers):
    module = import_module('scripts.check')
    source = module.ROOT / 'tests/frontend/robotics-design-browser.py'
    calls = []
    monkeypatch.setenv('DATAMIND_ROBOTICS_DESIGN_TEST_OUTPUT', 'synthetic-test-output')
    monkeypatch.setattr(pytest, 'main', lambda args: calls.append(args) or 1)
    monkeypatch.setattr(sys, 'argv', [str(source), '--output', str(tmp_path), '--workers', str(workers)])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(source), run_name='__main__')
    assert caught.value.code == 1, 'browser failures must propagate'
    args = calls[0]
    assert args[0] == str(source) and '-k' not in args and '-m' not in args
    assert '--junitxml=' + str(tmp_path / 'results.xml') in args
    assert '--durations=20' in args
    if workers == 2:
        assert args[args.index('-n') + 1] == '2'
        assert args[args.index('--dist') + 1] == 'worksteal'
    else:
        assert '-n' not in args


@pytest.mark.parametrize('workers', [None, 1, 2])
@pytest.mark.parametrize('selected', [None, 'unused_profile_is_preserved'])
def test_task_browser_entry_preserves_cases_bounded_workers_and_failures(tmp_path, monkeypatch, workers, selected):
    module = import_module('scripts.check')
    source = module.ROOT / 'tests/frontend/robotics-task-browser.py'
    calls = []
    monkeypatch.setenv('DATAMIND_ROBOTICS_TASK_TEST_OUTPUT', 'synthetic-task-output')
    monkeypatch.setattr(pytest, 'main', lambda args: calls.append(args) or 1)
    command = [str(source), '--output', str(tmp_path)]
    if workers is not None:
        command.extend(['--workers', str(workers)])
    if selected:
        command.extend(['--case', selected])
    monkeypatch.setattr(sys, 'argv', command)
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(source), run_name='__main__')
    assert caught.value.code == 1, 'browser failures must propagate'
    args = calls[0]
    assert args[0] == str(source) and '-m' not in args
    assert '--junitxml=' + str(tmp_path / 'junit.xml') in args
    assert '--durations=20' in args and '-vv' in args and '--tb=short' in args
    assert os.environ['DATAMIND_ROBOTICS_TASK_TEST_OUTPUT'] == str(tmp_path)
    if workers != 1:
        assert args[args.index('-n') + 1] == '2'
        assert args[args.index('--dist') + 1] == 'worksteal'
    else:
        assert '-n' not in args
    if selected:
        assert args[args.index('-k') + 1] == selected
    else:
        assert '-k' not in args


@pytest.mark.parametrize('workers', [0, 3])
def test_task_browser_entry_rejects_unbounded_workers(tmp_path, monkeypatch, workers):
    module = import_module('scripts.check')
    calls = []
    monkeypatch.setattr(pytest, 'main', lambda args: calls.append(args))
    monkeypatch.setattr(sys, 'argv', ['robotics-task-browser.py', '--output', str(tmp_path),
                                    '--workers', str(workers)])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(module.ROOT / 'tests/frontend/robotics-task-browser.py'), run_name='__main__')
    assert caught.value.code == 2 and calls == []


@pytest.mark.parametrize('failure', [False, True])
def test_parallel_workers_merge_coverage_and_propagate_failures(tmp_path, failure):
    module = import_module('scripts.check')
    reports = tmp_path / 'reports'; reports.mkdir()
    tests = tmp_path / 'tests'; tests.mkdir()
    (tmp_path / 'left.py').write_text('def value():\n    return 1\n')
    (tmp_path / 'right.py').write_text('def value():\n    return 2\n')
    (tmp_path / 'pyproject.toml').write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    (tests / 'test_workers.py').write_text(
        'import os\nfrom pathlib import Path\nimport pytest\n'
        '@pytest.mark.parametrize("index", [0,1,2,3])\n'
        'def test_value(index):\n'
        '    import left, right\n'
        '    Path("worker-"+os.environ["PYTEST_XDIST_WORKER"]).write_text("ran")\n'
        '    assert (left.value() if index < 2 else right.value()) == (1 if index < 2 else 2)\n'
        + ('    assert index != 3\n' if failure else ''))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('COV_CORE_', 'COVERAGE_')) and k != 'PYTEST_ADDOPTS'}
    env['COVERAGE_FILE'] = str(reports / '.coverage')
    config = tmp_path / 'coverage.ini'
    config.write_text('[run]\nbranch = True\nsource = left,right\n[report]\nfail_under = 74\n')
    command = [('--cov-config=' + str(config)) if arg.startswith('--cov-config=') else arg
               for arg in module.unit_command(sys.executable, reports, 2)]
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == int(failure), result.stdout + result.stderr
    from coverage import CoverageData
    data = CoverageData(basename=str(reports / '.coverage')); data.read()
    assert data.has_arcs(), result.stdout + result.stderr
    for name in ('left.py', 'right.py'):
        assert 2 in data.lines(str(tmp_path / name))
    assert len(list(tmp_path.glob('worker-*'))) == 2
    assert (reports / 'unit.xml').is_file()


def test_ci_unit_job_installs_dependencies_required_by_all_collected_tests(ci_jobs):
    job = ci_jobs['unit_tests']
    steps = job['steps']
    commands = [step.get('run', '') for step in steps]
    assert any('-r requirements-dev.txt' in command and '-r requirements-ui.txt' in command
               for command in commands)
    assert any('playwright install --with-deps chromium' in command for command in commands)
    assert any(step.get('uses', '').startswith('actions/setup-node@') for step in steps)
    checks = next(step for step in steps if step.get('id') == 'checks')
    assert '--suite unit --unit-shard' in checks['run']
    assert checks['env']['SHARD'] == '${{ matrix.shard }}'
    assert checks['env']['COUNT'] == '${{ strategy.job-total }}'
    assert job['strategy']['matrix']['shard'] == list(range(1, 5))
    assert job['strategy']['fail-fast'] is False
    upload = next(step for step in steps if step.get('uses', '').startswith('actions/upload-artifact@'))
    assert 'always()' in upload['if']
    assert upload['with']['name'] == 'unit-shard-${{ matrix.shard }}'
    assert upload['with']['if-no-files-found'] == 'error'


def test_ci_aggregate_requires_successful_partitions_and_all_coverage_inputs(ci_jobs):
    job = ci_jobs['unit']
    assert set(job['needs']) == {'unit_tests', 'integration'}
    assert '!cancelled()' in job['if']
    guard = job['steps'][0]
    assert guard['if'] == "needs.unit_tests.result != 'success' || needs.integration.result != 'success'"
    assert guard['run'].strip() == 'exit 1'
    commands = [step.get('run', '') for step in job['steps']]
    assert any('-r requirements-dev.txt' in command and '-r requirements-ui.txt' in command
               for command in commands)
    download = next(step for step in job['steps']
                    if step.get('uses', '').startswith('actions/download-artifact@') and 'pattern' in step['with'])
    assert download['with']['pattern'] == 'unit-shard-*'
    checks = next(step for step in job['steps'] if step.get('id') == 'checks')
    assert checks['env']['COUNT'] == '${{ needs.unit_tests.outputs.count }}'
    assert 'i<=COUNT' in checks['run']
    assert 'unit-shard-$i/coverage-data' in checks['run']
    assert 'integration-results/coverage-data' in checks['run']
    assert any(step.get('with', {}).get('name') == 'integration-results' for step in job['steps'])
    assert '--suite unit --combine-unit "${inputs[@]}"' in checks['run']


@pytest.fixture
def check_stage_calls(monkeypatch):
    module = import_module('scripts.check')
    calls = []
    exit_codes = {}
    monkeypatch.setattr(module, 'isolated_env', lambda directory: {})

    def record(name, command, env, reports, results):
        calls.append((name, command, dict(env)))
        code = exit_codes.get(name, 0)
        results.append({'name': name, 'exit_code': code})
        return code == 0

    monkeypatch.setattr(module, 'run_check', record)
    return module, calls, exit_codes


@pytest.mark.parametrize('workers', [1, 4])
@pytest.mark.parametrize('exit_code', [0, 1, 2])
def test_normal_unit_entry_honors_workers_and_keeps_failure_and_coverage_gates(
        tmp_path, monkeypatch, check_stage_calls, workers, exit_code):
    module, calls, exit_codes = check_stage_calls
    reports = tmp_path / 'reports'
    exit_codes['unit'] = exit_code
    monkeypatch.setattr(sys, 'argv', ['check.py', '--suite', 'unit', '--workers', str(workers),
                                    '--report-dir', str(reports)])
    assert module.main() == int(bool(exit_code))
    assert calls[2][0] == 'unit'
    assert calls[2][1] == module.unit_command(sys.executable, reports.resolve(), workers)
    expected = ['lint', 'types', 'unit']
    if exit_code != 2:
        expected += ['http-coverage', 'coverage-combine', 'coverage', 'coverage-core', 'coverage-routes', 'coverage-governance']
    assert [name for name, _, _ in calls] == expected
    if exit_code != 2:
        assert '--suite' in calls[3][1] and 'integration' in calls[3][1]
        assert str(reports / 'unit-data') in calls[4][1]
        assert str(reports / 'http' / 'coverage-data') in calls[4][1]
        assert '--fail-under=99' in calls[6][1]
        assert '--fail-under=98.5' in calls[7][1]
        assert '--fail-under=99' in calls[8][1]
        assert '--include=' + module.GOVERNANCE_MODULES in calls[8][1]


def test_failed_service_suite_cannot_publish_combined_totals(tmp_path, monkeypatch, check_stage_calls):
    module, calls, exit_codes = check_stage_calls
    exit_codes["http-coverage"] = 1
    monkeypatch.setattr(sys, "argv", ["check.py", "--suite", "unit", "--report-dir", str(tmp_path)])
    assert module.main() == 1
    assert calls[-1][0] == "http-coverage"


@pytest.mark.parametrize('exit_code', [0, 1])
def test_ci_partition_entry_runs_only_its_tests_and_propagates_failure(
        tmp_path, monkeypatch, check_stage_calls, exit_code):
    module, calls, exit_codes = check_stage_calls
    reports = tmp_path / 'reports'
    exit_codes['unit-shard'] = exit_code
    monkeypatch.setattr(sys, 'argv', ['check.py', '--suite', 'unit', '--unit-shard', '2', '4',
                                    '--workers', '4', '--report-dir', str(reports)])
    assert module.main() == exit_code
    assert len(calls) == 1
    name, command, env = calls[0]
    assert name == 'unit-shard'
    # 分组内沿用有界并行命令,覆盖率仍写入该分组自己的数据文件。
    assert command == [*module.unit_command(sys.executable, reports, 4), '--ci-shard', '2', '4']
    assert command[command.index('-n') + 1] == '4' and '--cov' in command
    assert env['COVERAGE_FILE'] == str(reports / 'coverage-data')


@pytest.mark.parametrize('exit_code', [0, 1])
def test_ci_aggregate_merges_coverage_without_rerunning_tests_and_keeps_gates(
        tmp_path, monkeypatch, check_stage_calls, exit_code):
    module, calls, exit_codes = check_stage_calls
    inputs = [tmp_path / f'shard-{i}' / 'coverage-data' for i in (1, 2)]
    exit_codes['coverage-combine'] = exit_code
    monkeypatch.setattr(sys, 'argv', ['check.py', '--suite', 'unit', '--report-dir', str(tmp_path / 'reports'),
                                    '--combine-unit', *map(str, inputs)])
    assert module.main() == exit_code
    # lint 与类型检查在 CI 的 static 任务中运行,汇总入口不重复执行。
    expected = ['coverage-combine']
    if not exit_code:
        expected += ['coverage', 'coverage-core', 'coverage-routes', 'coverage-governance']
    assert [name for name, _, _ in calls] == expected
    assert calls[0][1] == [sys.executable, '-m', 'coverage', 'combine', '--keep', *map(str, inputs)]
    if not exit_code:
        assert '--fail-under=99' in calls[2][1]
        assert '--fail-under=98.5' in calls[3][1]
        assert '--fail-under=99' in calls[4][1]
        assert '--include=' + module.GOVERNANCE_MODULES in calls[4][1]


def test_child_coverage_keeps_the_repository_root_outside_the_checkout(tmp_path):
    """临时工作目录内的文件不能代替实际加载的生产模块。"""
    from coverage import CoverageData

    check = import_module('scripts.check')
    env = check.isolated_env(tmp_path)
    env.update(PYTHONPATH=str(check.ROOT), COVERAGE_FILE=str(tmp_path / 'child.coverage'))
    entry = tmp_path / 'entry.py'
    entry.write_text(
        'import scripts.check\n'
        'from llm_json import extract\n'
        'assert extract(\'{"count": 3}\') == {"count": 3}\n'
    )
    subprocess.run(
        [sys.executable, '-m', 'coverage', 'run', '--rcfile=' + str(check.ROOT / 'pyproject.toml'), str(entry)],
        cwd=tmp_path, env=env, check=True, timeout=30,
    )
    data = CoverageData(basename=env['COVERAGE_FILE'])
    data.read()
    assert data.has_arcs()
    assert data.lines(str(check.ROOT / 'llm_json.py'))
    assert str(entry) not in data.measured_files()
    assert str(check.ROOT / 'scripts/check.py') not in data.measured_files()


def test_ci_runs_each_branch_commit_once_and_reports_static_checks_independently(ci_jobs):
    module = import_module('scripts.check')
    workflow = yaml.safe_load((module.ROOT / '.github/workflows/ci.yml').read_text())
    triggers = workflow[True] if True in workflow else workflow['on']   # YAML 1.1 把键 on 读成布尔值
    assert triggers['push'] == {'branches': ['master']} and 'pull_request' in triggers
    assert 'github.event.pull_request.number' in workflow['concurrency']['group']
    static = ci_jobs['static']
    assert 'needs' not in static
    commands = ' ; '.join(step.get('run', '') for step in static['steps'])
    assert 'ruff check .' in commands and 'mypy .' in commands and 'pytest tests/meta' in commands
    aggregate = ' ; '.join(step.get('run', '') for step in ci_jobs['unit']['steps'])
    assert 'ruff' not in aggregate and 'mypy' not in aggregate
    for name in ('static', 'unit_tests', 'unit', 'integration', 'deployment_smoke', 'browser'):
        setup = next(step for step in ci_jobs[name]['steps'] if step.get('uses', '').startswith('actions/setup-python@'))
        assert setup['with']['cache'] == 'pip', name
    # 浏览器验收耗时长，只在手动触发时运行；其余任务照常随 push/PR 运行
    assert 'workflow_dispatch' in triggers
    assert ci_jobs['browser']['if'] == "${{ github.event_name == 'workflow_dispatch' }}"
    assert all('if' not in ci_jobs[name] for name in ('static', 'unit_tests', 'integration', 'container'))
    for name in ('unit_tests', 'browser'):
        cache = next(step for step in ci_jobs[name]['steps'] if step.get('uses', '').startswith('actions/cache@'))
        assert cache['with']['path'] == '~/.cache/ms-playwright'
        assert 'steps.playwright.outputs.version' in cache['with']['key'], name


def test_ci_partitions_are_disjoint_and_complete_inside_parallel_workers(tmp_path):
    """分组筛选在 xdist 各进程内执行,两个分组合起来恰好是全部用例,且各自留下覆盖率数据。"""
    module = import_module('scripts.check')
    tests = tmp_path / 'tests'; tests.mkdir()
    # 复用仓库 conftest 中真实的分组钩子,不复制其实现。
    (tests / 'conftest.py').write_text(
        'import importlib.util\n'
        f'spec = importlib.util.spec_from_file_location("repo_conftest", {str(module.ROOT / "tests/conftest.py")!r})\n'
        'repo = importlib.util.module_from_spec(spec); spec.loader.exec_module(repo)\n'
        'pytest_addoption = repo.pytest_addoption\n'
        'pytest_collection_modifyitems = repo.pytest_collection_modifyitems\n')
    (tmp_path / 'lib.py').write_text('def value(i):\n    return i\n')
    (tmp_path / 'pyproject.toml').write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    (tests / 'test_parts.py').write_text(
        'from pathlib import Path\nimport pytest\n'
        '@pytest.mark.parametrize("index", range(12))\n'
        'def test_value(index, request):\n'
        '    import lib\n'
        '    Path(request.config.rootpath, "ran-%d-%d" % (request.config.getoption("--ci-shard")[0], index)).write_text("")\n'
        '    assert lib.value(index) == index\n')
    config = tmp_path / 'coverage.ini'
    config.write_text('[run]\nbranch = True\nsource = lib\n')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('COV_CORE_', 'COVERAGE_')) and k != 'PYTEST_ADDOPTS'}
    from coverage import CoverageData
    for shard in (1, 2):
        reports = tmp_path / f'reports-{shard}'; reports.mkdir()
        env['COVERAGE_FILE'] = str(reports / 'coverage-data')
        command = [('--cov-config=' + str(config)) if arg.startswith('--cov-config=') else arg
                   for arg in module.unit_command(sys.executable, reports, 2)] + ['--ci-shard', str(shard), '2']
        result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        data = CoverageData(basename=str(reports / 'coverage-data')); data.read()
        assert 2 in data.lines(str(tmp_path / 'lib.py')), result.stdout + result.stderr
    ran = sorted(tuple(map(int, path.name.split('-')[1:])) for path in tmp_path.glob('ran-*'))
    assert sorted(index for _, index in ran) == list(range(12))
    assert {shard for shard, _ in ran} == {1, 2}


def test_missing_test_plugins_are_named_before_running(monkeypatch):
    module = import_module('scripts.check')
    found = {"pytest_cov": object(), "xdist": None}
    monkeypatch.setattr(module.importlib.util, "find_spec", lambda name: found.get(name))
    assert module.missing_parallel_plugins(4) == ["pytest-xdist"]
    assert module.missing_parallel_plugins(1) == []          # 串行不需要 xdist
    found["pytest_cov"] = None
    assert module.missing_parallel_plugins(1) == ["pytest-cov"]
