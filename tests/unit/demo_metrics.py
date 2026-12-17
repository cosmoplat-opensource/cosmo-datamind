"""示例本体里登记的明细口径指标(workdir/demo_ir.json)。问数口径核对只认本体登记,测试从同一份数据取。"""
import json
from pathlib import Path

import qa_measure

_IR = json.loads((Path(__file__).parents[2] / "workdir" / "demo_ir.json").read_text(encoding="utf-8"))
DETAIL_METRICS = [m for m in _IR["metric_layers"]["atomic"] if str(m.get("id", "")).startswith("示例.detail.")]
_LAYERS = {"metric_layers": {"atomic": DETAIL_METRICS}}


def _only(metric_id):
    m = next(m for m in DETAIL_METRICS if m["id"] == metric_id)
    return qa_measure.source(m["name"], {"metric_layers": {"atomic": [m]}})


SALES = _only("示例.detail.sales")
OUTPUT = _only("示例.detail.output")
SAMPLE_OUTPUT = _only("示例.detail.output_sampled")


def with_metrics(ir):
    """给测试本体加上示例库的明细口径指标。"""
    return {**ir, "metric_layers": {**(ir.get("metric_layers") or {}),
                                    "atomic": [*((ir.get("metric_layers") or {}).get("atomic") or []), *DETAIL_METRICS]}}
