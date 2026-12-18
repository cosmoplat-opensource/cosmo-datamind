# -*- coding: utf-8 -*-
"""核对随仓图谱的已验证关系依据和示例说明中的数量。"""
import glob
import json
import os
import re

import build_quality

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _shipped():
    return sorted(glob.glob(os.path.join(ROOT, "workdir", "built_*.json")))


def test_every_shipped_graph_has_evidence_behind_its_verified_relations():
    assert len(_shipped()) >= 5   # 2026-12 清掉开发期的验证本体与重复构建后保留 7 份
    bad = {}
    for path in _shipped():
        with open(path, encoding="utf-8") as f:
            ir = json.load(f)
        issues = build_quality.audit_verified_evidence(ir)["issues"]
        if issues:
            bad[os.path.basename(path)] = len(issues)
    assert bad == {}


def test_the_demo_readme_lists_only_graphs_that_exist():
    with open(os.path.join(ROOT, "examples", "README-demo.md"), encoding="utf-8") as file:
        text = file.read()
    listed = re.findall(r"^\| `(built_\w+\.json)` \| (\d+) \| (\d+) \|$", text, re.M)
    have = {os.path.basename(p): p for p in _shipped()}
    names = {name for name, _, _ in listed}
    assert names and len(names) == len(listed)
    assert set(re.findall(r"`(built_\w+\.json)`", text)) == names
    assert names <= have.keys(), names - have.keys()
    assert f"{len(names)} 份构建结果" in text
    for name, objects, relations in listed:
        with open(have[name], encoding="utf-8") as file:
            ir = json.load(file)
        assert len(ir["objects"]) == int(objects), name
        assert len(ir.get("relations", ir.get("links", []))) == int(relations), name
