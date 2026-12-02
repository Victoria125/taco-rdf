# ruff: noqa: E501
"""Write how each of TACO's nutrients is connected to CDNO, ChEBI and NEVO, as an SSSOM mapping set.

In the NICE-Food export a value's connection to CDNO is an rdf:type, and its connection to NEVO is NEVO's
nutrient code, reused. Neither says how close the connection is. TACO-RDF's own records do: the alignment file
gives each nutrient's link to CDNO and ChEBI a SKOS mapping predicate and a note, and
analysis/data/nutrient_definitions.csv says how each shared code's definition compares with NEVO's. This
script writes those connections as one mapping set, kept apart from the data, in SSSOM, the OBO Foundry's
standard for mappings (https://mapping-commons.github.io/sssom/):

- build/connection_types/taco_nutrient_mappings.sssom.tsv, the TSV form;
- build/connection_types/taco_nutrient_mappings.ttl, the RDF form. Each mapping is an owl:Axiom
  (owl:annotatedSource, owl:annotatedProperty, owl:annotatedTarget): the mapping predicate is named, not
  asserted, so loading the set next to the data adds no skos:*Match triple between the data's nodes;
- analysis/connection_types.md, which reports what the set adds, read with SPARQL from the set and the export.

The export and the native graph do not change. This is a proposal for the group, not a decision.

    $env:PYTHONPATH = "src"; python scripts/connection_types.py
"""

from __future__ import annotations

import csv
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from rdflib import BNode, Graph, Literal, URIRef

from taco_rdf.graph import load_alignments, nutrient_iri
from taco_rdf.metadata import DATA_LICENSE
from taco_rdf.namespaces import (
    ALIGNMENTS_CSV,
    BASE,
    BUILD_DIR,
    DCTERMS,
    FIO,
    NEVONUT,
    OBO,
    OWL,
    RDF,
    RDFS,
    ROOT,
    SEMAPV,
    SKOS,
    SSSOM,
)
from taco_rdf.nice_food import AVAILABLE_CARBOHYDRATE
from taco_rdf.nutrients import BY_KEY

OUT_DIR = BUILD_DIR / "connection_types"
TSV = OUT_DIR / "taco_nutrient_mappings.sssom.tsv"
TTL = OUT_DIR / "taco_nutrient_mappings.ttl"
REPORT = ROOT / "analysis" / "connection_types.md"
DEFINITIONS = ROOT / "analysis" / "data" / "nutrient_definitions.csv"
EXPORT = ROOT / "docs" / "taco-in-nice-food" / "files" / "knowledge-graph" / "taco_nice_food.ttl"
MAPPING_SET = URIRef(BASE + "mappings/nutrients")
CDNO = str(OBO) + "CDNO_"
CHEBI = str(OBO) + "CHEBI_"
CURIES = {"taconut": str(nutrient_iri("")), "CDNO": CDNO, "CHEBI": CHEBI, "nevonut": str(NEVONUT),
          "skos": str(SKOS), "semapv": str(SEMAPV)}
COLUMNS = ["subject_id", "subject_label", "predicate_id", "object_id", "object_label", "mapping_justification",
           "comment"]
PREDICATES = ("exactMatch", "closeMatch", "broadMatch", "narrowMatch", "relatedMatch")

# The export derives available carbohydrate (TACO's carbohydrate minus its dietary fibre), writes it under
# NEVO's CHO and types it with CDNO's available carbohydrate; TACO has no column for it.
DERIVED = "available_carbohydrate"
DERIVED_LABEL = "Available carbohydrate, by difference (TACO's carbohydrate minus its dietary fibre)"

# How a shared code's verdict (scripts/nutrient_definitions.py) becomes the kind of connection to NEVO's code,
# and the justification SSSOM asks for. The same quantity is exact, in whatever unit it is written and wherever
# NICE-Food files NEVO's values; a quantity calculated another way, or whose method is still to be confirmed
# with NEVO, is close. A verdict from comparing the two tables' values is instance-based matching; one from
# their printed definitions, manual curation.
NEVO_RULE = {
    "same quantity, checked with data": ("exactMatch", "InstanceBasedMatching"),
    "same quantity by definition": ("exactMatch", "ManualMappingCuration"),
    "same quantity in another unit": ("exactMatch", "ManualMappingCuration"),
    "NEVO's values are under another code": ("exactMatch", "ManualMappingCuration"),
    "calculated another way": ("closeMatch", "ManualMappingCuration"),
    "to confirm with NEVO's method": ("closeMatch", "ManualMappingCuration"),
}


