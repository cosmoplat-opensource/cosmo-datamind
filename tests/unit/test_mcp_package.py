"""PyPI 包 cosmo-datamind-mcp 与 MCP 注册表条目(packaging/mcp、server.json)。"""
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "packaging" / "mcp"


def _load_cli():
    spec = importlib.util.spec_from_file_location("cosmo_datamind_mcp_cli", PKG / "cosmo_datamind_mcp" / "cli.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_entry_points_log_then_serve(monkeypatch):
    cli = _load_cli()
    monkeypatch.setattr(sys, "argv", ["mcp"])
    calls = []

    class Fake:
        BASE = "http://x:1"

        @staticmethod
        def _log(msg):
            calls.append(("log", msg))

        @staticmethod
        def main():
            calls.append(("main",))

    loaded = []
    monkeypatch.setattr(cli, "_load", lambda name: loaded.append(name) or Fake)
    cli.actions()
    cli.build()
    assert loaded == ["mcp_action_server", "mcp_build_server"]
    assert calls[0] == ("log", "datamind-actions MCP server 启动 · BASE=http://x:1")
    assert calls[2] == ("log", "datamind-build MCP server 启动 · BASE=http://x:1")
    assert calls.count(("main",)) == 2


def test_streams_are_switched_to_utf8(monkeypatch):
    cli, seen = _load_cli(), []
    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, SimpleNamespace(reconfigure=lambda encoding, name=name: seen.append((name, encoding))))
    cli._utf8()
    monkeypatch.setattr(sys, "stdin", object())           # 被替换成没有 reconfigure 的对象时照常运行
    cli._utf8()
    monkeypatch.undo()
    assert seen[:3] == [("stdin", "utf-8"), ("stdout", "utf-8"), ("stderr", "utf-8")] and len(seen) == 5


def test_version_uses_transport_without_starting_server(monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", ["mcp", "--version"])
    monkeypatch.setitem(sys.modules, "mcp_transport", SimpleNamespace(__version__="9.8.7"))
    monkeypatch.setitem(sys.modules, "mcp_action_server", None)
    monkeypatch.setitem(sys.modules, "mcp_build_server", None)
    for entry in (cli.actions, cli.build):
        entry()
        out, err = capsys.readouterr()
        assert out.strip() == "9.8.7"
        assert not err


@pytest.mark.parametrize("entry, registration", [
    ("actions", "claude mcp add datamind -- uvx cosmo-datamind-mcp"),
    ("build", "claude mcp add datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp"),
])
def test_help_shows_registration_without_loading_server(entry, registration, monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setattr(sys, "argv", ["mcp", "--help"])
    monkeypatch.setattr(cli, "_load", lambda name: pytest.fail(f"unexpected import: {name}"))
    getattr(cli, entry)()
    out, err = capsys.readouterr()
    assert registration in out
    assert "DATAMIND_URL" in out and "http://localhost:8092" in out
    assert "--version" in out and "--help" in out
    assert not err


def test_load_puts_package_dir_first_so_flat_imports_resolve(tmp_path, monkeypatch):
    pkg = tmp_path / "cosmo_datamind_mcp"
    pkg.mkdir()
    shutil.copy(PKG / "cosmo_datamind_mcp" / "cli.py", pkg / "cli.py")
    (pkg / "flat_helper_xyz.py").write_text("VALUE = 7\n")
    (pkg / "flat_user_xyz.py").write_text("from flat_helper_xyz import VALUE\n")
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("cli_copy", pkg / "cli.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    try:
        assert cli._load("flat_user_xyz").VALUE == 7
        assert sys.path[0] == str(pkg)
        cli._load("flat_user_xyz")
        assert sys.path.count(str(pkg)) == 1
    finally:
        for name in ("flat_user_xyz", "flat_helper_xyz"):
            sys.modules.pop(name, None)


def test_mcp_front_modules_need_only_stdlib():
    text = (PKG / "pyproject.toml").read_text(encoding="utf-8")
    sources = re.findall(r'^"\.\./\.\./([\w.]+)" = "cosmo_datamind_mcp/\1"$', text, re.M)
    assert sorted(set(sources)) == ["mcp_action_server.py", "mcp_build_server.py", "mcp_sample.py", "mcp_transport.py", "runtime_settings.py"]
    local = {Path(s).stem for s in sources}
    for src in set(sources):
        for mod in re.findall(r"^(?:from|import) ([\w.]+)", (ROOT / src).read_text(encoding="utf-8"), re.M):
            top = mod.split(".")[0]
            assert top in local or top in sys.stdlib_module_names or top == "__future__", (src, mod)


def test_server_json_matches_package():
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    pyproject = (PKG / "pyproject.toml").read_text(encoding="utf-8")
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    name = re.search(r'^name = "(.+)"$', pyproject, re.M).group(1)
    version = re.search(r'^version = "(.+)"$', pyproject, re.M).group(1)
    assert server["name"] == "io.github.cosmoplat-opensource/cosmo-datamind"
    assert f"<!-- mcp-name: {server['name']} -->" in readme
    assert len(server["description"]) <= 100
    (package,) = server["packages"]
    assert package["registryType"] == "pypi" and package["identifier"] == name
    assert server["version"] == package["version"] == version
    # initialize 返回的 serverInfo.version 与包版本同源,避免发版后仍报旧版本(#22)
    import mcp_transport
    assert mcp_transport.__version__ == version
    root = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "(.+)"$', root, re.M).group(1) == version     # 仓库版本与发布版本同号
    assert [v["name"] for v in package["environmentVariables"]] == ["DATAMIND_URL", "DATAMIND_MCP_LANG"]
    for script in re.findall(r'^[\w-]+ = "cosmo_datamind_mcp\.cli:(\w+)"$', pyproject, re.M):
        assert hasattr(_load_cli(), script)


def _build_hook(monkeypatch):
    """hatchling 只在打包时可用,这里换成空壳来检查文件清单。"""
    for name in ("hatchling", "hatchling.builders", "hatchling.builders.hooks", "hatchling.builders.hooks.plugin"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, "hatchling.builders.hooks.plugin.interface", SimpleNamespace(BuildHookInterface=object))
    spec = importlib.util.spec_from_file_location("hatch_build_under_test", PKG / "hatch_build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sample_service_ships_only_committed_files_once(monkeypatch):
    hook = _build_hook(monkeypatch)
    listed = ["server.py", "mcp_transport.py", "test_all.py", "tests/unit/x.py", "workdir/demo_ir.json", "scripts/a.py",
              "examples/demo_metrics.db", "examples/other.db", "README.md", ""]
    monkeypatch.setattr(hook.subprocess, "run", lambda cmd, **kw: SimpleNamespace(stdout="\0".join(listed).encode()) if cmd[:2] == ["git", "ls-files"] else None)
    assert list(hook.files()) == ["server.py", "mcp_transport.py", "workdir/demo_ir.json", "examples/demo_metrics.db"]
    build = hook.SampleService()
    build.build_config = SimpleNamespace(target_config={"force-include": {"../../mcp_transport.py": "x"}})
    data = {"force_include": {}}
    build.initialize("standard", data)
    placed = {k.replace(str(ROOT) + "/", "") for k in data["force_include"]}
    assert placed == {"server.py", "workdir/demo_ir.json", "examples/demo_metrics.db"}
    assert all(v.startswith("cosmo_datamind_mcp/sample_service/") for v in data["force_include"].values())
