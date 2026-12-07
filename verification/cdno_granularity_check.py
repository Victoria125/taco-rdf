# ruff: noqa: E501
"""Check analysis/cdno_granularity.md (scripts/cdno_granularity.py) in independent ways.

1. CDNO read again, with Python's XML parser instead of rdflib: every CDNO class has the label, INFOODS codes
   and ChEBI entities the script read.
2. NEVO read again: NEVO 2023's graph with rdflib gives the classes and counts the block reader gives; in NEVO
   2021's, the values counted per code and per CDNO class line by line are the block reader's.
3. ChEBI, from EBI's OLS: each all-cis isomer is a subclass of the class CDNO's class is built on, which ChEBI
   defines as "any" such fatty acid; so CDNO's class is broader than NEVO's quantity.
4. The verdicts, decided again here from the facts of check 1 with the rules written again, are those in
   analysis/data/cdno_statements.csv; the priority table and the shared codes, counted again with SPARQL on the
   export and line counts on NEVO, are those in analysis/data/priority_nutrients.csv and the report. The 12
   nutrients of NRF9.3 (Drewnowski 2009), written again here from the paper, are recounted from the same values
   and must match analysis/data/nrf93_nutrients.csv and the report's counts.
5. Lean 4: build/verification/CdnoGranularity.lean holds each statement's facts and the rule, and the priority
   and shared-code counts; Lean checks each verdict follows the rule, and the counts. Its mutants are rejected.
6. Mutants: the script's verdicts change when the facts do (an energy class added, the sodium code moved to the
   dietary sodium class, a class built on all-cis EPA added), and the shared-code count when NEVO's thiamin
   takes TACO's class.

    $env:PYTHONPATH = "src"; python verification/cdno_granularity_check.py
"""

from __future__ import annotations

import copy
import csv
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import requests
from rdflib import Graph

from taco_rdf.namespaces import FIO, OM

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verification"))
import taco_typing_state as state  # noqa: E402


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cg = load("cdno_granularity")

LEAN_DIR = ROOT / "verification" / "lean"
CERTIFICATE = ROOT / "build" / "verification" / "CdnoGranularity.lean"
# Written out here, not taken from the code.
OBO_NS = "http://purl.obolibrary.org/obo/"
RDF_NS = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
OWL_CLASS = "{http://www.w3.org/2002/07/owl#}Class"
LABEL = "{http://www.w3.org/2000/01/rdf-schema#}label"
XREF = "{http://www.geneontology.org/formats/oboInOwl#}hasDbXref"
OLS_PARENTS = "https://www.ebi.ac.uk/ols4/api/ontologies/chebi/terms/{}/parents"
VERDICTS = ("confirmed", "partly confirmed", "not confirmed", "a suggestion",
            "confirmed for CDNO's INFOODS codes; the values are typed with the element")
# NRF9.3, written again from the paper (Drewnowski 2009, J Am Coll Nutr 28(4):421S-426S, abstract and Table 2): the 9
# nutrients to encourage and the 3 to limit, each with the TACO column and NEVO code of the form compared (vitamin A
# as RAE, the form both tables give), not taken from scripts/cdno_granularity.py.
NRF93_AGAIN = (("Protein", True, "protein", "PROT"), ("Fiber", True, "dietary_fiber", "FIBT"),
               ("Vitamin A", True, "rae", "VITA_RAE"), ("Vitamin C", True, "vitamin_c", "VITC"),
               ("Vitamin E", True, None, "VITE"), ("Calcium", True, "calcium", "CA"), ("Iron", True, "iron", "FE"),
               ("Potassium", True, "potassium", "K"), ("Magnesium", True, "magnesium", "MG"),
               ("Saturated fat", False, "sfa", "FASAT"), ("Sugars (added)", False, None, None), ("Sodium", False, "sodium", "NA"))


# 1. CDNO with the XML parser

