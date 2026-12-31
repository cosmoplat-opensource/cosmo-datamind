"""替换拆分后分布在多个模块里的同一个名字(DR-259)。"""
import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def holders(name):
    """主应用和 srv_*、bp_* 里定义或导入了这个名字的模块。"""
    importlib.import_module("server")
    found = [m for key, m in list(sys.modules.items())
             if (key == "server" or key.startswith(("srv_", "bp_"))) and hasattr(m, name)
             and Path(getattr(m, "__file__", "") or "").parent == ROOT]
    assert found, f"没有模块定义 {name}"
    return found


def patch_everywhere(monkeypatch, name, value):
    """把各模块里的同一个名字一起换掉;只换其中一处时,其余模块仍用旧的。"""
    for module in holders(name):
        monkeypatch.setattr(module, name, value)
