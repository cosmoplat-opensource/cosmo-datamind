# -*- coding: utf-8 -*-
"""浏览器试用环境与“接自己的数据库”反馈入口(DR-234)。"""
import json
import os
import pathlib
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlparse

import pytest

import server

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIGS = [".devcontainer/devcontainer.json", ".devcontainer/en/devcontainer.json"]
LINKED = ["README.md", "README.en.md", "docs/guides/faq.md", "docs/guides/faq.en.md",
          "docs/guides/own-database.md", "docs/guides/own-database.en.md", "ui/index.html"]


def _links(prefix):
    for name in LINKED:
        for url in re.findall(re.escape(prefix) + r"[^\s)\"<]*", (ROOT / name).read_text(encoding="utf-8")):
            yield name, url


@pytest.mark.parametrize("path", CONFIGS)
def test_the_trial_environment_uses_the_supported_python_and_existing_scripts(path):
    config = json.loads((ROOT / path).read_text(encoding="utf-8"))
    base = re.search(r"^FROM python:(\d+\.\d+)", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.M).group(1)
    assert config["image"].endswith("python:" + base)
    for key in ("postCreateCommand", "postStartCommand"):
        assert (ROOT / config[key].split()[-1]).is_file()
    assert config["forwardPorts"] == [8092] and "visibility" not in config["portsAttributes"]["8092"]
    assert config.get("containerEnv", {}).get("DATAMIND_SAMPLE_LANG") == ("en" if "/en/" in path else None)


def test_every_trial_link_points_at_a_configuration_in_the_repository():
    links = list(_links("https://codespaces.new/"))
    assert {n for n, _ in links} == {"README.md", "README.en.md", "docs/guides/faq.md", "docs/guides/faq.en.md"}
    for name, url in links:
        path = parse_qs(urlparse(url).query).get("devcontainer_path", [CONFIGS[0]])[0]
        assert path == CONFIGS[".en." in name], url


@pytest.mark.parametrize("env, origin, shown", [
    ({}, "", "http://127.0.0.1:8092"),
    ({"CODESPACE_NAME": "my-space"}, "https://my-space-8092.app.github.dev", "https://my-space-8092.app.github.dev"),
    ({"CODESPACE_NAME": "s", "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "example.dev", "DATAMIND_SAMPLE_LANG": "en"},
     "https://s-8092.example.dev", "https://s-8092.example.dev/?lang=en"),
])
def test_starting_registers_the_forwarded_address(tmp_path, env, origin, shown):
    """用假的 python 代替服务,只看启动脚本传入的来源和给出的地址。"""
    shutil.copytree(ROOT / ".devcontainer", tmp_path / ".devcontainer")
    fake = tmp_path / ".venv/bin/python"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/bin/sh\necho "origin=$DATAMIND_PUBLIC_ORIGIN args=$*"\n', encoding="utf-8")
    fake.chmod(0o755)
    out = subprocess.run(["bash", str(tmp_path / ".devcontainer/start.sh")], capture_output=True, text=True, timeout=30,
                         env={"PATH": os.environ["PATH"], **env}, check=True).stdout.splitlines()
    assert out == [f"origin={origin} args=scripts/service.py start", f"DataMind: {shown}"]


@pytest.mark.parametrize("host, origin, error", [
    ("s-8092.app.github.dev", "https://s-8092.app.github.dev", "问题须为字符串"),      # 转发时保留原域名
    ("localhost:8092", "http://localhost:8092", "问题须为字符串"),                      # 转发时改写成本机地址
    ("localhost:8092", "https://localhost:8092", "问题须为字符串"),                     # 改写后的协议可能不同
    ("localhost:8092", "https://localhost:9000", "跨站请求被拒绝"),                     # 本机其他端口仍不受信
    ("localhost:8092", "http://127.0.0.1:8092", "跨站请求被拒绝"),
    ("s-8092.app.github.dev", "http://s-8092.app.github.dev", "跨站请求被拒绝"),        # 非本机地址仍比较协议
    ("s-8092.app.github.dev", "https://other-8092.app.github.dev", "跨站请求被拒绝"),   # 别人的环境不受信
    ("other-8092.app.github.dev", "https://other-8092.app.github.dev", "请求 Host 未获允许"),
])
def test_only_the_registered_forwarded_address_can_write(monkeypatch, host, origin, error):
    """通过来源校验的请求才会走到参数检查。"""
    public, hosts = server._origin_policy("https://s-8092.app.github.dev", "", "127.0.0.1")
    monkeypatch.setattr(server, "_PUBLIC_ORIGIN", public)
    monkeypatch.setattr(server, "_TRUSTED_HOSTS", hosts)
    reply = server.app.test_client().post("/api/chat", json={"q": 1}, headers={"Host": host, "Origin": origin})
    assert reply.get_json()["error"].startswith(error)


def test_every_feedback_link_opens_the_database_form():
    links = [(n, u) for n, u in _links("https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new")]
    assert {n for n, _ in links} == set(LINKED) - {"docs/guides/faq.md", "docs/guides/faq.en.md"}
    for _name, url in links:
        # 只带表单名,不把本机信息写进地址
        query = parse_qs(urlparse(url).query)
        assert set(query) == {"template"} and (ROOT / ".github/ISSUE_TEMPLATE" / query["template"][0]).is_file()


def test_the_form_asks_for_the_step_and_warns_about_private_data():
    form = (ROOT / ".github/ISSUE_TEMPLATE/own_database.yml").read_text(encoding="utf-8")
    ids = re.findall(r"^    id: (\w+)$", form, re.M)
    assert ids == ["source", "step", "what", "schema", "version"]
    assert "请勿粘贴密码" in form and "leave out passwords" in form
