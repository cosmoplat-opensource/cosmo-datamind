#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 SHACL 约束检查导出的本体,以及 RDF 处理共用的限时锁(DR-259)。"""


from ontology_turtle import _IOF_SHACL, _ir_to_turtle
from srv_state import _ReadProblem
from contextlib import contextmanager
from srv_context import _RDF_LOCK

RDF_LOCK_SECONDS = 20             # 等 RDF 锁的上限:等不到就报「正忙」,不让请求线程无限期挂住


@contextmanager
def _rdf_lock():
    """限时获取 RDF 锁。原先无限期等待:一旦持锁方卡住,后面每个请求都各占一个工作线程干等。"""
    if not _RDF_LOCK.acquire(timeout=RDF_LOCK_SECONDS):
        raise _ReadProblem("图谱服务正忙，请稍后重试", 503)
    try:
        yield
    finally:
        _RDF_LOCK.release()


def _shacl_report(key, ir):
    """导出的 Turtle 能否被解析、是否符合 IOF 风格的形状约束(每个类有标签,非原始类有定义)。
    此前这项校验只在「锻造」接口里执行;该接口去掉后改由覆盖率接口按需给出(DR-109)。"""
    try:
        import rdflib
        g = rdflib.Graph(); g.parse(data=_ir_to_turtle(key, ir), format="turtle")
    except ImportError:
        return {"status": "unavailable", "detail": "未安装 rdflib"}
    except Exception:
        return {"status": "error", "detail": "无法解析导出的 Turtle，请检查图谱结构。"}
    return _validate_shacl(g)


def _validate_shacl(g):
    try:
        import pyshacl
        import rdflib
        sg = rdflib.Graph(); sg.parse(data=_IOF_SHACL, format="turtle")
        from rdflib.namespace import OWL, RDF, SH
        # 只校验本体自身声明的业务类，上层词表声明不计入分母。
        targets = {c for c in g.subjects(RDF.type, OWL.Class)
                   if str(c).startswith("http://datamind.local/ont")}
        if not targets:
            return {"status":"uncovered", "targets":0, "triples":len(g), "detail":"没有可检查的本地类"}
        for target in targets:
            sg.add((rdflib.URIRef("http://datamind.local/ont#ClassShape"), SH.targetNode, target))
        with _rdf_lock():   # pyshacl 内部跑 SPARQL,与进程内其他 RDF 操作共用同一把锁(pyparsing 非线程安全)
            conforms, report, _ = pyshacl.validate(g, shacl_graph=sg, inference="none")
    except ImportError:
        return {"status": "unavailable", "detail": "未安装 pyshacl", "triples": len(g)}
    except _ReadProblem:
        raise                       # 锁等不到:按「服务正忙」上报,不混同于约束定义有误
    except Exception:
        return {"status": "error", "detail": "SHACL 校验失败，请检查约束定义。", "triples": len(g)}
    fields = {"focus": SH.focusNode, "path": SH.resultPath, "severity": SH.resultSeverity,
              "component": SH.sourceConstraintComponent, "message": SH.resultMessage}
    results = [{k: str(report.value(node, prop) or "") for k, prop in fields.items()}
               for node in report.subjects(RDF.type, SH.ValidationResult)]
    results.sort(key=lambda row: (row["focus"], row["path"], row["component"]))
    return {"status": "conforms" if conforms else "violations", "violations": len(results),
            "targets": len(targets), "results": results, "triples": len(g)}