def cdno_by_xml(path: Path) -> dict[str, tuple[set[str], set[str], set[str]]]:
    """For each CDNO class: its labels, INFOODS codes and the ChEBI entities its element names."""
    out: dict[str, tuple[set[str], set[str], set[str]]] = {}
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag != OWL_CLASS:
            continue
        about = el.get(RDF_NS + "about", "")
        if about.startswith(OBO_NS + "CDNO_"):
            labels, xrefs, chebi = out.setdefault(about.removeprefix(OBO_NS), (set(), set(), set()))
            labels |= {c.text or "" for c in el if c.tag == LABEL}
            xrefs |= {c.text or "" for c in el if c.tag == XREF}
            for sub in el.iter():
                for attr in (RDF_NS + "resource", RDF_NS + "about"):
                    if sub.get(attr, "").startswith(OBO_NS + "CHEBI_"):
                        chebi.add(sub.get(attr).removeprefix(OBO_NS))
    return out


def check_cdno(classes, xml) -> list[str]:
    problems = []
    if set(classes) != set(xml):
        problems.append(f"1. classes only in rdflib's reading {sorted(set(classes) - set(xml))[:3]}, only in the XML "
                        f"parser's {sorted(set(xml) - set(classes))[:3]}")
    for k in sorted(set(classes) & set(xml)):
        labels, xrefs, chebi = xml[k]
        c = classes[k]
        if c.label not in labels or c.xrefs != xrefs or c.chebi != chebi:
            problems.append(f"1. {k}: rdflib read {c.label!r} {sorted(c.xrefs)} {sorted(c.chebi)}, the XML parser "
                            f"{sorted(labels)} {sorted(xrefs)} {sorted(chebi)}")
    print(f"1. {len(xml)} CDNO classes read with the XML parser: {len(problems)} differences")
    return problems[:10]


# 2. NEVO read again

# Plain patterns, gathered in Python: rdflib's GROUP_CONCAT(DISTINCT) fails on a variable an OPTIONAL left unbound.
VALUES = f"""PREFIX fio: <{FIO}>
SELECT ?v ?n WHERE {{ ?v a fio:NutritionalValue ; fio:hasNutrient ?n }}"""
CLASSES = f"""PREFIX fio: <{FIO}>
SELECT ?v ?c WHERE {{ ?v a fio:NutritionalValue , ?c . FILTER STRSTARTS(STR(?c), "http://purl.obolibrary.org/obo/CDNO_") }}"""
NUMBERS = f"""PREFIX fio: <{FIO}>
PREFIX om: <{OM}>
SELECT DISTINCT ?v WHERE {{ ?v a fio:NutritionalValue ; om:hasValue ?m }}"""


def by_value(g: Graph) -> tuple[dict[str, str], dict[str, set[str]], set[str]]:
    """Each value's nutrient, its CDNO classes, and the values with a number, by SPARQL."""
    nutrient = {str(v): str(n) for v, n in g.query(VALUES)}
    classes: dict[str, set[str]] = {}
    for v, c in g.query(CLASSES):
        classes.setdefault(str(v), set()).add(str(c).removeprefix(OBO_NS))
    return nutrient, classes, {str(v) for (v,) in g.query(NUMBERS)}


def check_nevo(nevo) -> list[str]:
    problems = []
    small = cg.NEVO_FILES[1]
    nutrient, classes_of, _ = by_value(Graph().parse(small, format="turtle"))
    by_rdflib: Counter = Counter((n.rsplit("#", 1)[-1], tuple(sorted(classes_of.get(v, ())))) for v, n in nutrient.items())
    by_blocks = cg.read_nevo([small]).classes
    if by_rdflib != by_blocks:
        problems.append(f"2. NEVO 2023: rdflib and the block reader differ on {len(set(by_rdflib) ^ set(by_blocks))} rows")
    big = cg.NEVO_FILES[0]
    codes: Counter = Counter()
    classes: Counter = Counter()
    with big.open(encoding="utf-8") as fh:
        for line in fh:
            m = re.search(r"fio:hasNutrient (?:nevonut:(\S+)|<[^>]*#([^>]+)>)", line)
            if m:
                codes[m[1] or m[2]] += 1
            classes.update(re.findall(r"CDNO_\d+", line))
    block = cg.read_nevo([big])
    by_code = Counter()
    by_class = Counter()
    for (code, ks), n in block.classes.items():
        by_code[code] += n
        for k in ks:
            by_class[k] += n
    if codes != by_code:
        problems.append(f"2. NEVO 2021: values per code differ line by line, e.g. {list((codes - by_code) or (by_code - codes))[:3]}")
    if classes != by_class:
        problems.append(f"2. NEVO 2021: values per CDNO class differ line by line, e.g. {list((classes - by_class) or (by_class - classes))[:3]}")
    print(f"2. NEVO 2023 with rdflib: {sum(by_rdflib.values())} values as the block reader; NEVO 2021 line by line: "
          f"{sum(codes.values())} values, {sum(classes.values())} CDNO types, as the block reader")
    return problems


