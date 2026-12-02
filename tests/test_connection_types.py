"""The SSSOM mapping set of TACO's nutrient connections (scripts/connection_types.py).

The rule gives every verdict a kind; the set's links that type values are those the export types them with;
the real set comes back unchanged from its TSV and RDF forms, which name SKOS predicates without asserting
them.
Property tests over any mappings, with Hypothesis, are in verification/test_connection_types_properties.py.
"""

from __future__ import annotations

import importlib.util
import sys
from collections import Counter

from rdflib import BNode, Graph

from taco_rdf import graph as graphmod
from taco_rdf.namespaces import ROOT

spec = importlib.util.spec_from_file_location("connection_types", ROOT / "scripts" / "connection_types.py")
assert spec is not None and spec.loader is not None
ct = importlib.util.module_from_spec(spec)
sys.modules["connection_types"] = ct
spec.loader.exec_module(ct)

CDNO = "http://purl.obolibrary.org/obo/CDNO_"
SKOS_MATCH = {f"http://www.w3.org/2004/02/skos/core#{p}" for p in ct.PREDICATES}


def test_the_rule_gives_every_verdict_a_kind_and_same_quantity_is_exact():
    verdicts = {r["verdict"] for r in ct.read_definitions()}
    assert verdicts <= set(ct.NEVO_RULE)
    for verdict, (predicate, _) in ct.NEVO_RULE.items():
        same = verdict.startswith("same quantity") or "another code" in verdict
        assert (predicate == "exactMatch") == same


def test_the_links_that_type_values_are_those_the_export_uses():
    typing = {(m.subject.rsplit("/", 1)[1], m.object) for m in ct.mappings()
              if m.object.startswith(CDNO) and m.predicate in ("exactMatch", "closeMatch")}
    used = {(k, str(c)) for k, c in graphmod.cdno_measurement_types(graphmod.load_alignments()).items()}
    assert typing == used | {("available_carbohydrate", str(ct.AVAILABLE_CARBOHYDRATE))}


def test_the_real_set_comes_back_from_both_forms_and_asserts_no_skos(tmp_path):
    rows = ct.mappings()
    key = Counter((m.subject, m.predicate, m.object, m.justification, m.comment) for m in rows)
    ct.write_tsv(rows, tmp_path / "set.sssom.tsv")
    back = ct.read_tsv(tmp_path / "set.sssom.tsv")
    assert Counter((m.subject, m.predicate, m.object, m.justification, m.comment) for m in back) == key
    g = Graph().parse(data=ct.to_rdf(rows).serialize(format="turtle"), format="turtle")
    assert len(list(g.objects(ct.MAPPING_SET, None))) >= len(rows)
    assert {s for s in g.subjects() if not isinstance(s, BNode)} == {ct.MAPPING_SET}
    assert not [t for t in g if str(t[1]) in SKOS_MATCH]
