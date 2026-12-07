# ruff: noqa: E501
"""Test what Tad said about CDNO, and Negar's priority nutrients, against CDNO, NICE-Food's NEVO and TACO.

Tad (22 November 2026) wrote that CDNO lacks the granularity to capture NEVO's nutrients. Each of his statements
is turned here into a test on a CDNO release, NICE-Food's NEVO graphs and TACO's NICE-Food export; so are Negar's
22 priority nutrients (20 November 2026), and, for Vivishwan's CDNO-based querying, whether TACO's and NEVO's
values of each code they share carry the same CDNO class.

Inputs: a CDNO release (--cdno; build/external/cdno.owl, fetched from the OBO PURL when missing), ChEBI's
definitions of the fatty acids concerned (build/external/chebi/, fetched from EBI's OLS when missing), NICE-Food's
NEVO graphs (data/external/nice-food/, read block by block, as NEVO 2021's is 81 MB), TACO's export and
data/alignment/alignments.csv. Writes analysis/cdno_granularity.md, analysis/data/cdno_statements.csv and
analysis/data/priority_nutrients.csv. NEVO's codes and counts of values are written; its names and values are not.

    $env:PYTHONPATH = "src"; python scripts/cdno_granularity.py
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.parse
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import requests
from rdflib import BNode, Graph, URIRef

from taco_rdf.graph import load_alignments
from taco_rdf.namespaces import ALIGNMENTS_CSV, BUILD_DIR, FIO, OBO, OM, OWL, RDF, RDFS, ROOT

CDNO_FILE = BUILD_DIR / "external" / "cdno.owl"
CDNO_PURL = str(OBO) + "cdno.owl"
CHEBI_DIR = BUILD_DIR / "external" / "chebi"
OLS = "https://www.ebi.ac.uk/ols4/api/ontologies/chebi/terms?iri="
NEVO_FILES = [ROOT / "data" / "external" / "nice-food" / f for f in ("nevo21_graph.ttl", "nevo23_graph.ttl")]
EXPORT = ROOT / "docs" / "taco-in-nice-food" / "files" / "knowledge-graph" / "taco_nice_food.ttl"
REPORT = ROOT / "analysis" / "cdno_granularity.md"
STATEMENTS_CSV = ROOT / "analysis" / "data" / "cdno_statements.csv"
PRIORITY_CSV = ROOT / "analysis" / "data" / "priority_nutrients.csv"
NRF_CSV = ROOT / "analysis" / "data" / "nrf93_nutrients.csv"
CDNO = str(OBO) + "CDNO_"
CHEBI = str(OBO) + "CHEBI_"
OBOINOWL_XREF = URIRef("http://www.geneontology.org/formats/oboInOwl#hasDbXref")
DEFINITION = OBO.IAO_0000115
VERSION_IRI = OWL.versionIRI

# Straight-chain saturated fatty acids by carbon count, with the names CDNO's labels may use (ChEBI's first).
SFA_NAMES = {4: ("butanoic acid", "butyric acid"), 6: ("hexanoic acid", "caproic acid"),
             8: ("octanoic acid", "caprylic acid"), 10: ("decanoic acid", "capric acid"), 11: ("undecanoic acid",),
             12: ("dodecanoic acid", "lauric acid"), 13: ("tridecanoic acid",),
             14: ("tetradecanoic acid", "myristic acid"), 15: ("pentadecanoic acid",),
             16: ("hexadecanoic acid", "palmitic acid"), 17: ("heptadecanoic acid", "margaric acid"),
             18: ("octadecanoic acid", "stearic acid"), 19: ("nonadecanoic acid",),
             20: ("icosanoic acid", "eicosanoic acid", "arachidic acid"),
             21: ("henicosanoic acid", "heneicosanoic acid"), 22: ("docosanoic acid", "behenic acid"),
             23: ("tricosanoic acid",), 24: ("tetracosanoic acid", "lignoceric acid"),
             25: ("pentacosanoic acid",), 26: ("hexacosanoic acid", "cerotic acid")}
# NEVO's codes for the long-chain n-3 fatty acids it gives as all-cis, the ChEBI class CDNO's class is built on,
# and ChEBI's all-cis isomer.
ALL_CIS = {"F20:5CN3": ("CHEBI_36006", "CHEBI_28364"), "F22:6CN3": ("CHEBI_36005", "CHEBI_28125"),
           "F22:5CN3": ("CHEBI_61204", "CHEBI_53488")}
ETHANOL = "CHEBI_16236"
MINERALS = ("NA", "FE", "CA", "K", "MG", "ZN")
# Negar's priority nutrients, in her order (Monounsaturated fat, which she lists twice, once), and for each the
# TACO column and NEVO code it means. A correspondence written here for the test; to be checked, as the rest.
PRIORITY = [
    ("Protein", [("protein", "PROT")]),
    ("Fiber", [("dietary_fiber", "FIBT")]),
    ("Monounsaturated fatty acids", [("mufa", "FAMSCIS")]),
    ("Vitamin A", [("rae", "VITA_RAE"), ("re", "VITA_RE"), ("retinol", "RETOL")]),
    ("Vitamin C", [("vitamin_c", "VITC")]),
    ("Vitamin D", [(None, "VITD")]),
    ("Vitamin E", [(None, "VITE")]),
    ("Thiamin", [("thiamin", "THIA")]),
    ("Riboflavin", [("riboflavin", "RIBF")]),
    ("Vitamin B12", [(None, "VITB12")]),
    ("Folate", [(None, "FOL"), (None, "FOLFD")]),
    ("Calcium", [("calcium", "CA")]),
    ("Iron", [("iron", "FE")]),
    ("Zinc", [("zinc", "ZN")]),
    ("Potassium", [("potassium", "K")]),
    ("Magnesium", [("magnesium", "MG")]),
    ("Fat", [("lipids", "FAT")]),
    ("Saturated fat", [("sfa", "FASAT")]),
    ("Cholesterol", [("cholesterol", "CHORL")]),
    ("Sugars (total)", [(None, "SUGAR")]),
    ("Sugars (added)", [(None, None)]),
    ("Sodium", [("sodium", "NA")]),
]
# The Nutrient Rich Foods index (NRF_PAPER). Negar's list is the paper's Table 2, the reference daily values; the index
# the paper recommends, NRF9.3, uses 12 of them: the percentages of the reference values of 9 nutrients to encourage,
# minus those of 3 to limit, per reference amount. Each entry: the nutrient as PRIORITY names it, the TACO column of
# the form used, its role, and the paper's reference amount. The paper gives the US label values of its time, vitamin
# A as 5000 IU; neither table gives IU, both give retinol activity equivalents (RAE), the form the current US label
# uses, so vitamin A is taken as RAE (retinol alone is not vitamin A activity).
NRF_PAPER = "Drewnowski 2009, J Am Coll Nutr 28(4):421S-426S, doi:10.1080/07315724.2009.10718106"
NRF93 = [
    ("Protein", "protein", "encourage", "50 g"),
    ("Fiber", "dietary_fiber", "encourage", "25 g"),
    ("Vitamin A", "rae", "encourage", "5000 IU"),
    ("Vitamin C", "vitamin_c", "encourage", "60 mg"),
    ("Vitamin E", None, "encourage", "30 IU"),
    ("Calcium", "calcium", "encourage", "1000 mg"),
    ("Iron", "iron", "encourage", "18 mg"),
    ("Potassium", "potassium", "encourage", "3500 mg"),
    ("Magnesium", "magnesium", "encourage", "400 mg"),
    ("Saturated fat", "sfa", "limit", "20 g"),
    ("Sugars (added)", None, "limit", "50 g"),
    ("Sodium", "sodium", "limit", "2400 mg"),
]
# NICE-Food files NEVO's sodium under nevonut:nan, the code NA read as not-a-number
# (analysis/nutrient_definitions.md).
NICE_FOOD_CODE = {"NA": "nan"}


# Reading CDNO

@dataclass
class CdnoClass:
    label: str
    definition: str
    xrefs: set[str] = field(default_factory=set)
    chebi: set[str] = field(default_factory=set)


def chebi_in(g: Graph, node, seen: set) -> set[str]:
    """The ChEBI entities a class's axioms name, through their blank nodes."""
    out = set()
    for _, o in g.predicate_objects(node):
        if isinstance(o, URIRef) and str(o).startswith(CHEBI):
            out.add(str(o).removeprefix(str(OBO)))
        elif isinstance(o, BNode) and o not in seen:
            seen.add(o)
            out |= chebi_in(g, o, seen)
    return out