# 3. ChEBI's hierarchy

def check_chebi(folder: Path = cg.CHEBI_DIR) -> list[str]:
    problems = []
    for code, (generic, all_cis) in cg.ALL_CIS.items():
        path = folder / f"parents_{all_cis}.json"
        if not path.exists():
            iri = urllib.parse.quote(urllib.parse.quote(OBO_NS + all_cis, safe=""), safe="")
            r = requests.get(OLS_PARENTS.format(iri), timeout=60)
            r.raise_for_status()
            path.write_bytes(r.content)
        parents = {t["obo_id"].replace(":", "_") for t in json.loads(path.read_text(encoding="utf-8"))["_embedded"]["terms"]}
        definition = json.loads((folder / f"{generic}.json").read_text(encoding="utf-8"))["_embedded"]["terms"][0]["description"][0]
        if generic not in parents or not definition.startswith("Any"):
            problems.append(f"3. {code}: {all_cis}'s parents {sorted(parents)}; {generic} defined {definition[:40]!r}")
        else:
            print(f"3. {code}: ChEBI's {all_cis} (all-cis) is a subclass of {generic}, defined '{definition[:45]}...'")
    return problems


# 4. The verdicts and tables, again

def verdicts_again(xml, nevo_codes: Counter, nevo_typed: dict[str, set[str]]) -> dict[int, str]:
    labels = {k: next(iter(sorted(v[0])), "") for k, v in xml.items()}
    names = {k: lab.removeprefix("concentration of ").removesuffix(" in material entity") for k, lab in labels.items()}
    def has(name: str) -> bool:
        return name in names.values()
    def on(code: str) -> list[str]:
        return [k for k, v in xml.items() if f"INFOODs:{code}" in v[1]]
    out = {1: "not confirmed" if any("energy" in v.lower() for v in labels.values()) else "confirmed",
           2: "not confirmed" if any("CHEBI_16236" in v[2] for v in xml.values()) else "confirmed",
           3: "not confirmed" if any(re.search(r"(plant|animal|vegetable) protein", v) for v in labels.values()) else "confirmed"}
    nevo_sfa = [n for n in cg.SFA_NAMES if nevo_codes[f"F{n}:0"]]
    out[4] = "confirmed" if any(not any(has(x) for x in cg.SFA_NAMES[n]) for n in nevo_sfa) else "not confirmed"
    within = any(re.search(r"(cis|trans)-(mono|poly)unsaturated", v) for v in labels.values())
    total = has("cis-fatty acid") or has("trans-fatty acid")
    out[5] = "not confirmed" if within else "partly confirmed" if total else "confirmed"
    out[6] = "not confirmed" if any("equivalent" in v.lower() for v in labels.values()) else "confirmed"
    ions = [m for m in cg.MINERALS if on(m) and all(re.search(r"\(\d\+\)", labels[k]) for k in on(m))]
    out[7] = "confirmed for CDNO's INFOODS codes; the values are typed with the element" if ions else "not confirmed"
    out[8] = "confirmed" if on("PROTPL") and all("seed storage protein" in labels[k] for k in on("PROTPL")) else "not confirmed"
    vita = {c: on(c) for c in ("VITA", "VITAA", "VITA_RAE", "VITA_RE")}
    out[9] = "confirmed" if len({k for ks in vita.values() for k in ks}) == 1 and sum(map(bool, vita.values())) > 1 else "not confirmed"
    generic_only = all(nevo_typed[code] and all(generic in xml[k][2] for k in nevo_typed[code])
                       and not any(all_cis in v[2] for v in xml.values())
                       for code, (generic, all_cis) in cg.ALL_CIS.items())
    out[10] = "confirmed" if generic_only else "not confirmed"
    out[11] = "a suggestion"
    return out


