# ruff: noqa: E501, RUF001
"""Check scripts/connection_types.py and the mapping set it writes, in independent ways.

1. SSSOM's own toolkit: sssom-py, installed apart (--sssom), validates the TSV, rejects it with a made-up
   justification, and converts it to RDF; that RDF is isomorphic to the script's.
2. The sources: the mappings are derived here again from the two CSV files, read with the csv module, with the
   rule for NEVO's codes written again; the script, the TSV and the RDF, read back, give exactly these.
3. The export, read with rdflib: a value has a CDNO type exactly when its nutrient (the last part of its IRI)
   has an exact or close link to that class in the set, and a nutrient with only a related link has no typed
   value. The numbers analysis/connection_types.md gives are counted again here without SPARQL.
4. What the export keeps: graph.cdno_measurement_types, which gives the export its CDNO types, gives the types the
   export has; the same types when a close link is made exact; none when it is made related.
5. Apart from the data: the set's triples are about the mapping set and its mappings only, and the queries
   NICE-Food's checks run (nice_food_queries.queries(), on the export with FoodOn's module and NEVO 2023's small
   graph) give the same rows with Jena ARQ with the set loaded and without it.
6. SHACL: verification/sssom_mapping_shapes.ttl accepts the export with the set, with pyshacl and with Jena, and
   rejects a mapping without justification, a mapping predicate that is not SKOS's and a SKOS link in the data.
7. Jena ARQ answers the report's queries with the numbers the report gives (which rdflib computed).
8. Lean 4: verification/lean/ConnectionTypes.lean compiles and its constructors are the code's; a certificate
   with the data (build/verification/ConnectionTypesData.lean) checks the counts, that the export types exactly
   the nutrients with a close or exact CDNO link, and that each link to NEVO follows its verdict; mutants of
   both files are rejected.
9. Mutants: the checks reject a changed rule, a dropped mapping, a SKOS triple in the set and a value whose
   CDNO type is lost.

    $env:PYTHONPATH = "src"; python verification/connection_types_check.py --sssom <path to sssom.exe>
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import importlib.util
import io
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from pyshacl import validate as pyshacl_validate
from rdflib import BNode, Graph, URIRef
from rdflib.compare import graph_diff, isomorphic, to_isomorphic

from taco_rdf import graph as graphmod
from taco_rdf import tools
from taco_rdf.namespaces import ALIGNMENTS_CSV, FIO, FOODON_MODULE_TTL, NEVONUT, OBO, OWL, RDF, SH, SKOS
from taco_rdf.nice_food_queries import queries as nice_food_queries

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verification"))
import taco_typing_state as state  # noqa: E402


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up there
    spec.loader.exec_module(module)
    return module


ct = load("connection_types")

SHAPES = ROOT / "verification" / "sssom_mapping_shapes.ttl"
LEAN_DIR = ROOT / "verification" / "lean"
STATIC = LEAN_DIR / "ConnectionTypes.lean"
CERTIFICATE = ROOT / "build" / "verification" / "ConnectionTypesData.lean"
NEVO_2023 = ROOT / "data" / "external" / "nice-food" / "nevo23_graph.ttl"
# Written out here, not taken from the code: the checks compare what the code writes with an independent text.
NUTRIENT = "https://w3id.org/taco-rdf/id/nutrient/"
SKOS_NS = "http://www.w3.org/2004/02/skos/core#"
SEMAPV_NS = "https://w3id.org/semapv/vocab/"
CDNO = "http://purl.obolibrary.org/obo/CDNO_"
CHEBI = "http://purl.obolibrary.org/obo/CHEBI_"
AVAILABLE_CARBOHYDRATE = "http://purl.obolibrary.org/obo/CDNO_0200033"
PROTEIN = "http://purl.obolibrary.org/obo/CDNO_0200040"
KINDS = ("exactMatch", "closeMatch", "broadMatch", "narrowMatch", "relatedMatch")
TYPING = ("exactMatch", "closeMatch")
# Lean's constructor for each predicate and verdict.
LEAN_KIND = {"exactMatch": "exact", "closeMatch": "close", "broadMatch": "broad", "narrowMatch": "narrow",
             "relatedMatch": "related"}
LEAN_VERDICT = {"same quantity, checked with data": "sameChecked", "same quantity by definition": "sameByDefinition",
                "same quantity in another unit": "sameOtherUnit", "NEVO's values are under another code": "otherCode",
                "calculated another way": "calculatedOtherWay", "to confirm with NEVO's method": "toConfirm"}

Key = tuple[str, str, str, str]  # subject, predicate (SKOS local name), object, justification (semapv local name)


# 2. The mappings, derived again from the sources

def expected(alignments: Path = ALIGNMENTS_CSV, definitions: Path = ct.DEFINITIONS) -> Counter:
    out: Counter = Counter()
    with alignments.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["source_type"] == "nutrient":
                out[(NUTRIENT + r["source_key"], r["predicate"], r["target_iri"], "ManualMappingCuration")] += 1
    out[(NUTRIENT + "available_carbohydrate", "closeMatch", AVAILABLE_CARBOHYDRATE, "ManualMappingCuration")] += 1
    with definitions.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            v = r["verdict"]
            same = v.startswith("same quantity") or "under another code" in v
            how = "InstanceBasedMatching" if v.endswith("checked with data") else "ManualMappingCuration"
            out[(NUTRIENT + r["taco_nutrient"], "exactMatch" if same else "closeMatch", str(NEVONUT[r["nevo_code"]]),
                 how)] += 1
    return out


def keys(rows) -> Counter:
    return Counter((m.subject, m.predicate, m.object, m.justification) for m in rows)


RDF_ROWS = """PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX sssom: <https://w3id.org/sssom/>
SELECT ?s ?p ?o ?j WHERE {
  ?set a sssom:MappingSet ; sssom:mappings ?m .
  ?m a owl:Axiom ; owl:annotatedSource ?s ; owl:annotatedProperty ?p ; owl:annotatedTarget ?o ;
     sssom:mapping_justification ?j .
}"""


def from_rdf(g: Graph) -> Counter:
    out: Counter = Counter()
    for s, p, o, j in g.query(RDF_ROWS):
        out[(str(s), str(p).removeprefix(SKOS_NS), str(o), str(j).removeprefix(SEMAPV_NS))] += 1
    return out


def compare(found: Counter, want: Counter, what: str) -> list[str]:
    if found == want:
        return []
    extra, missing = found - want, want - found
    return [f"{what}: {sum(extra.values())} mappings not derived from the sources, e.g. {list(extra)[:2]}; "
            f"{sum(missing.values())} missing, e.g. {list(missing)[:2]}"]


def check_sources(rows, tsv: Path, ttl: Graph, want: Counter) -> list[str]:
    problems = compare(keys(rows), want, "2. the script")
    problems += compare(keys(ct.read_tsv(tsv)), want, "2. the TSV read back")
    problems += compare(from_rdf(ttl), want, "2. the RDF read back")
    notes = {}
    with ALIGNMENTS_CSV.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["source_type"] == "nutrient":
                notes[(NUTRIENT + r["source_key"], r["target_iri"])] = r["note"]
    wrong = [m for m in rows if (m.subject, m.object) in notes and m.comment != notes[(m.subject, m.object)]]
    if wrong:
        problems.append(f"2. {len(wrong)} mappings do not carry their curation note, e.g. {wrong[0].subject}")
    if not problems:
        print(f"2. the script, the TSV and the RDF hold the {sum(want.values())} mappings derived from the CSV files")
    return problems


# 3. The export, read with rdflib

def export_facts(export: Graph) -> tuple[dict[str, set[frozenset]], Counter, Counter]:
    """For each TACO nutrient key: the sets of CDNO classes its values carry; its values; its typed values."""
    classes: dict[str, set[frozenset]] = defaultdict(set)
    values: Counter = Counter()
    typed: Counter = Counter()
    for v in export.subjects(RDF.type, FIO.NutritionalValue):
        key = str(v).rsplit("/", 1)[-1]
        found = frozenset(str(c) for c in export.objects(v, RDF.type) if str(c).startswith(CDNO))
        classes[key].add(found)
        values[key] += 1
        typed[key] += bool(found)
    return classes, values, typed


def check_export(want: Counter, export: Graph, report: str) -> list[str]:
    problems = []
    classes, values, typed = export_facts(export)
    cdno: dict[str, dict[str, str]] = defaultdict(dict)
    for s, p, o, _ in want:
        if o.startswith(CDNO):
            cdno[s.removeprefix(NUTRIENT)][o] = p
    for key in sorted(values):
        should = frozenset(c for c, p in cdno.get(key, {}).items() if p in TYPING)
        if classes[key] != {should}:
            problems.append(f"3. {key}: values carry {sorted(map(sorted, classes[key]))}, its close or exact CDNO "
                            f"links say {sorted(should)}")
    related_only = {k for k, links in cdno.items() if links and not set(links.values()) & set(TYPING)}
    total = sum(typed.values())
    kinds = {k: (int(v), int(n)) for k, v, n in re.findall(r"^\| skos:(\w+) \| (\d+) \| (\d+) \|$", report, re.M)}
    if kinds != {"closeMatch": (total, sum(1 for k in typed if typed[k]))}:
        problems.append(f"3. the report's kinds behind CDNO types {kinds}; counted: {total} values, all close")
    related = {(k, CDNO + c): int(n) for k, c, n in re.findall(r"^\| taconut:(\w+) \| CDNO:(\d+) \| (\d+) \|$", report, re.M)}
    counted = {(k, c): values[k] for k in related_only for c in cdno[k]}
    if related != counted:
        problems.append(f"3. the report's related-only table {related}; counted {counted}")
    foods = {str(f) for f, v in export.subject_objects(FIO.hasNutritionalValue) if (v, RDF.type, URIRef(PROTEIN)) in export}
    m = re.search(r"(\d+) TACO foods have a protein value typed with CDNO's protein class; (\d+) of them", report)
    exact = len(foods) if cdno["protein"].get(PROTEIN) == "exactMatch" else 0
    if not m or (int(m[1]), int(m[2])) != (len(foods), exact):
        problems.append(f"3. the report's protein foods {m and m.groups()}; counted {len(foods)} and {exact}")
    table = {p: tuple(map(int, n)) for p, *n in re.findall(r"^\| (\w+Match) \| (\d+) \| (\d+) \| (\d+) \|$", report, re.M)}
    by = Counter()
    for (_, p, o, _), n in want.items():
        by[(p, "CDNO" if o.startswith(CDNO) else "ChEBI" if o.startswith(CHEBI) else "NEVO")] += n
    if table != {p: (by[(p, "CDNO")], by[(p, "ChEBI")], by[(p, "NEVO")]) for p in KINDS}:
        problems.append(f"3. the report's table of kinds {table}; counted {dict(by)}")
    print(f"3. export: {total} typed values of {sum(1 for k in typed if typed[k])} nutrients, "
          f"{len(related_only)} nutrients with only a related CDNO link; {len(foods)} foods with typed protein")
    return problems


# 4. What the export keeps

def check_projection(export: Graph) -> list[str]:
    problems = []
    alignments = graphmod.load_alignments(ALIGNMENTS_CSV)
    types = graphmod.cdno_measurement_types(alignments)
    classes, _, _ = export_facts(export)
    for key, cls in types.items():
        if classes.get(key) and classes[key] != {frozenset({str(cls)})}:
            problems.append(f"4. {key}: cdno_measurement_types gives {cls}, the export has {classes[key]}")
    i = next(i for i, a in enumerate(alignments) if a.source_type == "nutrient" and a.source_key == "protein"
             and a.target_iri == PROTEIN)
    for predicate, keeps in (("exactMatch", True), ("relatedMatch", False), ("broadMatch", False)):
        changed = [*alignments[:i], dataclasses.replace(alignments[i], predicate=predicate), *alignments[i + 1:]]
        after = graphmod.cdno_measurement_types(changed)
        if (after == types) != keeps:
            problems.append(f"4. protein's close link made {predicate}: types {'changed' if keeps else 'unchanged'}")
    print("4. the export's CDNO types are cdno_measurement_types'; a close link made exact gives the same types")
    return problems


# 5. Apart from the data

def check_apart(mapping_set: Graph) -> list[str]:
    outside = {s for s in mapping_set.subjects() if not isinstance(s, BNode) and s != ct.MAPPING_SET}
    asserted = [t for t in mapping_set if str(t[1]).startswith(SKOS_NS)]
    problems = [f"5. the set has triples about {sorted(outside)[:3]}"] if outside else []
    if asserted:
        problems.append(f"5. the set asserts {len(asserted)} SKOS triples, e.g. {asserted[0]}")
    return problems


def arq(java: str, jar: Path, query: str, data: list[Path]) -> list[tuple[str, ...]]:
    with tempfile.TemporaryDirectory() as tmp:
        q = Path(tmp) / "query.rq"
        q.write_text(query, encoding="utf-8")
        args = [java, "-Xmx1g", "-cp", str(jar), "arq.sparql", "--query", q.as_uri(), "--results", "CSV"]
        for d in data:
            args += ["--data", d.resolve().as_uri()]
        out = subprocess.run(args, capture_output=True, check=True).stdout.decode("utf-8")
    return sorted(tuple(r.values()) for r in csv.DictReader(io.StringIO(out)))


def check_queries_unchanged(java: str, jar: Path) -> list[str]:
    """NEVO 2023's small graph is loaded too, so that NICE-Food's protein queries, which ask for NEVO's nutrient
    labels, give rows; NEVO 2021's would not change what is compared, the set's triples."""
    problems = []
    data = [ct.EXPORT, FOODON_MODULE_TTL, NEVO_2023]
    for name, query in nice_food_queries().items():
        without = arq(java, jar, query, data)
        with_set = arq(java, jar, query, [*data, ct.TTL])
        print(f"5. {name}: {len(without)} rows without the set, {len(with_set)} with it")
        if without != with_set:
            problems.append(f"5. {name} gives other rows with the set loaded")
    return problems


# 6. SHACL

def conforms_pyshacl(data: Graph) -> bool:
    ok, _, _ = pyshacl_validate(data, shacl_graph=Graph().parse(SHAPES, format="turtle"))
    return bool(ok)


def conforms_jena(java: str, jar: Path, data: Graph) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "data.nt"
        data.serialize(path, format="nt", encoding="utf-8")
        out = subprocess.run([java, "-Xmx2g", "-cp", str(jar), "shacl.shacl", "validate", "--shapes",
                              SHAPES.resolve().as_uri(), "--data", path.as_uri()], capture_output=True, check=True)
    report = Graph().parse(data=out.stdout.decode("utf-8"), format="turtle")
    return any(report.triples((None, SH.conforms, None))) and all(
        o.toPython() is True for o in report.objects(None, SH.conforms))


def shacl_mutants(mapping_set: Graph, export: Graph) -> list[tuple[str, Graph]]:
    first = next(iter(mapping_set.objects(ct.MAPPING_SET, URIRef("https://w3id.org/sssom/mappings"))))
    no_justification = Graph() + mapping_set
    no_justification.remove((first, URIRef("https://w3id.org/sssom/mapping_justification"), None))
    not_skos = Graph() + mapping_set
    not_skos.remove((first, OWL.annotatedProperty, None))
    not_skos.add((first, OWL.annotatedProperty, RDF.type))
    food = next(iter(export.subjects(RDF.type, FIO.FoodItem)))
    in_data = Graph() + mapping_set
    in_data.add((food, SKOS.closeMatch, OBO.FOODON_00001256))
    return [("a mapping without justification", no_justification), ("a mapping predicate not SKOS's", not_skos),
            ("a SKOS link asserted in the data", in_data)]


def check_shacl(java: str, jar: Path, mapping_set: Graph, export: Graph) -> list[str]:
    problems = []
    for engine, conforms in (("pyshacl", lambda g: conforms_pyshacl(g)), ("Jena", lambda g: conforms_jena(java, jar, g))):
        if not conforms(export + mapping_set):
            problems.append(f"6. {engine}: the export with the set does not conform")
        for name, mutant in shacl_mutants(mapping_set, export):
            if conforms(export + mutant if name.endswith("data") else mutant):
                problems.append(f"6. {engine} accepted {name}")
            else:
                print(f"   {engine} rejected {name}")
    return problems


# 7. Jena ARQ against the report

def check_arq_report(java: str, jar: Path, report: str) -> list[str]:
    rows = {name: arq(java, jar, q, [ct.EXPORT, ct.TTL]) for name, q in ct.QUERIES.items()}
    kinds = {r[0].removeprefix(SKOS_NS): (int(r[1]), int(r[2])) for r in rows["kind behind each CDNO type"]}
    said = {k: (int(v), int(n)) for k, v, n in re.findall(r"^\| skos:(\w+) \| (\d+) \| (\d+) \|$", report, re.M)}
    problems = [] if kinds == said else [f"7. ARQ: kinds behind CDNO types {kinds}, the report {said}"]
    related = {(r[0].removeprefix(NUTRIENT), r[1].removeprefix(CDNO)): int(r[2]) for r in rows["related only, so untyped"]}
    said_related = {(k, c): int(n) for k, c, n in re.findall(r"^\| taconut:(\w+) \| CDNO:(\d+) \| (\d+) \|$", report, re.M)}
    if related != said_related:
        problems.append(f"7. ARQ: related-only {related}, the report {said_related}")
    protein = tuple(map(int, rows["protein foods, any or exact"][0]))
    m = re.search(r"(\d+) TACO foods have a protein value typed with CDNO's protein class; (\d+) of them", report)
    if not m or protein != (int(m[1]), int(m[2])):
        problems.append(f"7. ARQ: protein foods {protein}, the report {m and m.groups()}")
    print(f"7. Jena ARQ: kinds {kinds}, {len(related)} related-only rows, protein foods {protein}")
    return problems


# 8. Lean 4

def lean(path: Path) -> tuple[bool, str]:
    """Run the toolchain verification/lean pins (as the Lean CI job does) on a file."""
    r = subprocess.run(["lean", str(path)], cwd=LEAN_DIR, capture_output=True, text=True, encoding="utf-8")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def lean_cases(text: str, name: str) -> dict[str, str]:
    block = text.split(f"def {name}", 1)[1].split("\n\n", 1)[0]
    return dict(re.findall(r"\| \.(\w+) => \.?(\w+)", block))


def check_lean_model(text: str) -> list[str]:
    problems = []
    types = lean_cases(text, "typesValues")
    for predicate, ctor in LEAN_KIND.items():
        a = graphmod.Alignment("nutrient", "x", predicate, PROTEIN, "", "CDNO", "")
        by_code = bool(graphmod.cdno_measurement_types([a]))
        if types.get(ctor) != str(by_code).lower():
            problems.append(f"8. Lean's typesValues .{ctor} = {types.get(ctor)}, the code types: {by_code}")
    kinds = lean_cases(text, "nevoKind")
    for verdict, (predicate, _) in ct.NEVO_RULE.items():
        if kinds.get(LEAN_VERDICT[verdict]) != LEAN_KIND[predicate]:
            problems.append(f"8. Lean's nevoKind .{LEAN_VERDICT[verdict]} = {kinds.get(LEAN_VERDICT[verdict])}, "
                            f"the script's rule {predicate}")
    return problems


def certificate(rows, export: Graph, model: str) -> str:
    subjects = sorted({m.subject for m in rows})
    index = {s: i for i, s in enumerate(subjects)}
    target = lambda o: 0 if o.startswith(CDNO) else 1 if o.startswith(CHEBI) else 2  # noqa: E731
    links = ", ".join(f"⟨{index[m.subject]}, {target(m.object)}, .{LEAN_KIND[m.predicate]}⟩" for m in rows)
    with ct.DEFINITIONS.open(encoding="utf-8", newline="") as fh:
        verdicts = ", ".join(f"({index[NUTRIENT + r['taco_nutrient']]}, .{LEAN_VERDICT[r['verdict']]})"
                             for r in csv.DictReader(fh))
    _, _, typed = export_facts(export)
    typed_in_export = ", ".join(str(index[NUTRIENT + k]) for k in sorted(typed, key=lambda k: index.get(NUTRIENT + k, -1))
                                if typed[k] and NUTRIENT + k in index)
    by = Counter((target(m.object), m.predicate) for m in rows)
    counts = {t: [by[(t, p)] for p in KINDS] for t in range(3)}
    return f"""/-! Generated by verification/connection_types_check.py from the mapping set and the export. -/