def read_cdno(path: Path) -> tuple[str, dict[str, CdnoClass]]:
    g = Graph().parse(path, format="xml")
    version = next((str(v) for v in g.objects(None, VERSION_IRI)), "")
    classes = {}
    for c in set(g.subjects(RDF.type, OWL.Class)):
        if isinstance(c, URIRef) and str(c).startswith(CDNO):
            classes[str(c).removeprefix(str(OBO))] = CdnoClass(
                str(g.value(c, RDFS.label) or ""), str(g.value(c, DEFINITION) or ""),
                {str(x) for x in g.objects(c, OBOINOWL_XREF)}, chebi_in(g, c, set()))
    return version, classes


def chebi_terms(ids: set[str], folder: Path = CHEBI_DIR) -> dict[str, tuple[str, str]]:
    """ChEBI's label and definition of each entity, from EBI's OLS (kept in folder)."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for i in sorted(ids):
        path = folder / f"{i}.json"
        if not path.exists():
            r = requests.get(OLS + urllib.parse.quote(str(OBO) + i, safe=""), timeout=60)
            r.raise_for_status()
            path.write_bytes(r.content)
        term = json.loads(path.read_text(encoding="utf-8"))["_embedded"]["terms"][0]
        out[i] = (term["label"], re.sub(r"<[^>]+>", "", (term.get("description") or [""])[0]))  # no HTML tags
    return out


# Reading NICE-Food's NEVO, block by block

NUTRIENT = re.compile(r"fio:hasNutrient (?:nevonut:(\S+)|<[^>#]*#([^>]+)>)")


def blocks(path: Path) -> Iterator[str]:
    """The subject blocks of a Turtle file rdflib wrote: lines up to a blank line."""
    lines: list[str] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                lines.append(line)
            elif lines:
                yield "".join(lines)
                lines = []
    if lines:
        yield "".join(lines)


@dataclass
class Nevo:
    classes: Counter = field(default_factory=Counter)  # (code, CDNO classes) -> values
    foods: int = 0
    foods_with_foodon: int = 0
    foods_with_chebi: int = 0
    values_with_chebi: int = 0

    def values(self, code: str) -> int:
        return sum(n for (c, _), n in self.classes.items() if c == code)

    def typed(self, code: str) -> set[str]:
        return {k for (c, ks), n in self.classes.items() if c == code for k in ks}


def read_nevo(paths: list[Path]) -> Nevo:
    nevo = Nevo()
    for path in paths:
        for b in blocks(path):
            if "fio:NutritionalValue" in b and "fio:hasNutrient" in b:
                m = NUTRIENT.search(b)
                assert m, b[:200]
                nevo.classes[(m[1] or m[2], tuple(sorted(set(re.findall(r"CDNO_\d+", b)))))] += 1
                nevo.values_with_chebi += "CHEBI_" in b
            elif "fio:FoodItem" in b:
                nevo.foods += 1
                nevo.foods_with_foodon += "FOODON_" in b
                nevo.foods_with_chebi += "CHEBI_" in b
    return nevo


# Reading TACO

@dataclass
class Taco:
    typed: dict[str, set[str]]  # key -> CDNO classes its values carry
    numbers: Counter  # key -> values with a number
    links: dict[str, dict[str, str]]  # key -> {CDNO or ChEBI class: predicate}
    foods: int
    foods_with_foodon: int


def read_taco(export: Path = EXPORT, alignments: Path = ALIGNMENTS_CSV) -> Taco:
    g = Graph().parse(export, format="turtle")
    typed: dict[str, set[str]] = defaultdict(set)
    numbers: Counter = Counter()
    for v in g.subjects(RDF.type, FIO.NutritionalValue):
        key = str(v).rsplit("/", 1)[-1]
        typed[key] |= {str(c).removeprefix(str(OBO)) for c in g.objects(v, RDF.type) if str(c).startswith(CDNO)}
        numbers[key] += (v, OM.hasValue, None) in g
    links: dict[str, dict[str, str]] = defaultdict(dict)
    for a in load_alignments(alignments):
        if a.source_type == "nutrient":
            links[a.source_key][a.target_iri.removeprefix(str(OBO))] = a.predicate
    foods = set(g.subjects(RDF.type, FIO.FoodItem))
    with_foodon = {f for f in foods for c in g.objects(f, RDF.type) if str(c).startswith(str(OBO) + "FOODON_")}
    return Taco(dict(typed), numbers, dict(links), len(foods), len(with_foodon))


def shared_codes(path: Path = ROOT / "data" / "alignment" / "taco_nevo_nutrients.csv") -> dict[str, str]:
    """NEVO code to TACO key for the codes the export writes TACO's values under."""
    with path.open(encoding="utf-8", newline="") as fh:
        out = {r["nevo_code"]: r["taco_nutrient"] for r in csv.DictReader(fh) if r["nevo_code"]}
    out["CHO"] = "available_carbohydrate"
    return out