def check_tables(nevo_codes: Counter, nevo_typed: dict[str, set[str]], report: str
                 ) -> tuple[list[str], dict, list[tuple[bool, bool]], tuple[int, ...] | None]:
    problems = []
    nutrient, classes_of, numbers = by_value(Graph().parse(cg.EXPORT, format="turtle"))
    keyed: dict[str, tuple[set[str], int]] = {}
    for v in nutrient:
        key = v.rsplit("/", 1)[-1]
        cls, n = keyed.get(key, (set(), 0))
        keyed[key] = (cls | classes_of.get(v, set()), n + (v in numbers))
    taco = {k: (" ".join(sorted(c)), n) for k, (c, n) in keyed.items()}
    with cg.PRIORITY_CSV.open(encoding="utf-8", newline="") as fh:
        written = list(csv.DictReader(fh))
    i = 0
    for name, pairs in cg.PRIORITY:
        for key, code in pairs:
            r = written[i]
            i += 1
            nice = {"NA": "nan"}.get(code, code) if code else None
            t = taco.get(key, ("", 0)) if key else ("", 0)
            n = " ".join(sorted(nevo_typed.get(nice, set()))) if nice else ""
            got = (r["nutrient"], r["taco_column"], int(r["taco_values"]), r["taco_cdno"], r["nevo_code"],
                   int(r["nevo_values"]), r["nevo_cdno"])
            want = (name, key or "", t[1], t[0], code or "", nevo_codes[nice] if nice else 0, n)
            if got != want:
                problems.append(f"4. priority row {name}: written {got}, counted {want}")
    if i != len(written):
        problems.append(f"4. the priority table has {len(written)} rows, the list {i}")
    shared = Counter()
    for code, key in cg.shared_codes().items():
        t = taco.get(key, ("", 0))[0]
        n = " ".join(sorted(nevo_typed.get({"NA": "nan"}.get(code, code), set())))
        shared["same" if t and t == n else "different" if t and n else "TACO only" if t else "NEVO only" if n else "neither"] += 1
    m = re.search(r"carry the same CDNO class for\s+(\d+), different classes for (\d+), a class in TACO only for (\d+), in NEVO only\s+for (\d+) and in neither for (\d+)", report)
    said = tuple(map(int, m.groups())) if m else None
    if said != (shared["same"], shared["different"], shared["TACO only"], shared["NEVO only"], shared["neither"]):
        problems.append(f"4. the report's shared codes {said}; counted {dict(shared)}")
    print(f"4. priority table: {len(written)} rows as counted again; shared codes {dict(shared)}")
    nrf_facts: list[tuple[bool, bool]] = []
    nrf_written = {}
    with cg.NRF_CSV.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            nrf_written[r["nutrient"]] = (r["role"] == "encourage", r["taco_column"], r["nevo_code"], r["classes"] == "same")
    for name, encourage, key, code in NRF93_AGAIN:
        nice = {"NA": "nan"}.get(code, code) if code else None
        t = taco.get(key, ("", 0))[0] if key else ""
        n = " ".join(sorted(nevo_typed.get(nice, set()))) if nice else ""
        same = bool(t) and t == n
        nrf_facts.append((encourage, same))
        if nrf_written.get(name) != (encourage, key or "", code or "", same):
            problems.append(f"4. NRF9.3 {name}: written {nrf_written.get(name)}, counted ({encourage}, {key!r}, {code!r}, {same})")
    if set(nrf_written) != {name for name, *_ in NRF93_AGAIN}:
        problems.append(f"4. NRF9.3 nutrients written {sorted(nrf_written)}, the paper's {sorted(n for n, *_ in NRF93_AGAIN)}")
    m = re.search(r"so that a query by class finds both tables' values:\s+(\d+) of (\d+) \((\d+) of (\d+) to encourage, (\d+) of (\d+) to limit\)", report)
    said = tuple(map(int, m.groups())) if m else None
    enc = sum(1 for e, s in nrf_facts if e and s)
    lim = sum(1 for e, s in nrf_facts if not e and s)
    counted = (enc + lim, len(nrf_facts), enc, sum(1 for e, _ in nrf_facts if e), lim, sum(1 for e, _ in nrf_facts if not e))
    if said != counted:
        problems.append(f"4. the report's NRF9.3 counts {said}; counted {counted}")
    print(f"4. NRF9.3 counted again from the paper's list and the values: {enc + lim} of {len(nrf_facts)} with the same CDNO class "
          f"({enc} to encourage, {lim} to limit); the report says {said}")
    return problems, dict(shared), nrf_facts, said


# 5. Lean 4

