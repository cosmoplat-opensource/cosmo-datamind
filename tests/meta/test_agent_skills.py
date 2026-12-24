# -*- coding: utf-8 -*-
"""DR-213:给使用方智能体的 skills 与接入文档,提到的东西都要真实存在。

skill 和文档是写给模型看的提示词。工具改名、接口挪位置、环境变量废弃之后,它们不会报错,
只会让智能体去调一个不存在的东西。这里把文本里提到的工具名、接口、环境变量、命令、文件和链接
逐一和代码核对,并检查每个 skill 的契约与评测题的形状。
"""
import json
import re
import subprocess
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

import pytest
import yaml

import mcp_action_server as A
import mcp_build_server as B

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted(p for p in (ROOT / "skills").iterdir() if p.is_dir())
NAMES = {p.name for p in SKILLS}
TOOLS_ACTION = [t["name"] for t in A.TOOLS]
TOOLS_BUILD = [t["name"] for t in B.TOOLS]
TOOLS = set(TOOLS_ACTION) | set(TOOLS_BUILD)
# 形似工具名但不是工具的词:动作结论的 next 代码(DR-211)和契约里的流程名
NOT_TOOLS = set(A._NEXT_ZH) | {w for s in SKILLS for w in yaml.safe_load((s / "contract.yaml").read_text(encoding="utf-8"))["workflows"]}

# 写给智能体看的文本:skills/README.md(索引)和每个 skill 的全部文件。
# 根目录的 AGENTS.md 留给维护者本地使用(.gitignore),给使用方的索引放在 skills/README.md。
AGENT_TEXTS = [ROOT / "skills/README.md"] + [f for s in SKILLS for f in sorted(s.iterdir()) if f.is_file()]
# 列出工具的接入文档:只看反引号里的内容
DOCS = [ROOT / p for p in ("README.md", "README.en.md", "packaging/mcp/README.md",
                           "docs/guides/mcp-claude-code.md", "docs/guides/mcp-claude-code.en.md",
                           "docs/guides/agent-studio.md", "docs/guides/agent-studio.en.md",
                           "docs/guides/mcp-clients.md", "docs/guides/mcp-clients.en.md")]

_TOOL_LIKE = re.compile(r"\b(?:check|list|get|search|describe|query|invoke|start|wait|review)_[a-z][a-z_]*[a-z]\b")
_TICKED = re.compile(r"`([^`\n]+)`")


def _text(path):
    return path.read_text(encoding="utf-8")


def _rel(path):
    return str(path.relative_to(ROOT))


def test_there_are_three_consumer_skills_kept_apart_from_build_skills():
    assert NAMES == {"datamind-setup", "datamind-query", "datamind-ontology-build"}
    assert not NAMES & {p.name for p in (ROOT / "skills_seed").iterdir()}


# ── 工具名 ──
def test_every_tool_name_an_agent_text_mentions_exists():
    unknown = {f"{_rel(p)}: {m}" for p in AGENT_TEXTS for m in _TOOL_LIKE.findall(_text(p)) if m not in TOOLS | NOT_TOOLS}
    assert unknown == set()


def test_every_tool_name_the_guides_mention_exists():
    unknown = {f"{_rel(p)}: {m}" for p in DOCS for tick in _TICKED.findall(_text(p))
               for m in _TOOL_LIKE.findall(tick) if m not in TOOLS}
    assert unknown == set()


def _tool_rows(text, markers):
    return [line for line in text.splitlines() if line.startswith("|") and any(k in line.split("|")[1] for k in markers)]


@pytest.mark.parametrize("path", [p for p in DOCS if p.exists()], ids=_rel)
def test_tool_tables_in_the_guides_list_the_servers_completely(path):
    text = _text(path)
    for row in _tool_rows(text, ("mcp_action_server.py", "`cosmo-datamind-mcp`")):
        assert set(_TOOL_LIKE.findall(row)) == set(TOOLS_ACTION), row
    for row in _tool_rows(text, ("mcp_build_server.py", "`cosmo-datamind-build-mcp`")):
        listed = set(_TOOL_LIKE.findall(row))
        # 写了“等 / and more”的行只要求列出的都存在
        partial = "等" in row or "and more" in row
        assert listed <= set(TOOLS_BUILD) if partial else listed == set(TOOLS_BUILD), row


def test_skills_do_not_copy_a_tool_table():
    for s in SKILLS:
        for line in _text(s / "SKILL.md").splitlines():
            assert not (line.startswith("|") and len(set(_TOOL_LIKE.findall(line))) >= 3), f"{s.name}: {line}"


# ── 接口、环境变量、命令、文件、链接 ──
_API = re.compile(r"(?:\b(GET|POST|PUT|PATCH|DELETE)\s+)?(/api/[A-Za-z0-9_/<>{}.\-]+)")