# The tests

@dataclass
class Statement:
    n: int
    said: str
    test: str
    evidence: str
    verdict: str  # confirmed, partly confirmed, not confirmed


def by_label(classes: dict[str, CdnoClass], name: str) -> list[str]:
    return sorted(k for k, c in classes.items() if c.label == f"concentration of {name} in material entity")


def xref(classes: dict[str, CdnoClass], code: str) -> list[str]:
    return sorted(k for k, c in classes.items() if f"INFOODs:{code}" in c.xrefs)


def statements(classes: dict[str, CdnoClass], chebi: dict[str, tuple[str, str]], nevo: Nevo,
               taco: Taco) -> list[Statement]:
    out = []

    def add(said: str, test: str, evidence: str, verdict: str) -> None:
        out.append(Statement(len(out) + 1, said, test, evidence, verdict))

    def lab(k: str) -> str:
        return f"{k} ({classes[k].label.removeprefix('concentration of ').removesuffix(' in material entity')})"

    energy = sorted(k for k, c in classes.items() if "energy" in c.label.lower())
    add("CDNO has nothing for energy", "CDNO classes whose label says energy",
        f"{len(energy)} classes; NEVO's ENERCC and ENERCJ have no CDNO class in NICE-Food "
        f"({nevo.values('ENERCC')} and {nevo.values('ENERCJ')} values)", "confirmed" if not energy else "not confirmed")
    ethanol = sorted(k for k, c in classes.items() if ETHANOL in c.chebi)
    add("nor for ethanol", f"CDNO classes built on ethanol ({ETHANOL})",
        f"{len(ethanol)} classes; NEVO's ALC has none in NICE-Food", "confirmed" if not ethanol else "not confirmed")
    protein = sorted(k for k, c in classes.items() if re.search(r"\b(plant|animal|vegetable) protein\b", c.label))
    add("nor for plant and animal protein", "CDNO classes whose label says plant, vegetable or animal protein",
        f"{len(protein)} classes; NEVO's PROTPL and PROTAN have none in NICE-Food",
        "confirmed" if not protein else "not confirmed")
    sfa = {n: [k for name in names for k in by_label(classes, name)] for n, names in SFA_NAMES.items()}
    nevo_sfa = sorted(n for n in SFA_NAMES if nevo.values(f"F{n}:0"))
    missing = [n for n in nevo_sfa if not sfa[n]]
    add("nor for several straight-chain saturated fatty acids",
        "a CDNO class for each straight-chain saturated fatty acid NEVO gives (F4:0 to F26:0)",
        f"NEVO gives {len(nevo_sfa)}; CDNO has classes for {len(nevo_sfa) - len(missing)} and none for "
        + ", ".join(f"C{n}:0" for n in missing), "confirmed" if missing else "not confirmed")
    cis, trans = by_label(classes, "cis-fatty acid"), by_label(classes, "trans-fatty acid")
    within = sorted(k for k, c in classes.items()
                    if re.search(r"\b(cis|trans)-(mono|poly)unsaturated", c.label))
    add("it lacks the cis and trans fatty-acid sums that are in NEVO",
        "CDNO classes for all cis or all trans fatty acids, and for cis or trans sums within MUFA or PUFA",
        f"total cis {cis or 'none'} and total trans {trans or 'none'} exist; sums within MUFA or PUFA: "
        f"{len(within)}. NEVO's cis MUFA total (FAMSCIS) is typed with {sorted(nevo.typed('FAMSCIS'))}, "
        "the class of all MUFA", "partly confirmed" if (cis or trans) and not within else
        "confirmed" if not within else "not confirmed")
    equivalents = sorted(k for k, c in classes.items() if "equivalent" in c.label.lower())
    add("and the weighted sums (retinol activity, niacin and folate equivalents)",
        "CDNO classes whose label says equivalent",
        f"{len(equivalents)} classes; NEVO's VITA_RAE, VITA_RE and FOL have none in NICE-Food",
        "confirmed" if not equivalents else "not confirmed")
    ions = {m: xref(classes, m) for m in MINERALS}
    on_ions = {m: ks for m, ks in ions.items() if ks and all(re.search(r"\(\d\+\)", classes[k].label) for k in ks)}
    used = {m: sorted(nevo.typed(NICE_FOOD_CODE.get(m, m))) for m in MINERALS}
    taco_used = {m: sorted(taco.typed.get(k, set())) for m, k in
                 (("NA", "sodium"), ("FE", "iron"), ("CA", "calcium"), ("K", "potassium"), ("MG", "magnesium"),
                  ("ZN", "zinc"))}
    add("the mineral codes sit on ions (sodium(1+), iron(2+)) instead of the total element",
        "the CDNO class carrying each mineral's INFOODS code, and the classes the tables' values carry",
        "INFOODS codes on ion classes: " + ", ".join(f"{m} on {lab(ks[0])}" for m, ks in on_ions.items())
        + "; no INFOODS code for " + (", ".join(m for m in MINERALS if not ions[m]) or "none")
        + ". NICE-Food's NEVO and TACO's export type the values with the dietary element classes: "
        + ", ".join(f"{m} {used[m]}" for m in MINERALS) + f" (TACO the same: {taco_used == used})",
        "confirmed for CDNO's INFOODS codes; the values are typed with the element" if on_ions else "not confirmed")
    plant = xref(classes, "PROTPL")
    add("plant protein on seed storage protein", "the CDNO class carrying INFOODS PROTPL",
        f"{[lab(k) for k in plant] or 'none'}",
        "confirmed" if plant and all("seed storage protein" in classes[k].label for k in plant) else "not confirmed")
    vita = {code: xref(classes, code) for code in ("VITA", "VITAA", "VITA_RAE", "VITA_RE")}
    one = {k for ks in vita.values() for k in ks}
    add("the different vitamin A sums all on one vitamin A class",
        "the CDNO classes carrying INFOODS VITA, VITAA, VITA_RAE and VITA_RE",
        "; ".join(f"{c} on {ks or 'none'}" for c, ks in vita.items()),
        "confirmed" if len(one) == 1 and len([c for c, ks in vita.items() if ks]) > 1 else "not confirmed")
    rows = []
    for code, (_generic, all_cis) in ALL_CIS.items():
        built = sorted(nevo.typed(code))
        on = sorted({c for k in built for c in classes[k].chebi})
        anyone = all(chebi[c][1].startswith("Any") for c in on) if on else False
        used_cis = sorted(k for k, c in classes.items() if all_cis in c.chebi)
        rows.append((code, built, on, anyone, used_cis))
    add("its classes for EPA, DHA and similar fatty acids are built on 'any isomer', while NEVO means one "
        "all-cis isomer", "the ChEBI entity of the CDNO class NEVO's all-cis code is typed with, its definition, "
        "and whether a CDNO class is built on ChEBI's all-cis isomer",
        "; ".join(f"{code} typed {built}, built on {on} ('{chebi[on[0]][1][:40]}...'), CDNO classes on the all-cis "
                  f"isomer: {len(used_cis)}" for code, built, on, _, used_cis in rows),
        "confirmed" if all(a and not u for *_, a, u in rows) else "not confirmed")
    add("it would be nice if ChEBI and FoodOn were used where appropriate",
        "ChEBI links of TACO's nutrients; FoodOn types of TACO's and NEVO's foods",
        f"TACO: {sum(1 for k in taco.links.values() for c in k if c.startswith('CHEBI_'))} ChEBI links of its "
        f"nutrients, FoodOn types for {taco.foods_with_foodon} of {taco.foods} foods; NICE-Food's NEVO: "
        f"{nevo.values_with_chebi} values with a ChEBI class, {nevo.foods_with_chebi} food items typed with one, "
        f"FoodOn types for {nevo.foods_with_foodon} of {nevo.foods} food items", "a suggestion")
    return out


