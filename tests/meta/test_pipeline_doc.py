# -*- coding: utf-8 -*-
"""核对深度问数流程说明引用的源码文件、符号和执行前检查项。"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "pipelines" / "deep_qa.yaml"

# 锚点里出现的自由文字(中文说明、注释语)不参与符号校验
_SYMBOL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _anchors():
    text = DOC.read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r'^\s*code:\s*"?([^"\n]+)"?\s*$', text, re.M):
        out.append(m.group(1).strip())
    return out


def test_doc_exists_and_has_anchors():
    assert DOC.exists(), "链路说明文档缺失"
    assert len(_anchors()) >= 10, "锚点过少,文档可能被截断"


def test_every_code_anchor_resolves():
    """`file.py:symbol` 形式的锚点:文件须存在,符号须仍在该文件里。"""
    missing = []
    for a in _anchors():
        if ":" not in a:
            continue
        fname, _, rest = a.partition(":")
        fname = fname.strip()
        if not fname.endswith(".py"):
            continue
        f = ROOT / fname
        if not f.exists():
            missing.append(f"文件不存在: {a}")
            continue
        src = f.read_text(encoding="utf-8", errors="replace")
        for sym in re.split(r"[\s/+()]+", rest):
            sym = sym.strip().strip(",'\"")
            if not sym or not _SYMBOL.match(sym) or len(sym) < 4:
                continue
            base = sym.split(".")[-1]
            if base not in src:
                missing.append(f"符号已不在 {fname}: {sym}(锚点 {a})")
    assert not missing, "链路文档与源码漂移:\n  " + "\n  ".join(missing)


def test_gates_documented():
    """流程说明应列出四类执行前检查。"""
    text = DOC.read_text(encoding="utf-8")
    for kw in ("只读", "本体约束拦截", "业务依据与字段质量", "查询对象核对"):
        assert kw in text, f"问数流程说明缺少「{kw}」"
