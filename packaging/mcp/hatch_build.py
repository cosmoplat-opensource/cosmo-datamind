"""构建 wheel 时附带示例服务(DR-223)。

文件清单取自 git:工作目录里可能有本机的连接凭据、上传文件和日志,按目录整个复制会把它们一起发布出去。
"""
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

ROOT = Path(__file__).resolve().parents[2]
DIRS = ("application_contracts", "ath_adapter", "domain_runs", "domains", "ontology", "ontology_assets", "skills_seed", "workdir")
SKIP = {"test_all.py", "test_ui.py", "test_ui_ops.py", "wsgi.py", "gunicorn.conf.py"}

EXTRA = {"examples/demo_metrics.db", "examples/sample_en.json", "specs/models/valid_rows_rules.json"}


def files():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout.decode().split("\0")
    for name in filter(None, listed):
        top, _, rest = name.partition("/")
        if (not rest and name.endswith(".py") and name not in SKIP) or (rest and top in DIRS) or name in EXTRA:
            yield name


class SampleService(BuildHookInterface):
    def initialize(self, version, build_data):
        # 已经放在包目录里的 MCP 模块不重复收录:同一个源文件只能有一个位置,示例服务也从包目录导入它们
        placed = {Path(src).name for src in self.build_config.target_config.get("force-include", {})}
        for name in files():
            if name in placed:
                continue
            build_data["force_include"][str(ROOT / name)] = f"cosmo_datamind_mcp/sample_service/{name}"
