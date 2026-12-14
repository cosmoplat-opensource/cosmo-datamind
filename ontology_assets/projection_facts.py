"""固定版本的显式断言。图谱和版本详情共用同一统计范围。"""

from rdflib import BNode, OWL, RDF, RDFS, URIRef, XSD

_VOCABULARY = tuple(map(str, (RDF, RDFS, OWL, XSD)))


def memberships(graph):
    """按命名个体收集显式类断言，允许同一 IRI 另有类或属性声明。"""
    result = {}
    for subject, kind in graph.subject_objects(RDF.type):
        if not isinstance(subject, URIRef):
            continue
        if kind == OWL.NamedIndividual:
            result.setdefault(subject, set())
        elif (isinstance(kind, BNode) or kind in (OWL.Thing, OWL.Nothing, RDFS.Resource)
              or (isinstance(kind, URIRef) and not str(kind).startswith(_VOCABULARY))):
            result.setdefault(subject, set()).add(kind)
    return result


def object_predicates(graph):
    """兼容旧文件未声明的局部业务谓词，排除注释、数据属性和保留词汇。"""
    excluded = set(graph.subjects(RDF.type, OWL.AnnotationProperty))
    excluded.update(graph.subjects(RDF.type, OWL.DatatypeProperty))
    return {p for p in set(graph.predicates()) if p not in excluded and not str(p).startswith(_VOCABULARY)}