@dataclass(frozen=True)
class Mapping:
    subject: str
    subject_label: str
    predicate: str
    object: str
    object_label: str
    justification: str
    comment: str


def label(key: str) -> str:
    return DERIVED_LABEL if key == DERIVED else BY_KEY[key].label_en


def read_definitions(path: Path = DEFINITIONS) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def mappings(alignments_csv: Path = ALIGNMENTS_CSV, definitions: Path = DEFINITIONS) -> list[Mapping]:
    """Every connection of a TACO nutrient: to CDNO and ChEBI as curated, to NEVO's code by the verdict."""
    out = []
    for a in load_alignments(alignments_csv):
        if a.source_type != "nutrient":
            continue
        if a.predicate not in PREDICATES:
            raise ValueError(f"nutrient {a.source_key}: unknown predicate {a.predicate}")
        out.append(Mapping(str(nutrient_iri(a.source_key)), label(a.source_key), a.predicate, a.target_iri,
                           a.target_label, "ManualMappingCuration", a.note))
    out.append(Mapping(str(nutrient_iri(DERIVED)), DERIVED_LABEL, "closeMatch", str(AVAILABLE_CARBOHYDRATE),
                       "concentration of available carbohydrate in material entity", "ManualMappingCuration",
                       "derived in the NICE-Food export, which types its values with this class; TACO's "
                       "carbohydrate is by difference and NEVO's available carbohydrate is analysed"))
    for r in read_definitions(definitions):
        predicate, justification = NEVO_RULE[r["verdict"]]
        test = f"; data test: {r['test']}" if r["test"] else ""
        out.append(Mapping(str(nutrient_iri(r["taco_nutrient"])), label(r["taco_nutrient"]), predicate,
                           str(NEVONUT[r["nevo_code"]]), "", justification,
                           f"{r['verdict']}{test}; TACO {r['taco_unit']}, NEVO {r['nevo_unit'] or 'none'}"))
    return out


def curie(iri: str) -> str:
    for prefix, ns in sorted(CURIES.items(), key=lambda kv: -len(kv[1])):
        if iri.startswith(ns):
            return f"{prefix}:{iri[len(ns):]}"
    raise ValueError(f"no prefix for {iri}")


def expand(text: str) -> str:
    prefix, local = text.split(":", 1)
    return CURIES[prefix] + local


TITLE = "TACO-RDF nutrient mappings to CDNO, ChEBI and NEVO (proposal)"
DESCRIPTION = ("How each TACO nutrient is connected to a CDNO class, a ChEBI entity and NEVO's nutrient code. "
               "Kept apart from the data graph, which types values with CDNO classes as NICE-Food does.")


