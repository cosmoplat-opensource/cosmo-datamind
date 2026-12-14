"""验收命令应保留原退出状态，超时后回收尚在运行的子进程。"""

import json
import os
import subprocess
import sys

import pytest

from scripts.check import run_check


@pytest.mark.parametrize('code', [0, 7])
def test_completed_check_preserves_exit_status(tmp_path, monkeypatch, code):
    def unexpected_signal(*args):
        pytest.fail('已回收的进程不应再收到终止信号')

    monkeypatch.setattr(os, 'killpg', unexpected_signal, raising=False)
    command = [sys.executable, '-c', f'raise SystemExit({code})']
    assert run_check('done', command, os.environ.copy(), tmp_path, []) is (code == 0)
    assert json.loads((tmp_path / 'summary.json').read_text())[0]['exit_code'] == code


@pytest.mark.skipif(os.name != 'posix', reason='仅 POSIX 使用进程组')
@pytest.mark.parametrize('denied', [False, True])
def test_timeout_reaps_the_child_and_reports_the_timeout(tmp_path, monkeypatch, denied):
    wait = subprocess.Popen.wait
    kill_group = os.killpg
    children = []

    def timeout_on_first_wait(process, timeout=None):
        if not children:
            children.append(process)
            return wait(process, timeout=0)
        return wait(process, timeout=5)

    def signal_group(pid, sig):
        assert pid == children[0].pid
        if denied:
            raise PermissionError('group signal denied')
        kill_group(pid, sig)

    monkeypatch.setattr(subprocess.Popen, 'wait', timeout_on_first_wait)
    monkeypatch.setattr(os, 'killpg', signal_group)
    command = [sys.executable, '-c', 'import time; time.sleep(30)']
    assert not run_check('slow', command, os.environ.copy(), tmp_path, [])
    assert children[0].returncode is not None
    log = (tmp_path / 'slow.log').read_text()
    assert 'exceeded' in log and ('group signal denied' in log) == denied
    assert json.loads((tmp_path / 'summary.json').read_text())[0]['exit_code'] == 124