@dataclass
class PriorityRow:
    nutrient: str
    taco: str
    taco_values: int
    nevo: str
    nevo_values: int
    taco_cdno: str
    nevo_cdno: str
    same: str  # same, different, TACO only, NEVO only, neither, not in TACO, in neither table


def priority(classes: dict[str, CdnoClass], nevo: Nevo, taco: Taco) -> list[PriorityRow]:
    out = []
    for name, pairs in PRIORITY:
        for key, code in pairs:
            t = sorted(taco.typed.get(key, set())) if key else []
            n = sorted(nevo.typed(NICE_FOOD_CODE.get(code, code))) if code else []
            nv = nevo.values(NICE_FOOD_CODE.get(code, code)) if code else 0
            if not key and not code:
                same = "in neither table"
            elif not key:
                same = "not in TACO"
            elif t and n:
                same = "same" if t == n else "different"
            else:
                same = "TACO only" if t else "NEVO only" if n else "neither"
            out.append(PriorityRow(name, key or "", taco.numbers.get(key, 0) if key else 0, code or "", nv,
                                   " ".join(t), " ".join(n), same))
    return out


def nrf(pr: list[PriorityRow]) -> list[tuple[str, str, str, PriorityRow]]:
    """The 12 nutrients of NRF9.3, each with its role, the paper's reference amount and its priority row."""
    out = []
    for name, key, role, amount in NRF93:
        rows = [r for r in pr if r.nutrient == name and r.taco == (key or "")]
        if len(rows) != 1:
            raise ValueError(f"NRF9.3 {name}: {len(rows)} priority rows for TACO column {key!r}")
        out.append((name, role, amount, rows[0]))
    return out