def test_every_api_route_an_agent_text_mentions_exists():
    import server
    adapter = server.app.url_map.bind("localhost")
    missing = []
    for p in AGENT_TEXTS:
        for method, path in _API.findall(_text(p)):
            concrete = re.sub(r"[{<][^}>]+[}>]", "x", path)
            try:
                adapter.match(concrete, method=method or "GET")
            except Exception as e:
                if method or type(e).__name__ != "MethodNotAllowed":
                    missing.append(f"{_rel(p)}: {method} {path}")
    assert missing == []


def _code_texts():
    files = subprocess.run(["git", "ls-files", "*.py", "*.sh", "Dockerfile", "docker-compose.yml"], cwd=ROOT,
                           capture_output=True, text=True, check=True).stdout.split()
    return "\n".join((ROOT / f).read_text(encoding="utf-8", errors="ignore")
                     for f in files if not f.startswith(("tests/", "skills/")) and (ROOT / f).is_file())


def test_every_environment_variable_mentioned_is_read_by_the_code():
    code = _code_texts()
    unknown = {f"{_rel(p)}: {v}" for p in AGENT_TEXTS + DOCS for v in re.findall(r"\bDATAMIND_[A-Z][A-Z_]*[A-Z]\b", _text(p))
               if v not in code}
    assert unknown == set()


def test_mcp_commands_mentioned_are_the_packaged_entry_points():
    meta = tomllib.loads(_text(ROOT / "packaging/mcp/pyproject.toml"))["project"]
    known = set(meta["scripts"]) | {meta["name"]}
    found = {c for p in AGENT_TEXTS for c in re.findall(r"\bcosmo-datamind-[a-z-]*mcp\b", _text(p))}
    assert found and found <= known


_REPO_PATH = re.compile(r"^(?:\./)?[\w.\-/]+\.(?:md|py|sh|json|yaml|toml)$|^[\w\-]+/$")


def test_files_and_commands_mentioned_in_backticks_exist():
    missing = []
    for p in AGENT_TEXTS:
        for tick in _TICKED.findall(_text(p)):
            token = tick.strip()
            name = token.removeprefix("./")
            # 相对仓库根目录或所在目录;索引里泛指的 skill 文件要在每个 skill 目录里都有
            found = (ROOT / name).exists() or (p.parent / name).exists() or all((s / name).exists() for s in SKILLS)
            if _REPO_PATH.match(token) and not found:
                missing.append(f"{_rel(p)}: {token}")
    assert missing == []


def test_relative_links_resolve():
    broken = []
    for p in [x for x in AGENT_TEXTS if x.suffix == ".md"]:
        for target in re.findall(r"\]\(([^)\s]+)\)", _text(p)):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            if not (p.parent / target.split("#")[0]).resolve().exists():
                broken.append(f"{_rel(p)}: {target}")
    assert broken == []


# ── skill 的形状:说明、契约、评测题 ──
def _front(skill):
    text = _text(skill / "SKILL.md")
    assert text.startswith("---\n")
    return yaml.safe_load(text.split("---\n")[1])


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.name)
def test_skill_front_matter_names_itself_and_says_when_not_to_use_it(skill):
    front = _front(skill)
    assert front["name"] == skill.name and front["license"] == "Apache-2.0"
    assert "用于" in front["description"] and "不用于" in front["description"]
    # 不用于的部分要指向负责的另一个 skill
    assert any(other in front["description"] for other in NAMES - {skill.name})


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.name)
def test_contract_names_statuses_gates_refusals_and_real_handoffs(skill):
    c = yaml.safe_load(_text(skill / "contract.yaml"))
    assert c["schema_version"] == 1 and c["skill"] == skill.name
    produced = {w["output"] for w in c["workflows"].values()} | {w["input"] for w in c["workflows"].values()}
    assert set(c["required_fields"]) <= produced and all(c["required_fields"].values())
    for key in ("statuses", "gates", "fail_closed_when"):
        assert c[key] and all(isinstance(x, str) and x for x in c[key]), key
    assert {h["skill"] for h in c["handoffs"]} <= NAMES - {skill.name} and all(h["when"] for h in c["handoffs"])


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.name)
def test_evals_cover_refusals_and_routing_to_other_skills(skill):
    data = json.loads(_text(skill / "evals.json"))
    assert data["skill"] == skill.name
    cases = data["evals"]
    assert len(cases) >= 8 and len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert set(c) == {"id", "prompt", "expected_skill", "expected_output", "assertions"}, c["id"]
        assert c["expected_skill"] in NAMES | {None} and 2 <= len(c["assertions"]) <= 5, c["id"]
    own = [c for c in cases if c["expected_skill"] == skill.name]
    decoys = [c for c in cases if c["expected_skill"] != skill.name]
    assert len(decoys) >= 2 and len(own) >= 6
    # 拒绝类的题:断言里要有“不……”
    assert sum(any(a.startswith("不") for a in c["assertions"]) for c in own) >= 3