def write_tsv(rows: list[Mapping], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["#curie_map:", *(f"#  {p}: {ns}" for p, ns in sorted(CURIES.items())),
             f"#mapping_set_id: {MAPPING_SET}", f"#mapping_set_title: {TITLE}",
             f"#mapping_set_description: {DESCRIPTION}", f"#license: {DATA_LICENSE}"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(lines) + "\n")
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(COLUMNS)
        for m in rows:
            w.writerow([curie(m.subject), m.subject_label, f"skos:{m.predicate}", curie(m.object), m.object_label,
                        f"semapv:{m.justification}", m.comment])


def read_tsv(path: Path) -> list[Mapping]:
    with path.open(encoding="utf-8", newline="") as fh:
        body = [line for line in fh if not line.startswith("#")]
    rows = list(csv.DictReader(body, delimiter="\t"))
    return [Mapping(expand(r["subject_id"]), r["subject_label"], r["predicate_id"].split(":", 1)[1],
                    expand(r["object_id"]), r["object_label"], r["mapping_justification"].split(":", 1)[1],
                    r["comment"]) for r in rows]


def to_rdf(rows: list[Mapping]) -> Graph:
    g = Graph()
    for prefix, ns in (("sssom", SSSOM), ("semapv", SEMAPV), ("skos", SKOS), ("owl", OWL), ("obo", OBO),
                       ("nevonut", NEVONUT), ("taconut", CURIES["taconut"]), ("dcterms", DCTERMS)):
        g.bind(prefix, ns)
    g.add((MAPPING_SET, RDF.type, SSSOM.MappingSet))
    g.add((MAPPING_SET, DCTERMS.title, Literal(TITLE)))
    g.add((MAPPING_SET, DCTERMS.description, Literal(DESCRIPTION)))
    g.add((MAPPING_SET, DCTERMS.license, URIRef(DATA_LICENSE)))
    for m in rows:
        node = BNode()
        g.add((MAPPING_SET, SSSOM.mappings, node))
        g.add((node, RDF.type, OWL.Axiom))
        g.add((node, OWL.annotatedSource, URIRef(m.subject)))
        g.add((node, OWL.annotatedProperty, SKOS[m.predicate]))
        g.add((node, OWL.annotatedTarget, URIRef(m.object)))
        g.add((node, SSSOM.mapping_justification, SEMAPV[m.justification]))
        g.add((node, SSSOM.subject_label, Literal(m.subject_label)))
        if m.object_label:
            g.add((node, SSSOM.object_label, Literal(m.object_label)))
        if m.comment:
            g.add((node, RDFS.comment, Literal(m.comment)))
    return g


PREFIXES = f"""PREFIX fio: <{FIO}>
PREFIX owl: <{OWL}>
PREFIX skos: <{SKOS}>
"""
# A value's TACO nutrient: the nutrient itself where the export keeps TACO's IRI, else the TACO nutrient whose
# connection to NEVO has the value's NEVO code as target.
NUTRIENT_OF_VALUE = """
  { ?v fio:hasNutrient ?t . FILTER NOT EXISTS { ?any owl:annotatedTarget ?t } }
  UNION
  { ?v fio:hasNutrient ?code . ?toNevo owl:annotatedSource ?t ; owl:annotatedTarget ?code . }"""
QUERIES = {
    # The kind of connection behind each CDNO type in the export.
    "kind behind each CDNO type": PREFIXES + f"""
SELECT ?kind (COUNT(DISTINCT ?v) AS ?values) (COUNT(DISTINCT ?t) AS ?nutrients) WHERE {{
  ?v a fio:NutritionalValue , ?c . FILTER STRSTARTS(STR(?c), "{CDNO}"){NUTRIENT_OF_VALUE}
  ?m owl:annotatedSource ?t ; owl:annotatedProperty ?kind ; owl:annotatedTarget ?c .
}} GROUP BY ?kind ORDER BY ?kind""",
    # Values whose nutrient has only a related CDNO class, and so no CDNO type in the export.
    "related only, so untyped": PREFIXES + f"""
SELECT ?t ?c (COUNT(DISTINCT ?v) AS ?values) WHERE {{
  ?m owl:annotatedSource ?t ; owl:annotatedProperty skos:relatedMatch ; owl:annotatedTarget ?c .
  FILTER STRSTARTS(STR(?c), "{CDNO}")
  FILTER NOT EXISTS {{ ?close owl:annotatedSource ?t ; owl:annotatedTarget ?c2 ;
                       owl:annotatedProperty ?p . FILTER (?p IN (skos:exactMatch, skos:closeMatch))
                       FILTER STRSTARTS(STR(?c2), "{CDNO}") }}
  ?v a fio:NutritionalValue .{NUTRIENT_OF_VALUE}
}} GROUP BY ?t ?c ORDER BY ?t""",
    # TACO foods with a protein value typed with CDNO's protein class, counting any connection or only exact.
    "protein foods, any or exact": PREFIXES + f"""
SELECT (COUNT(DISTINCT ?food) AS ?any) (COUNT(DISTINCT ?exactFood) AS ?exact) WHERE {{
  ?food fio:hasNutritionalValue ?v . ?v a <{OBO.CDNO_0200040}> .{NUTRIENT_OF_VALUE}
  ?m owl:annotatedSource ?t ; owl:annotatedProperty ?kind ; owl:annotatedTarget <{OBO.CDNO_0200040}> .
  BIND (IF(?kind = skos:exactMatch, ?food, ?unbound) AS ?exactFood)
}}""",
    # TACO's nutrients connected to NEVO's codes, by kind.
    "connections to NEVO codes by kind": PREFIXES + f"""
SELECT ?kind (COUNT(*) AS ?codes) WHERE {{
  ?m owl:annotatedProperty ?kind ; owl:annotatedTarget ?code . FILTER STRSTARTS(STR(?code), "{NEVONUT}")
}} GROUP BY ?kind ORDER BY ?kind""",
}


def answers(graph: Graph) -> dict[str, list[tuple[str, ...]]]:
    """Each query's rows, as strings, read from a graph holding the export and the mapping set."""
    return {name: [tuple("" if x is None else str(x) for x in row) for row in graph.query(q)]
            for name, q in QUERIES.items()}


def short(iri: str) -> str:
    try:
        return curie(iri)
    except ValueError:
        return iri


def target(iri: str) -> str:
    return "CDNO" if iri.startswith(CDNO) else "ChEBI" if iri.startswith(CHEBI) else "NEVO"


def report(rows: list[Mapping], found: dict[str, list[tuple[str, ...]]]) -> str:
    by = Counter((target(m.object), m.predicate) for m in rows)
    targets = ("CDNO", "ChEBI", "NEVO")
    table = "\n".join(f"| {p} | " + " | ".join(str(by[(t, p)]) for t in targets) + " |" for p in PREDICATES)
    kind = "\n".join(f"| {short(k)} | {v} | {n} |" for k, v, n in found["kind behind each CDNO type"])
    related = "\n".join(f"| {short(t)} | {short(c)} | {v} |" for t, c, v in found["related only, so untyped"])
    any_, exact = found["protein foods, any or exact"][0]
    nevo = ", ".join(f"{short(k)} {n}" for k, n in found["connections to NEVO codes by kind"])
    return f"""# The kind of each connection: TACO's nutrients to CDNO, ChEBI and NEVO

Generated by `scripts/connection_types.py`; checked by `verification/connection_types_check.py`. A proposal for
the group: nothing in the export or the native graph changes.

## What the export shows and what it does not

In the NICE-Food export, a value is connected to CDNO by `rdf:type`, and to NEVO by reusing NEVO's nutrient code
(`fio:hasNutrient nevonut:PROT`). Both read as "the same thing". TACO-RDF's records say more: each nutrient's
link to CDNO and ChEBI has a SKOS mapping predicate and a note (`data/alignment/alignments.csv`), and each code
shared with NEVO has a verdict (`analysis/nutrient_definitions.md`). The export keeps none of this: a close
link becomes an `rdf:type`, and a related one is dropped.

The mapping set in `build/connection_types/` writes all {len(rows)} connections in SSSOM, the OBO Foundry's
standard for mappings, in TSV and in RDF. In RDF each mapping is an `owl:Axiom` that names its predicate
(`owl:annotatedProperty skos:closeMatch`) instead of asserting it, so loading the set next to the data adds no
SKOS link between data nodes; foods keep only their FoodOn `rdf:type`.

| Kind | to CDNO | to ChEBI | to NEVO's code |
| --- | --- | --- | --- |
{table}

None of TACO's connections to CDNO is exact. The connections to NEVO's codes follow the verdicts: {nevo}.

## What a query can see with the set loaded

The kind of connection behind each CDNO type in the export:

| Kind | Values | Nutrients |
| --- | --- | --- |
{kind}

Values whose nutrient has only a related CDNO class, and therefore no CDNO type in the export:

| TACO nutrient | Related CDNO class | Values |
| --- | --- | --- |
{related}

Choosing the strictness: {any_} TACO foods have a protein value typed with CDNO's protein class; {exact} of them
if only exact connections count. A query can now make that choice; with the export alone it cannot.
"""


def main() -> int:
    rows = mappings()
    write_tsv(rows, TSV)
    g = to_rdf(rows)
    g.serialize(TTL, format="turtle")
    data = Graph().parse(EXPORT, format="turtle")
    REPORT.write_text(report(rows, answers(data + g)), encoding="utf-8", newline="\n")
    print(f"{len(rows)} mappings: {TSV.relative_to(ROOT)}, {TTL.relative_to(ROOT)}; {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
