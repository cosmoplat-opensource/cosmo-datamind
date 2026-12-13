"""Relationship proposals combine explicit references, field labels and measured overlap."""

import pytest
import key_links as links


@pytest.fixture
def propose():
    schema = {
        "shipments": ["id", "hub_code", "parent_id", "ship_date"],
        "stations": ["id", "ref"],
        "calendar": ["day_date"],
        "events": ["object_id", "object_type"],
        "boxes": ["id"],
        "routes": ["route_id"],
    }
    tables = {t: [(c, "TEXT") for c in cols] for t, cols in schema.items()}
    objects = [{"name": t, "table": t} for t in tables]

    def find(**kw):
        result = links.propose(tables, objects, list(tables), **kw)
        return {(p["child_table"], p["child_key"], p["parent_table"]): p["parent_key"] for p in result}

    return find


def test_explicit_reference_honors_overlap_and_ignores_unbound_targets(propose):
    pair = ("shipments", "hub_code", "stations")
    evidence = [pair, pair, ("shipments", "hub_code", "gone"), ("shipments", "hub_code", "shipments")]
    assert propose(explicit=evidence)[pair] == "id"
    for score in (None, 0.0):
        assert pair not in propose(explicit=evidence, probe=lambda *args, value=score: value)
    assert not links.propose({}, [], [])


def test_comment_reference_and_hierarchy_require_support(propose):
    def find(value):
        return propose(
            probe=lambda *a: value, labels={"stations": "站点"}, col_labels={("shipments", "hub_code"): "所属站点编码"}
        )

    pair = ("shipments", "hub_code", "stations")
    good = find(100)
    assert good[pair] == "id"
    assert ("shipments", "parent_id", "shipments") in good
    assert pair not in find(0) and ("shipments", "parent_id", "shipments") not in find(0)


def test_compound_keys_and_empty_names_are_not_single_id_references():
    assert not links.identifier_reference("id,a", "items", "id,a")
    assert links.binding_score("", "orders") == 0
    assert not links._refers("", "orders", "id")
    assert links._singular("branches") == "branch"


def test_measured_overlap_breaks_ties_and_generic_discriminators_are_excluded():
    def refs(parents, overlap):
        tables = {name: [("station_id", "INT")] for name in parents}
        tables.update(
            events=[("object_id", "INT"), ("object_type", "TEXT"), ("station_id", "INT")],
            equipment_type=[("type_id", "INT")],
        )
        objects = [{"name": t, "table": t} for t in tables]

        def probe(ct, cc, pt, pc):
            return overlap if pt == parents[0] else 10

        return {
            (p["child_key"], p["parent_table"])
            for p in links.propose(tables, objects, tables, probe=probe)
            if p["child_table"] == "events"
        }

    assert refs(["dim_station", "ods_station"], 92) == {("station_id", "dim_station"), ("object_id", "dim_station")}
    assert refs(["station"], None) == {("station_id", "station")}
    assert not refs(["station"], 10)