def shared(nevo: Nevo, taco: Taco) -> list[tuple[str, str, str, str, str]]:
    """For each NEVO code TACO's values are written under: TACO's and NEVO's CDNO classes, and how they compare."""
    out = []
    for code, key in sorted(shared_codes().items()):
        t = sorted(taco.typed.get(key, set()))
        n = sorted(nevo.typed(NICE_FOOD_CODE.get(code, code)))
        how = "same" if t and t == n else "different" if t and n else "TACO only" if t else "NEVO only" if n \
            else "neither"
        out.append((code, key, " ".join(t), " ".join(n), how))
    return out


def report(version: str, st: list[Statement], pr: list[PriorityRow], sh: list[tuple[str, ...]],
           classes: dict[str, CdnoClass], nr: list[tuple[str, str, str, PriorityRow]]) -> str:
    def name(ks: str) -> str:
        return ", ".join(f"{k} ({classes[k].label.removeprefix('concentration of ').removesuffix(' in material entity')})"
                         for k in ks.split()) or "none"

    tad = "\n".join(f"| {s.n} | {s.said} | {s.evidence} | **{s.verdict}** |" for s in st)
    rows = "\n".join(f"| {r.nutrient} | {r.taco or '—'} | {r.taco_values or '—'} | {r.nevo or '—'} | "
                     f"{r.nevo_values or '—'} | {name(r.taco_cdno)} | {name(r.nevo_cdno)} | {r.same} |" for r in pr)
    names = [n for n, _ in PRIORITY]
    in_taco = sorted({r.nutrient for r in pr if r.taco})
    how = Counter(h for *_, h in sh)
    diff = "\n".join(f"| {c} | {k} | {name(t)} | {name(n)} |" for c, k, t, n, h in sh if h == "different")
    others = "; ".join(f"{h}: " + ", ".join(c for c, *_, x in sh if x == h)
                       for h in ("TACO only", "NEVO only", "neither") if how[h])
    nrf_rows = "\n".join(f"| {n} | {role} | {amount} | {r.taco or '—'} | {r.nevo or '—'} | {r.same} |" for n, role, amount, r in nr)
    nrf_same = {role: sum(1 for _, ro, _, r in nr if ro == role and r.same == "same") for role in ("encourage", "limit")}
    nrf_not = "; ".join(f"{n} ({r.same})" for n, _, _, r in nr if r.same != "same")
    return f"""# CDNO's granularity: Tad's statements and Negar's priority nutrients, tested

Generated by `scripts/cdno_granularity.py`; checked by `verification/cdno_granularity_check.py`.
CDNO release: `{version}`. NICE-Food's NEVO graphs as fetched into `data/external/nice-food/`; TACO's NICE-Food
export. Findings are cases for the group to review, not errors of NEVO, TACO or CDNO.

## Tad's statements (22 November 2026)

| # | Tad said | What the data shows | Verdict |
| --- | --- | --- | --- |
{tad}

Statement 7 holds for CDNO's own INFOODS cross-references, which is what a mapping by code would follow; the
values in both graphs are already typed with CDNO's "dietary <element>" classes, which stand for the element as
ingested, not the ion.

## Negar's priority nutrients (20 November 2026)

{len(names)} nutrients (Monounsaturated fat, listed twice, once). TACO has {len(in_taco)} of them; it has no
column for {', '.join(n for n in names if n not in in_taco)}. The correspondence of each nutrient to a TACO column
and a NEVO code is written in the script, to be checked.

| Nutrient | TACO column | TACO values | NEVO code | NEVO values | CDNO class of TACO's values | CDNO class of NEVO's values | Classes |
| --- | --- | --- | --- | --- | --- | --- | --- |
{rows}

## The Nutrient Rich Foods index (NRF9.3)

Negar's list is Table 2 of {NRF_PAPER}: the reference daily values. The index that paper recommends, NRF9.3, uses
{len(nr)} of them: the percentages of the reference values of {sum(1 for _, ro, _, _ in nr if ro == 'encourage')} nutrients to encourage, capped at 100, minus
those of {sum(1 for _, ro, _, _ in nr if ro == 'limit')} to limit, per reference amount. The paper's reference values are the US label's of its time: vitamin A
as 5000 IU and folate as 400 µg. Neither TACO nor NEVO gives vitamin A in IU; both give retinol activity
equivalents (RAE), the form the current US label uses, so vitamin A is taken here as RAE. Retinol alone, which has
the same CDNO class in both tables, is not vitamin A activity.

| NRF9.3 nutrient | Role | Reference amount in the paper | TACO column | NEVO code | Classes |
| --- | --- | --- | --- | --- | --- |
{nrf_rows}

With the same CDNO class in both tables, so that a query by class finds both tables' values:
{nrf_same['encourage'] + nrf_same['limit']} of {len(nr)} ({nrf_same['encourage']} of {sum(1 for _, ro, _, _ in nr if ro == 'encourage')} to encourage, {nrf_same['limit']} of {sum(1 for _, ro, _, _ in nr if ro == 'limit')} to limit). The others: {nrf_not}.

## The codes TACO and NEVO share, for querying by CDNO class

Of the {len(sh)} NEVO codes TACO's values are written under, the two tables' values carry the same CDNO class for
{how['same']}, different classes for {how['different']}, a class in TACO only for {how['TACO only']}, in NEVO only
for {how['NEVO only']} and in neither for {how['neither']}. A query by CDNO class finds both tables' values only
where the class is the same. Different classes:

| NEVO code | TACO column | TACO's class | NEVO's class |
| --- | --- | --- | --- |
{diff}

The others: {others}.
"""


