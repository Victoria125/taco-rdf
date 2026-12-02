"""Property tests of the SSSOM mapping set's writers (scripts/connection_types.py), with Hypothesis.

Any list of mappings comes back unchanged from the TSV form and from the RDF form, and the RDF form is about
the mapping set and its mappings only and asserts no SKOS mapping, so loading it next to the data adds no SKOS
link.

    pip install --target <folder> hypothesis;  $env:PYTHONPATH = "src;<folder>"
    python -m pytest verification/test_connection_types_properties.py -q -p no:cacheprovider
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from collections import Counter
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from rdflib import BNode, Graph

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("connection_types", ROOT / "scripts" / "connection_types.py")
assert spec is not None and spec.loader is not None
ct = importlib.util.module_from_spec(spec)
sys.modules["connection_types"] = ct
spec.loader.exec_module(ct)

SKOS_MATCH = {f"http://www.w3.org/2004/02/skos/core#{p}" for p in ct.PREDICATES}
text = st.text(st.characters(blacklist_categories=("Cc", "Cs")), max_size=30)
objects = st.one_of(
    st.integers(0, 9_999_999).map(lambda n: f"http://purl.obolibrary.org/obo/CDNO_{n:07d}"),
    st.integers(0, 999_999).map(lambda n: f"http://purl.obolibrary.org/obo/CHEBI_{n}"),
    st.from_regex(r"[A-Z][A-Z0-9_:]{0,10}", fullmatch=True).map(lambda c: ct.CURIES["nevonut"] + c),
)
mappings = st.lists(st.builds(
    ct.Mapping,
    subject=st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True).map(lambda k: ct.CURIES["taconut"] + k),
    subject_label=text, predicate=st.sampled_from(ct.PREDICATES), object=objects, object_label=text,
    justification=st.sampled_from(("ManualMappingCuration", "InstanceBasedMatching")), comment=text,
), max_size=8)


def everything(rows) -> Counter:
    return Counter((m.subject, m.subject_label, m.predicate, m.object, m.object_label, m.justification,
                    m.comment) for m in rows)


ROWS = """PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX sssom: <https://w3id.org/sssom/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?s ?sl ?p ?o ?ol ?j ?c WHERE {
  ?set sssom:mappings ?m . ?m owl:annotatedSource ?s ; owl:annotatedProperty ?p ; owl:annotatedTarget ?o ;
     sssom:mapping_justification ?j ; sssom:subject_label ?sl .
  OPTIONAL { ?m sssom:object_label ?ol } OPTIONAL { ?m rdfs:comment ?c }
}"""


def from_rdf(g: Graph) -> Counter:
    return Counter((str(s), str(sl), str(p).rsplit("#", 1)[1], str(o), "" if ol is None else str(ol),
                    str(j).rsplit("/", 1)[1], "" if c is None else str(c))
                   for s, sl, p, o, ol, j, c in g.query(ROWS))


@settings(max_examples=60, deadline=None)
@given(mappings)
def test_any_mappings_come_back_from_the_tsv(rows):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "set.sssom.tsv"
        ct.write_tsv(rows, path)
        assert everything(ct.read_tsv(path)) == everything(rows)


@settings(max_examples=60, deadline=None)
@given(mappings)
def test_any_mappings_come_back_from_the_rdf(rows):
    g = Graph().parse(data=ct.to_rdf(rows).serialize(format="turtle"), format="turtle")
    assert from_rdf(g) == everything(rows)


@settings(max_examples=60, deadline=None)
@given(mappings)
def test_the_rdf_is_about_the_set_only_and_asserts_no_skos_mapping(rows):
    g = ct.to_rdf(rows)
    assert {s for s in g.subjects() if not isinstance(s, BNode)} <= {ct.MAPPING_SET}
    assert not [t for t in g if str(t[1]) in SKOS_MATCH]