namespace ConnectionTypesData
{model}
/-- A link of TACO nutrient `nutrient` to a CDNO class (target 0), a ChEBI entity (1) or NEVO's code (2). -/
structure Link where
  nutrient : Nat
  target : Nat
  kind : Kind

def links : List Link := [{links}]
/-- Each shared code's TACO nutrient and verdict. -/
def verdicts : List (Nat × Verdict) := [{verdicts}]
/-- The TACO nutrients whose values carry a CDNO type in the export, read with rdflib from the export. -/
def typedInExport : List Nat := [{typed_in_export}]
def nutrients : Nat := {len(subjects)}
def kinds : List Kind := [.exact, .close, .broad, .narrow, .related]
def count (t : Nat) (k : Kind) : Nat := (links.filter (fun l => l.target == t && l.kind == k)).length

theorem cdno_kinds : kinds.map (count 0) = {counts[0]} := by decide +kernel
theorem chebi_kinds : kinds.map (count 1) = {counts[1]} := by decide +kernel
theorem nevo_kinds : kinds.map (count 2) = {counts[2]} := by decide +kernel
theorem the_export_types_exactly_the_close_or_exact_cdno_links :
    (List.range nutrients).all (fun n => typedInExport.contains n ==
      links.any (fun l => l.nutrient == n && l.target == 0 && typesValues l.kind)) = true := by decide +kernel