def write_csv(path: Path, header: list[str], rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cdno", type=Path, default=CDNO_FILE)
    args = p.parse_args(argv)
    if not args.cdno.exists():
        args.cdno.parent.mkdir(parents=True, exist_ok=True)
        r = requests.get(CDNO_PURL, timeout=300)
        r.raise_for_status()
        args.cdno.write_bytes(r.content)
    version, classes = read_cdno(args.cdno)
    chebi = chebi_terms({c for pair in ALL_CIS.values() for c in pair} | {ETHANOL})
    nevo = read_nevo(NEVO_FILES)
    taco = read_taco()
    st = statements(classes, chebi, nevo, taco)
    pr = priority(classes, nevo, taco)
    sh = shared(nevo, taco)
    write_csv(STATEMENTS_CSV, ["n", "said", "test", "evidence", "verdict"],
              [(s.n, s.said, s.test, s.evidence, s.verdict) for s in st])
    write_csv(PRIORITY_CSV, ["nutrient", "taco_column", "taco_values", "nevo_code", "nevo_values", "taco_cdno",
                             "nevo_cdno", "classes"],
              [(r.nutrient, r.taco, r.taco_values, r.nevo, r.nevo_values, r.taco_cdno, r.nevo_cdno, r.same)
               for r in pr])
    nr = nrf(pr)
    write_csv(NRF_CSV, ["nutrient", "role", "reference_amount", "taco_column", "nevo_code", "classes"],
              [(n, role, amount, r.taco, r.nevo, r.same) for n, role, amount, r in nr])
    REPORT.write_text(report(version, st, pr, sh, classes, nr), encoding="utf-8", newline="\n")
    print(f"{len(st)} statements, {len(pr)} priority rows, {len(nr)} NRF9.3 nutrients, {len(sh)} shared codes: "
          f"{REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