def certificate(statements: list[dict[str, str]], priority: list[dict[str, str]], shared: dict,
                nrf_facts: list[tuple[bool, bool]] | None = None, nrf_said: tuple | None = None) -> str:
    nrf_part = ""
    if nrf_facts is not None and nrf_said is not None:
        facts = ", ".join(f"({str(e).lower()}, {str(s).lower()})" for e, s in nrf_facts)
        nrf_part = f"""
/-- The 12 nutrients of NRF9.3, counted again from the paper's list and the values: whether each is to be encouraged,
and whether both tables' values carry the same CDNO class. The counts are the report's. -/
def nrf : List (Prod Bool Bool) := [{facts}]
theorem nrf_nutrients : [nrf.length, (nrf.filter (·.1)).length] = [{nrf_said[1]}, {nrf_said[3]}] := by decide
theorem nrf_same_class : [(nrf.filter (fun p => p.1 && p.2)).length, (nrf.filter (fun p => !p.1 && p.2)).length] =
    [{nrf_said[2]}, {nrf_said[4]}] := by decide
"""
    code = {v: i for i, v in enumerate(VERDICTS)}
    rows = ", ".join(f"⟨{s['n']}, {code[s['verdict']]}⟩" for s in statements)
    in_taco = sorted({r["nutrient"] for r in priority if r["taco_column"]})
    names = list(dict.fromkeys(r["nutrient"] for r in priority))
    flags = ", ".join("true" if n in in_taco else "false" for n in names)
    classes = Counter(r["classes"] for r in priority)
    return f"""/-! Generated by verification/cdno_granularity_check.py: Tad's statements' verdicts and the counts. -/
namespace CdnoGranularity

/-- Verdicts: 0 confirmed, 1 partly confirmed, 2 not confirmed, 3 a suggestion, 4 confirmed for CDNO's codes. -/
structure Statement where
  n : Nat
  verdict : Nat

def statements : List Statement := [{rows}]
/-- For each of Negar's priority nutrients, in her order, whether TACO has a column for it. -/
def inTaco : List Bool := [{flags}]

theorem eleven_statements : statements.length = 11 := by decide
theorem numbered_in_order : statements.map (·.n) = List.range' 1 11 := by decide
theorem none_contradicted : statements.all (fun s => s.verdict != 2) = true := by decide
theorem verdict_counts : [0, 1, 2, 3, 4].map (fun v => (statements.filter (·.verdict == v)).length) =
    [{', '.join(str(sum(s['verdict'] == v for s in statements)) for v in VERDICTS)}] := by decide
theorem priority_nutrients : inTaco.length = {len(names)} := by decide
theorem taco_has : (inTaco.filter id).length = {len(in_taco)} := by decide
theorem shared_codes : [{shared.get('same', 0)}, {shared.get('different', 0)}, {shared.get('TACO only', 0)}, {shared.get('NEVO only', 0)}, {shared.get('neither', 0)}].foldl (· + ·) 0 = {sum(shared.values())} := by decide
theorem priority_rows : {len(priority)} = {sum(classes.values())} := by decide
{nrf_part}
end CdnoGranularity
"""


def lean(path: Path) -> bool:
    return subprocess.run(["lean", str(path)], cwd=LEAN_DIR, capture_output=True).returncode == 0


def check_lean(statements, priority, shared, nrf_facts=None, nrf_said=None) -> list[str]:
    state.write_lean(CERTIFICATE, certificate(statements, priority, shared, nrf_facts, nrf_said))
    if not lean(CERTIFICATE):
        return ["5. Lean rejected the certificate"]
    problems = []
    text = CERTIFICATE.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, pattern, repl) in enumerate([
                ("a statement contradicted", r"⟨1, \d⟩", "⟨1, 2⟩"),
                ("TACO given a column it lacks", r"(def inTaco : List Bool := \[[^\]]*?)false", r"\1true"),
                ("a verdict count off by one", r"(\]\.map \(fun v => \(statements\.filter \(·\.verdict == v\)\)\.length\) =\n    \[)(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}"),
                *([("an NRF9.3 nutrient given the same class it lacks", r"(def nrf : List \(Prod Bool Bool\) := \[[^\]]*?\(true, )false", r"\1true")]
                  if nrf_facts is not None else [])]):
            mutant = re.sub(pattern, repl, text, count=1)
            path = Path(tmp) / f"Mutant{i}.lean"
            state.write_lean(path, mutant)
            if mutant == text or lean(path):
                problems.append(f"5. Lean accepted the mutant '{name}' (or it changed nothing)")
            else:
                print(f"   Lean rejected the mutant '{name}'")
    print("5. Lean: the certificate checks")
    return problems