theorem each_nevo_link_follows_its_verdict :
    verdicts.all (fun (n, v) => links.any (fun l => l.nutrient == n && l.target == 2 && l.kind == nevoKind v)) = true := by
  decide +kernel
theorem one_nevo_link_per_verdict : (links.filter (fun l => l.target == 2)).length = verdicts.length := by decide +kernel

end ConnectionTypesData
"""


def lean_mutants(base: str, mutations: list[tuple[str, str, str]]) -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, pattern, replacement) in enumerate(mutations):
            mutant = re.sub(pattern, replacement, base, count=1)
            if mutant == base:
                problems.append(f"8. mutation '{name}' did not change the file")
                continue
            path = Path(tmp) / f"Mutant{i}.lean"
            state.write_lean(path, mutant)
            ok, _ = lean(path)
            if ok:
                problems.append(f"8. Lean accepted the mutant '{name}'")
            else:
                print(f"   Lean rejected the mutant '{name}'")
    return problems


def check_lean(rows, export: Graph) -> list[str]:
    text = STATIC.read_text(encoding="utf-8")
    ok, out = lean(STATIC)
    if not ok:
        return [f"8. Lean rejected {STATIC.name}: {out}"]
    if re.search(r"\b(sorry|admit)\b", text):
        return [f"8. {STATIC.name} admits a proof"]
    problems = check_lean_model(text)
    model = text.split("-- model:begin", 1)[1].split("-- model:end", 1)[0]
    state.write_lean(CERTIFICATE, certificate(rows, export, model))
    ok, out = lean(CERTIFICATE)
    if not ok:
        return [*problems, f"8. Lean rejected the certificate: {out[:2000]}"]
    print(f"8. Lean: {STATIC.name} and {CERTIFICATE.name} check; mutants:")
    problems += lean_mutants(text, [
        ("a related link types values", r"\| \.related => false", "| .related => true"),
        ("to confirm read as exact", r"\| \.toConfirm => \.close", "| .toConfirm => .exact"),
    ])
    problems += lean_mutants(CERTIFICATE.read_text(encoding="utf-8"), [
        ("a close link to CDNO read as exact", r"(⟨\d+, 0, \.)close⟩", r"\1exact⟩"),
        ("a typed nutrient missing from the export", r"(def typedInExport : List Nat := \[)\d+, ", r"\1"),
        ("a verdict changed", r"(\(\d+, \.)toConfirm\)", r"\1sameChecked)"),
        ("a count off by one", r"(theorem cdno_kinds : kinds\.map \(count 0\) = \[\d+, )(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}"),
    ])
    return problems


# 1. SSSOM's toolkit

def check_sssom(sssom: Path, tsv: Path, ours: Graph) -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        if subprocess.run([str(sssom), "validate", str(tsv)], capture_output=True).returncode:
            problems.append("1. sssom validate rejected the TSV")
        bad = Path(tmp) / "bad.sssom.tsv"
        bad.write_text(tsv.read_text(encoding="utf-8").replace("semapv:ManualMappingCuration", "semapv:Guessed", 1),
                       encoding="utf-8")
        if not subprocess.run([str(sssom), "validate", str(bad)], capture_output=True).returncode:
            problems.append("1. sssom validate accepted a made-up justification")
        out = Path(tmp) / "official.ttl"
        subprocess.run([str(sssom), "convert", str(tsv), "-O", "ttl", "-o", str(out)], capture_output=True, check=True)
        official = Graph().parse(out, format="turtle")
    if isomorphic(official, ours):
        print(f"1. sssom-py validates the TSV, rejects a made-up justification, and its RDF is isomorphic to ours "
              f"({len(ours)} triples)")
    else:
        _, only_official, only_ours = graph_diff(to_isomorphic(official), to_isomorphic(ours))
        problems.append(f"1. sssom-py's RDF differs: {len(only_official)} triples only in it, e.g. "
                        f"{sorted(only_official)[:2]}; {len(only_ours)} only in ours, e.g. {sorted(only_ours)[:2]}")
    return problems


# 9. Mutants of the inputs and of the script

def mutants(rows, want: Counter, mapping_set: Graph, export: Graph, report: str) -> list[str]:
    problems = []
    rule = dict(ct.NEVO_RULE)
    ct.NEVO_RULE["to confirm with NEVO's method"] = ("exactMatch", "ManualMappingCuration")
    try:
        changed_rule = ct.mappings()
    finally:
        ct.NEVO_RULE.clear()
        ct.NEVO_RULE.update(rule)
    with tempfile.TemporaryDirectory() as tmp:
        dropped = Path(tmp) / "dropped.tsv"
        lines = ct.TSV.read_text(encoding="utf-8").splitlines(keepends=True)
        dropped.write_text("".join(lines[:-1]), encoding="utf-8")
        cases = [("the script's rule changed", lambda: compare(keys(changed_rule), want, "")),
                 ("a mapping dropped from the TSV", lambda: compare(keys(ct.read_tsv(dropped)), want, ""))]
        skos = Graph() + mapping_set
        skos.add((URIRef(NUTRIENT + "protein"), SKOS.closeMatch, URIRef(PROTEIN)))
        cases.append(("a SKOS triple in the set", lambda: check_apart(skos)))
        lost = Graph() + export
        value = next(v for v in export.subjects(RDF.type, URIRef(PROTEIN)))
        lost.remove((value, RDF.type, URIRef(PROTEIN)))
        cases.append(("a value's CDNO type lost", lambda: check_export(want, lost, report)))
        for name, run in cases:
            if run():
                print(f"   9. rejected: {name}")
            else:
                problems.append(f"9. not rejected: {name}")
    return problems


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sssom", type=Path, required=True, help="sssom-py's command (pip install sssom, apart)")
    p.add_argument("--java", default=tools.java())
    p.add_argument("--jar", type=Path, default=tools.fuseki_jar(), help="a jar bundling Jena's ARQ and SHACL")
    args = p.parse_args()
    rows = ct.mappings()
    mapping_set = Graph().parse(ct.TTL, format="turtle")
    export = Graph().parse(ct.EXPORT, format="turtle")
    report = ct.REPORT.read_text(encoding="utf-8")
    want = expected()
    print(f"{len(rows)} mappings; {len(export)} export triples")
    problems = check_sssom(args.sssom, ct.TSV, mapping_set)
    problems += check_sources(rows, ct.TSV, mapping_set, want)
    problems += check_export(want, export, report)
    problems += check_projection(export)
    problems += check_apart(mapping_set)
    problems += check_queries_unchanged(args.java, args.jar)
    problems += check_shacl(args.java, args.jar, mapping_set, export)
    problems += check_arq_report(args.java, args.jar, report)
    problems += check_lean(rows, export)
    problems += mutants(rows, want, mapping_set, export, report)
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