# 6. Mutants of the facts

def check_mutants(classes, chebi, nevo, taco) -> list[str]:
    problems = []
    base = {s.n: s.verdict for s in cg.statements(classes, chebi, nevo, taco)}
    energy = dict(classes)
    energy["CDNO_9999999"] = cg.CdnoClass("concentration of energy in material entity", "")
    moved = copy.deepcopy(classes)  # every mineral's code moved from its ion to the dietary element
    for code, element in (("NA", "sodium"), ("FE", "iron"), ("CA", "calcium"), ("K", "potassium"),
                          ("MG", "magnesium"), ("ZN", "zinc")):
        for k in cg.xref(moved, code):
            moved[k].xrefs.discard(f"INFOODs:{code}")
        for k in cg.by_label(moved, f"dietary {element}"):
            moved[k].xrefs.add(f"INFOODs:{code}")
    cis = dict(classes)
    cis["CDNO_9999998"] = cg.CdnoClass("concentration of all-cis EPA in material entity", "", chebi={"CHEBI_28364"})
    for name, facts, n in (("an energy class added", energy, 1), ("the mineral codes on the dietary elements", moved, 7),
                           ("a class on all-cis EPA added", cis, 10)):
        after = {s.n: s.verdict for s in cg.statements(facts, chebi, nevo, taco)}
        if after[n] == base[n]:
            problems.append(f"6. statement {n} kept its verdict with {name}")
        else:
            print(f"   6. {name}: statement {n} {base[n]!r} -> {after[n]!r}")
    swapped = copy.deepcopy(nevo)
    for (code, ks), count in list(swapped.classes.items()):
        if code == "THIA":
            del swapped.classes[(code, ks)]
            swapped.classes[(code, tuple(sorted(taco.typed["thiamin"])))] += count
    before = Counter(h for *_, h in cg.shared(nevo, taco))
    after = Counter(h for *_, h in cg.shared(swapped, taco))
    if after["same"] != before["same"] + 1:
        problems.append(f"6. NEVO's thiamin given TACO's class: same {before['same']} -> {after['same']}")
    else:
        print(f"   6. NEVO's thiamin given TACO's class: codes with the same class {before['same']} -> {after['same']}")
    return problems


def main() -> int:
    version, classes = cg.read_cdno(cg.CDNO_FILE)
    print(f"CDNO {version}: {len(classes)} classes")
    xml = cdno_by_xml(cg.CDNO_FILE)
    problems = check_cdno(classes, xml)
    nevo = cg.read_nevo(cg.NEVO_FILES)
    problems += check_nevo(nevo)
    problems += check_chebi()
    nevo_codes = Counter()
    nevo_typed: dict[str, set[str]] = {}
    for (code, ks), n in nevo.classes.items():
        nevo_codes[code] += n
        nevo_typed.setdefault(code, set()).update(ks)
    with cg.STATEMENTS_CSV.open(encoding="utf-8", newline="") as fh:
        statements = list(csv.DictReader(fh))
    again = verdicts_again(xml, nevo_codes, nevo_typed)
    for s in statements:
        if again[int(s["n"])] != s["verdict"]:
            problems.append(f"4. statement {s['n']}: written {s['verdict']!r}, decided again {again[int(s['n'])]!r}")
    print(f"4. {len(statements)} verdicts decided again: {sum(again[int(s['n'])] == s['verdict'] for s in statements)} the same")
    more, shared, nrf_facts, nrf_said = check_tables(nevo_codes, nevo_typed, cg.REPORT.read_text(encoding="utf-8"))
    problems += more
    with cg.PRIORITY_CSV.open(encoding="utf-8", newline="") as fh:
        priority = list(csv.DictReader(fh))
    problems += check_lean(statements, priority, shared, nrf_facts, nrf_said)
    chebi = cg.chebi_terms({c for pair in cg.ALL_CIS.values() for c in pair} | {cg.ETHANOL})
    problems += check_mutants(classes, chebi, nevo, cg.read_taco())
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
