# ruff: noqa: E501
"""TACO's foods and NICE-Food's NEVO foods, linked beyond a shared FoodOn class: by FoodOn's hierarchy, and by name.

In NICE-Food's pattern a TACO food and a NEVO food are linked when both are typed (rdf:type) with the same FoodOn
class; no SKOS link is made. After review round 1, 135 of TACO's 597 foods share a class with a NEVO item. Two
ways to find more, both kept apart from the published graph:

1. hierarchy: queries/nevo/taco_nevo_related_foodon_class.rq, in Fuseki's taco_nevo dataset (TACO's graph, the
   NEVO graphs and the pinned FoodOn release), pairs a TACO and a NEVO food whose classes are one step apart in
   FoodOn's asserted hierarchy (one is a direct subclass of the other);
2. names: Lemay et al. (2026)'s best method used food to food, as in the paper: TACO's English names (American,
   as FoodOn writes) and NEVO's (British, as RIVM writes) compared by gte-large embeddings. A pair is kept when the
   two are each other's most similar food (mutual nearest neighbours) and at least as similar as three quarters
   of the mutual pairs that already share a class. Such a pair whose classes differ and are not one step apart is
   a case for a person to look at: one of the two foods may deserve another class. A pair whose NEVO food has no
   class gives TACO's reviewed class as a candidate for it.

Outputs naming NEVO's foods (their names may not be redistributed) go to build/taco_nevo_links/, which git
ignores; analysis/taco_nevo_links.md gives counts only.

    $env:PYTHONPATH = "src"; python scripts/taco_nevo_links.py hierarchy        # Fuseki running
    $env:PYTHONPATH = "src"; <env>/python scripts/taco_nevo_links.py names      # the paper's libraries
    $env:PYTHONPATH = "src"; python scripts/taco_nevo_links.py report
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import re
import sys
import unicodedata
from pathlib import Path

from taco_rdf import sparql
from taco_rdf.namespaces import (
    ALIGNMENTS_CSV,
    FIO,
    FOOD_NAMES_EN,
    FOODON_CLASSES,
    NEVO_SOURCE,
    NEVONUT,
    OM,
    ROOT,
    TACO_SOURCE,
)

OUT = ROOT / "build" / "taco_nevo_links"
REPORT = ROOT / "analysis" / "taco_nevo_links.md"
QUERY = ROOT / "queries" / "nevo" / "taco_nevo_related_foodon_class.rq"
OBO = "http://purl.obolibrary.org/obo/"
QUARTILE = 0.25  # a kept pair is at least as similar as three quarters of the mutual pairs sharing a class


def _lemay():
    spec = importlib.util.spec_from_file_location("foodon_lemay_methods", ROOT / "scripts" / "foodon_lemay_methods.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["foodon_lemay_methods"] = module
    spec.loader.exec_module(module)
    return module


lm = _lemay()


def taco_types() -> dict[int, str]:
    with ALIGNMENTS_CSV.open(encoding="utf-8", newline="") as fh:
        return {int(r["source_key"]): r["target_iri"].rsplit("/", 1)[-1] for r in csv.DictReader(fh)
                if r["source_type"] == "food" and r["predicate"] == "type"}


def taco_names() -> dict[int, str]:
    with FOOD_NAMES_EN.open(encoding="utf-8", newline="") as fh:
        return {int(r["food_number"]): r["name_en"] for r in csv.DictReader(fh)}


def labels() -> dict[str, str]:
    with FOODON_CLASSES.open(encoding="utf-8") as fh:
        return dict(line.rstrip("\n").split("\t", 1) for line in fh if line.startswith("FOODON_"))


def nevo_prefixes() -> dict[str, str]:
    out = {}
    for path in lm.NEVO_GRAPHS:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"@prefix (nevocode\d+): <([^>]+)> \.", line)
                if m:
                    out[m[1]] = m[2]
                if not line.startswith("@"):
                    break
    return out


def same_class_pairs(taco: dict[int, str], nevo) -> list[tuple[int, str]]:
    return sorted((n, i.item) for n, c in taco.items() for i in nevo if i.foodon == c)


# ---------------------------------------------------------------- 1. hierarchy


def hierarchy() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = sparql.select(QUERY.read_text(encoding="utf-8"), f"{sparql.dataset(sparql.TACO_NEVO)}/sparql", timeout=3600)
    iri_to_item = {}
    for prefix, ns in nevo_prefixes().items():
        iri_to_item[ns] = prefix
    def item(iri: str) -> str:
        for ns, prefix in iri_to_item.items():
            if iri.startswith(ns):
                return f"{prefix}:{iri[len(ns):]}"
        raise ValueError(f"not a NEVO item IRI: {iri}")
    out = sorted({(r["relation"], int(r["taco_food"]), r["taco_class"].rsplit("/", 1)[-1], item(r["nevo_food"]), r["nevo_class"].rsplit("/", 1)[-1]) for r in rows})
    with (OUT / "hierarchy_pairs.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["relation", "taco_food", "taco_class", "nevo_item", "nevo_class"])
        w.writerows(out)
    print(f"{len(out)} pairs one step apart; {OUT / 'hierarchy_pairs.tsv'}", file=sys.stderr)


def read_hierarchy() -> list[tuple[str, int, str, str, str]]:
    with (OUT / "hierarchy_pairs.tsv").open(encoding="utf-8", newline="") as fh:
        return [(r["relation"], int(r["taco_food"]), r["taco_class"], r["nevo_item"], r["nevo_class"]) for r in csv.DictReader(fh, delimiter="\t")]


# ---------------------------------------------------------------- 1b. marks on the pairs one step apart (nothing is removed)

# State words of English food names, in three groups, chosen from the words the 474 pairs' names actually use
# (2026-12-01). NEVO writes "unprepared" for a food as bought and "prepared" for one as eaten (its meats: cooked);
# a raw dish such as steak tartare is the exception, which a person reviewing the marks sees. Canning and
# blanching are heat treatments. "fresh" is left out: in these names it is either redundant with "raw" or on a
# cooked food (fresh pasta, boiled). Drying is a state of its own, as it changes the values as much as cooking.
RAW = {"raw", "unprepared"}
HEAT = {"cooked", "boiled", "steamed", "stewed", "sauteed", "fried", "roasted", "grilled", "baked", "toasted", "braised",
        "poached", "microwaved", "precooked", "broiled", "barbecued", "prepared", "canned", "tinned", "blanched"}
DRIED = {"dried"}
# TACO's "cru" (raw) for legumes and for salted fish is the dry product as bought, which NEVO calls dried (TACO's raw
# lentil is NEVO's dried lentil); so for those TACO foods raw also counts as dried (found 2026-12-07, when Gemma 4
# matched four such pairs that the rule had marked as different states).
DRY_AS_BOUGHT_GROUP = "Leguminosas e derivados"
SALTED_FISH_GROUP = "Pescados e frutos do mar"
BROAD = 10  # a more general class with this many direct FoodOn subclasses or more is marked broad
BROAD_SENSITIVITY = (5, 10, 20)  # the report shows how many pairs mark C would hold at other cut-offs
MARKS = ("A: the more general class names no preparation", "B: different preparations", "C: broad more general class")


def words(text: str) -> set[str]:
    """Lower-case words, accents removed and hyphenated words split ("sun-dried": sun, dried)."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return set(re.findall(r"[a-z]+", plain))


def states(text: str) -> set[str]:
    w = words(text)
    return ({"raw"} if w & RAW else set()) | ({"heat-treated"} if w & HEAT else set()) | ({"dried"} if w & DRIED else set())


def taco_groups() -> dict[int, str]:
    """Each TACO food's group, as round 1 of the review lists it."""
    with (lm.ROUND / "reviewed-types.csv").open(encoding="utf-8", newline="") as fh:
        return {int(r["food_number"]): r["group"] for r in csv.DictReader(fh)}


def state(found: set[str]) -> str:
    """One state per name, by precedence: a name that states cooking is cooked, whatever else it states (a dried fish
    that is soaked and boiled is cooked); else dried; else raw; else none."""
    return next((s for s in ("heat-treated", "dried", "raw") if s in found), "")


def taco_state(name: str, group: str) -> str:
    """A TACO name's state: raw is the dry product as bought for legumes and salted fish."""
    s = state(states(name))
    if s == "raw" and (group == DRY_AS_BOUGHT_GROUP or (group == SALTED_FISH_GROUP and "salted" in words(name))):
        return "dried"
    return s


def subclass_counts(classes: set[str]) -> dict[str, int]:
    """Direct FOODON subclasses of each class, asked of Fuseki's taco_nevo dataset (the pinned FoodOn release)."""
    values = " ".join(f"<{OBO}{c}>" for c in sorted(classes))
    q = ("PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> SELECT ?p (COUNT(DISTINCT ?c) AS ?n) WHERE { "
         f"VALUES ?p {{ {values} }} OPTIONAL {{ ?c rdfs:subClassOf ?p . FILTER (isIRI(?c) && STRSTARTS(STR(?c), \"{OBO}FOODON_\")) }} }} GROUP BY ?p")
    rows = sparql.select(q, f"{sparql.dataset(sparql.TACO_NEVO)}/sparql", timeout=3600)
    return {r["p"].rsplit("/", 1)[-1]: int(r["n"]) for r in rows}


def marks(relation: str, taco_name: str, taco_class: str, nevo_name: str, nevo_class: str, label: dict[str, str], children: dict[str, int],
          taco_group: str = "") -> list[bool]:
    st, sn = taco_state(taco_name, taco_group), state(states(nevo_name))
    general_state, general_class = (st, taco_class) if relation == "NEVO more specific" else (sn, nevo_class)
    a = bool(general_state) and not states(label.get(general_class, ""))
    b = bool(st) and bool(sn) and st != sn
    c = children.get(general_class, 0) >= BROAD
    return [a, b, c]


def classify() -> None:
    """Mark each pair one step apart (A, B, C above) and write it, with the marks, for a person to review."""
    tnames, label, groups = taco_names(), labels(), taco_groups()
    nevo = {i.item: i for i in lm.read_nevo()}
    h = read_hierarchy()
    general = {(tc if r == "NEVO more specific" else nc) for r, _, tc, _, nc in h}
    children = subclass_counts(general)
    rows = []
    for r, t, tc, it, nc in h:
        g = tc if r == "NEVO more specific" else nc
        rows.append((r, t, tc, it, nc, g, children.get(g, 0), marks(r, tnames[t], tc, nevo[it].name_en, nc, label, children, groups.get(t, ""))))
    with (OUT / "hierarchy_marks.tsv").open("w", encoding="utf-8", newline="") as fh:  # codes only
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["relation", "taco_food", "nevo_item", "general_class", "general_subclasses", "A", "B", "C"])
        for r, t, _, it, _, g, n, m in rows:
            w.writerow([r, t, it, g, n, *("yes" if x else "no" for x in m)])
    with (OUT / "hierarchy_review.csv").open("w", encoding="utf-8", newline="") as fh:  # NEVO's names: build/ only
        w = csv.writer(fh, delimiter=";", lineterminator="\r\n")
        w.writerow(["relation", "marks", "taco_food", "taco_name_en", "taco_class_label", "nevo_item", "nevo_name_en", "nevo_class_label",
                    "more_general_class", "its_direct_subclasses", "decision", "justification"])
        for r, t, tc, it, nc, g, n, m in sorted(rows, key=lambda x: (sum(x[7]), x[1])):
            w.writerow([r, " ".join(k[0] for k, x in zip(MARKS, m, strict=True) if x) or "none", t, tnames[t], label.get(tc, ""), it,
                        nevo[it].name_en, label.get(nc, ""), label.get(g, ""), n, "", ""])
    print(f"marked {len(rows)} pairs; {OUT / 'hierarchy_review.csv'}", file=sys.stderr)


def read_marks() -> list[tuple[str, int, str, str, int, list[bool]]]:
    with (OUT / "hierarchy_marks.tsv").open(encoding="utf-8", newline="") as fh:
        return [(r["relation"], int(r["taco_food"]), r["nevo_item"], r["general_class"], int(r["general_subclasses"]),
                 [r[k] == "yes" for k in ("A", "B", "C")]) for r in csv.DictReader(fh, delimiter="\t")]


# ---------------------------------------------------------------- 1c. comparable values in the pairs of the same class

FIXED_CODES = ("FAT", "TRP", "CHO", "THIA")  # NEVO's codes whose CDNO class differs from TACO's, or is missing
PREFIXES = f"""PREFIX fio: <{FIO}> PREFIX om: <{OM}>
PREFIX dcterms: <http://purl.org/dc/terms/> PREFIX nevonut: <{NEVONUT}>
"""


def taco_classes_for(codes: tuple[str, ...]) -> dict[str, set[str]]:
    """The CDNO classes TACO's values carry under each NEVO code, in Fuseki's nicefood dataset (TACO's export)."""
    values = " ".join(f"nevonut:{c}" for c in codes)
    q = PREFIXES + f"""SELECT DISTINCT ?code ?c WHERE {{ VALUES ?code {{ {values} }}
      ?f dcterms:isVersionOf <{TACO_SOURCE}> ; fio:hasNutritionalValue ?v . ?v fio:hasNutrient ?code ; a ?c .
      FILTER (STRSTARTS(STR(?c), "{OBO}CDNO_")) }}"""
    out: dict[str, set[str]] = {c: set() for c in codes}
    for r in sparql.select(q, f"{sparql.dataset(sparql.NICEFOOD)}/sparql", timeout=3600):
        out[r["code"].rsplit("#", 1)[-1]].add(r["c"].rsplit("/", 1)[-1])
    return out


def comparable(taco_classes: set[str], nevo_values: set[tuple[str, str]], fixes: dict[str, set[str]] | None = None) -> set[str]:
    """CDNO classes for which both foods have a number. With fixes, NEVO's values of a fixed code take TACO's classes
    for that code instead of their own: a class is replaced (CHO, THIA) or given where there was none (FAT, TRP)."""
    nevo_classes = set()
    for code, c in nevo_values:  # c is "" for a value without a CDNO class
        if fixes is not None and code in fixes:
            nevo_classes |= fixes[code]
        elif c:
            nevo_classes.add(c)
    return taco_classes & nevo_classes


def nutrients() -> None:
    """For each TACO-NEVO pair of the same FoodOn class, the CDNO classes for which both foods have a number, as NICE-Food's
    graph stands and with NEVO's FAT, TRP, CHO and THIA values given TACO's classes for those codes (a simulation: nothing
    is written). Writes OUT/comparable_values.tsv (codes and counts only: NEVO's values stay local)."""
    fixes = taco_classes_for(FIXED_CODES)
    endpoint = f"{sparql.dataset(sparql.NICEFOOD)}/sparql"
    pairs = sparql.select(PREFIXES + f"""SELECT DISTINCT ?tf ?nf WHERE {{
      ?tf dcterms:isVersionOf <{TACO_SOURCE}> ; a ?foodon . FILTER (STRSTARTS(STR(?foodon), "{OBO}FOODON_"))
      ?nf dcterms:isVersionOf <{NEVO_SOURCE}> ; a ?foodon . }}""", endpoint, timeout=3600)
    taco: dict[str, set[str]] = {}
    for r in sparql.select(PREFIXES + f"""SELECT DISTINCT ?tf ?c WHERE {{ ?tf dcterms:isVersionOf <{TACO_SOURCE}> ;
      fio:hasNutritionalValue ?v . ?v a ?c ; om:hasValue ?m . FILTER (STRSTARTS(STR(?c), "{OBO}CDNO_")) }}""", endpoint, timeout=3600):
        taco.setdefault(r["tf"], set()).add(r["c"].rsplit("/", 1)[-1])
    wanted = " ".join(f"<{p['nf']}>" for p in pairs)
    nevo: dict[str, set[tuple[str, str]]] = {}
    for r in sparql.select(PREFIXES + f"""SELECT DISTINCT ?nf ?code ?c WHERE {{ VALUES ?nf {{ {wanted} }}
      ?nf fio:hasNutritionalValue ?v . ?v om:hasValue ?m ; fio:hasNutrient ?code .
      OPTIONAL {{ ?v a ?c . FILTER (STRSTARTS(STR(?c), "{OBO}CDNO_")) }} }}""", endpoint, timeout=3600):
        nevo.setdefault(r["nf"], set()).add((r["code"].rsplit("#", 1)[-1], r.get("c", "").rsplit("/", 1)[-1] if r.get("c") else ""))
    prefixes = {ns: p for p, ns in nevo_prefixes().items()}

    def item(iri: str) -> str:
        return next(f"{p}:{iri[len(ns):]}" for ns, p in prefixes.items() if iri.startswith(ns))

    with (OUT / "comparable_values.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["taco_food", "nevo_item", "comparable_now", "comparable_with_fixes", "gained_classes", "lost_classes"])
        for p in sorted(pairs, key=lambda p: (int(p["tf"].rsplit("/", 1)[-1]), p["nf"])):
            t, v = taco.get(p["tf"], set()), nevo.get(p["nf"], set())
            now, after = comparable(t, v), comparable(t, v, fixes)
            w.writerow([p["tf"].rsplit("/", 1)[-1], item(p["nf"]), len(now), len(after), " ".join(sorted(after - now)), " ".join(sorted(now - after))])
    (OUT / "comparable_fixes.json").write_text(json.dumps({k: sorted(v) for k, v in fixes.items()}, indent=2) + "\n", encoding="utf-8")
    print(f"{len(pairs)} pairs; {OUT / 'comparable_values.tsv'}", file=sys.stderr)


def read_comparable() -> list[tuple[int, str, int, int, list[str], list[str]]]:
    with (OUT / "comparable_values.tsv").open(encoding="utf-8", newline="") as fh:
        return [(int(r["taco_food"]), r["nevo_item"], int(r["comparable_now"]), int(r["comparable_with_fixes"]),
                 r["gained_classes"].split(), r["lost_classes"].split()) for r in csv.DictReader(fh, delimiter="\t")]


# ---------------------------------------------------------------- 1d. Vivishwan's Gemma 4 run, and every source of links

GEMMA_WORKBOOK = OUT / "gemma" / "TACO_NEVO_Matching_Results.xlsx"  # Vivishwan's workbook; it names NEVO's foods: build/ only
GEMMA_OUTCOMES = ("MATCH", "NO_MATCH", "UNCERTAIN")
SOURCES = ("same FoodOn class", "FoodOn hierarchy (one step)", "names (kept mutual pairs)", "Gemma 4")
CARBOHYDRATE = "CDNO_0200005"  # the general class NEVO's available carbohydrate (CHO) and TACO's total carbohydrate share


def nevo_item(candidate_id: str) -> str:
    """Vivishwan's version-specific NEVO id ('2021:1014') as this project's prefixed item ('nevocode21:1014')."""
    year, code = str(candidate_id).split(":", 1)
    return f"nevocode{year[2:]}:{code}"


def gemma(workbook: Path = GEMMA_WORKBOOK) -> None:
    """Read Vivishwan's TACO-to-NEVO matching (EmbeddingGemma retrieval and Gemma 4 selection, run on WUR's Anunna)
    and keep codes only: OUT/gemma_matches.tsv, each TACO food's outcome and chosen NEVO item; OUT/gemma_top10.tsv,
    its ten retrieved candidates; OUT/gemma_run.json, the workbook's SHA256 and counts."""
    import hashlib

    import pandas as pd

    fm = pd.read_excel(workbook, sheet_name="Final_Matches")
    top = pd.read_excel(workbook, sheet_name="Top10_Candidates")
    with (OUT / "gemma_matches.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["taco_food", "outcome", "nevo_item", "rank"])
        for r in fm.sort_values("taco_id").itertuples():
            chosen = r.outcome == "MATCH"
            w.writerow([int(r.taco_id), r.outcome, nevo_item(r.selected_candidate_id) if chosen else "",
                        int(r.selected_rank) if chosen else ""])
    with (OUT / "gemma_top10.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["taco_food", "rank", "nevo_item"])
        for r in top.sort_values(["taco_id", "rank"]).itertuples():
            w.writerow([int(r.taco_id), int(r.rank), nevo_item(r.candidate_id)])
    meta = {"workbook": workbook.name, "workbook_sha256": hashlib.sha256(workbook.read_bytes()).hexdigest(),
            "foods": len(fm), "outcomes": {o: int((fm.outcome == o).sum()) for o in GEMMA_OUTCOMES}, "candidates": len(top),
            "retrieval": "google/embeddinggemma-300m", "selection": "google/gemma-4-31B-it", "run_by": "Vivishwan Dubey"}
    (OUT / "gemma_run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"{len(fm)} foods, {meta['outcomes']}; {OUT / 'gemma_matches.tsv'}", file=sys.stderr)


def read_gemma() -> list[tuple[int, str, str]]:
    with (OUT / "gemma_matches.tsv").open(encoding="utf-8", newline="") as fh:
        return [(int(r["taco_food"]), r["outcome"], r["nevo_item"]) for r in csv.DictReader(fh, delimiter="\t")]


def read_gemma_top10() -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    with (OUT / "gemma_top10.tsv").open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            out.setdefault(int(r["taco_food"]), []).append(r["nevo_item"])
    return out


def source_pairs() -> dict[str, set[tuple[int, str]]]:
    """The (TACO food, NEVO item) pairs each source links."""
    return {SOURCES[0]: set(same_class_pairs(taco_types(), lm.read_nevo())),
            SOURCES[1]: {(t, it) for _, t, _, it, _ in read_hierarchy()},
            SOURCES[2]: {(t, it) for t, it, _, _, kept in read_name_pairs() if kept},
            SOURCES[3]: {(t, it) for t, outcome, it in read_gemma() if outcome == "MATCH"}}


def nicefood_values(items: set[str]) -> tuple[dict[int, set[str]], dict[str, set[tuple[str, str]]]]:
    """From Fuseki's nicefood dataset: TACO's CDNO classes with a number, by food; NEVO's (code, CDNO class or "") values
    with a number, by item, for the items asked."""
    endpoint = f"{sparql.dataset(sparql.NICEFOOD)}/sparql"
    taco: dict[int, set[str]] = {}
    for r in sparql.select(PREFIXES + f"""SELECT DISTINCT ?tf ?c WHERE {{ ?tf dcterms:isVersionOf <{TACO_SOURCE}> ;
      fio:hasNutritionalValue ?v . ?v a ?c ; om:hasValue ?m . FILTER (STRSTARTS(STR(?c), "{OBO}CDNO_")) }}""", endpoint, timeout=3600):
        taco.setdefault(int(r["tf"].rsplit("/", 1)[-1]), set()).add(r["c"].rsplit("/", 1)[-1])
    ns = nevo_prefixes()
    iri = {f"{ns[it.split(':', 1)[0]]}{it.split(':', 1)[1]}": it for it in items}
    nevo: dict[str, set[tuple[str, str]]] = {}
    asked = sorted(iri)
    for start in range(0, len(asked), 200):
        wanted = " ".join(f"<{i}>" for i in asked[start:start + 200])
        for r in sparql.select(PREFIXES + f"""SELECT DISTINCT ?nf ?code ?c WHERE {{ VALUES ?nf {{ {wanted} }}
          ?nf fio:hasNutritionalValue ?v . ?v om:hasValue ?m ; fio:hasNutrient ?code .
          OPTIONAL {{ ?v a ?c . FILTER (STRSTARTS(STR(?c), "{OBO}CDNO_")) }} }}""", endpoint, timeout=3600):
            nevo.setdefault(iri[r["nf"]], set()).add((r["code"].rsplit("#", 1)[-1], r["c"].rsplit("/", 1)[-1] if r.get("c") else ""))
    return taco, nevo


def sources() -> None:
    """For every pair any source links, which sources link it and the CDNO classes for which both foods have a number,
    now and with NEVO's four fixes, and whether NEVO's available carbohydrate meets TACO's total carbohydrate under one
    class (Fuseki's nicefood dataset). Writes OUT/link_sources.tsv (codes and counts only)."""
    fixes = taco_classes_for(FIXED_CODES)
    by = source_pairs()
    union = set().union(*by.values())
    taco, nevo = nicefood_values({it for _, it in union})
    with (OUT / "link_sources.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["taco_food", "nevo_item", "same_class", "hierarchy", "names", "gemma", "comparable_now",
                    "comparable_with_fixes", "false_carbohydrate"])
        for t, it in sorted(union):
            tv, nv = taco.get(t, set()), nevo.get(it, set())
            now, after = comparable(tv, nv), comparable(tv, nv, fixes)
            false = CARBOHYDRATE in now and ("CHO", CARBOHYDRATE) in nv
            w.writerow([t, it, *("yes" if (t, it) in by[s] else "no" for s in SOURCES), len(now), len(after), "yes" if false else "no"])
    print(f"{len(union)} pairs from {len(SOURCES)} sources; {OUT / 'link_sources.tsv'}", file=sys.stderr)


def read_sources() -> list[tuple[int, str, list[bool], int, int, bool]]:
    with (OUT / "link_sources.tsv").open(encoding="utf-8", newline="") as fh:
        return [(int(r["taco_food"]), r["nevo_item"], [r[k] == "yes" for k in ("same_class", "hierarchy", "names", "gemma")],
                 int(r["comparable_now"]), int(r["comparable_with_fixes"]), r["false_carbohydrate"] == "yes")
                for r in csv.DictReader(fh, delimiter="\t")]


# Vitória's review of the Gemma 4 matches (2026-12-07): each match accepted as the same food (exact), as the same
# food that NEVO describes at a more general level (generic: an average of cuts or varieties), or not (none); and
# the TACO foods linked to NEVO only through FoodOn's hierarchy, with no warning mark, judged the same food or not.
# The decisions name NEVO's items by code, so they stay in build/.
GEMMA_REVIEW = OUT / "gemma" / "review_answers.csv"
RELATED_REVIEW = OUT / "gemma" / "review_related_answers.csv"
LEVELS = ("exact", "generic", "none")
CATEGORIES = ("same FoodOn class", "FoodOn classes one step apart", "NEVO food without a FoodOn class", "different FoodOn class")


def read_review() -> list[tuple[int, str, str, str]]:
    """(TACO food, NEVO item accepted or Gemma's, category, level) for each of Gemma 4's matches."""
    out = []
    with GEMMA_REVIEW.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            alt = r["human_assessment"] == "ALTERNATIVE_MATCH"
            out.append((int(r["taco_id"]), nevo_item(r["reviewed_nevo_candidate_id"] if alt else r["selected_candidate_id"]),
                        r["category"], r["level"]))
    return out


def read_related_review() -> list[tuple[int, str, bool]]:
    with RELATED_REVIEW.open(encoding="utf-8", newline="") as fh:
        return [(int(r["taco_id"]), r["nevo_item"], r["same_food"] == "YES") for r in csv.DictReader(fh)]


def review_figures() -> dict:
    """Gemma 4's matches by category and level, and TACO's coverage in NEVO by level."""
    rev, rel = read_review(), read_related_review()
    by = {c: {lv: sum(1 for _, _, cat, lev in rev if cat == c and lev == lv) for lv in LEVELS} for c in CATEGORIES}
    exact = {t for t, _, _, lev in rev if lev == "exact"} | {t for t, _, yes in rel if yes}
    generic = {t for t, _, _, lev in rev if lev == "generic"} - exact
    rows = read_sources()
    same = {r[0] for r in rows if r[2][0]}
    names = {r[0] for r in rows if r[2][2]}
    family = {r[0] for r in rows if r[2][1]}
    accepted = exact | generic
    coverage = [("exact (reviewed)", len(exact)), ("exact or generic (reviewed)", len(accepted)),
                ("and the same FoodOn class, not reviewed food to food", len(accepted | same)),
                ("and kept name pairs, not reviewed", len(accepted | same | names)),
                ("and the same FoodOn family (related, not equivalent)", len(accepted | same | names | family))]
    return {"by": by, "matches": len(rev), "related": len({t for t, _, _ in rel}), "related_same": len({t for t, _, yes in rel if yes}),
            "coverage": coverage, "foods": len(taco_types())}


# The groups the report counts, as the sources (by position in SOURCES) a pair must have one of.
SOURCE_GROUPS = [(SOURCES[0], (0,)), (SOURCES[2], (2,)), (SOURCES[3], (3,)), ("all but the hierarchy", (0, 2, 3)),
                 (SOURCES[1], (1,)), ("all four", (0, 1, 2, 3))]


def source_figures() -> dict:
    """Per group of sources: pairs, TACO foods, comparable values now (without the false carbohydrate comparison), with
    NEVO's four fixes, and pairs with the false comparison; and Gemma 4's outcomes against the FoodOn-class links."""
    rows = read_sources()
    out: dict = {"groups": {}}
    for name, which in SOURCE_GROUPS:
        sel = [r for r in rows if any(r[2][i] for i in which)]
        out["groups"][name] = {"pairs": len(sel), "foods": len({r[0] for r in sel}), "now": sum(r[3] - r[5] for r in sel),
                               "with_fixes": sum(r[4] for r in sel), "false": sum(r[5] for r in sel)}
    out["unlinked"] = len(taco_types()) - out["groups"]["all four"]["foods"]
    g = read_gemma()
    out["outcomes"] = {o: sum(1 for _, oc, _ in g if oc == o) for o in GEMMA_OUTCOMES}
    same = {}
    for t, it in source_pairs()[SOURCES[0]]:
        same.setdefault(t, set()).add(it)
    top, chosen = read_gemma_top10(), {t: it for t, oc, it in g if oc == "MATCH"}
    hier = source_pairs()[SOURCES[1]]
    nevo_class = {i.item: i.foodon for i in lm.read_nevo()}
    out["reference"] = {"foods": len(same), "in_top10": sum(1 for t in same if same[t] & set(top.get(t, []))),
                        "matched": sum(1 for t in same if t in chosen),
                        "matched_same": sum(1 for t in same if chosen.get(t) in same[t]),
                        "abstained": sum(1 for t in same if t not in chosen)}
    kinds = {"same": 0, "one step": 0, "different class": 0, "NEVO without a class": 0}
    for t, it in chosen.items():
        kinds["same" if it in same.get(t, set()) else "one step" if (t, it) in hier else
              "NEVO without a class" if not nevo_class.get(it) else "different class"] += 1
    out["gemma_kinds"] = kinds
    out["run"] = json.loads((OUT / "gemma_run.json").read_text(encoding="utf-8"))
    return out


# ---------------------------------------------------------------- 2. names


def names() -> None:
    import numpy as np

    OUT.mkdir(parents=True, exist_ok=True)
    taco, tnames, nevo, label = taco_types(), taco_names(), lm.read_nevo(), labels()
    foods = sorted(taco)
    linked = {(n, i) for n, i in same_class_pairs(taco, nevo)} | {(t, i) for _, t, _, i, _ in read_hierarchy()}
    model, revision = lm.gte_large()
    et = model.encode([tnames[n] for n in foods], normalize_embeddings=True, batch_size=64)
    en = model.encode([i.name_en for i in nevo], normalize_embeddings=True, batch_size=64)
    sim = et @ en.T
    best_nevo, best_taco = sim.argmax(axis=1), sim.argmax(axis=0)
    pairs = []
    for a, n in enumerate(foods):
        j = int(best_nevo[a])
        i = nevo[j]
        if int(best_taco[j]) != a:
            continue
        status = ("same class" if taco[n] == i.foodon else "one step apart" if (n, i.item) in linked else
                  "NEVO food without a class" if not i.foodon else "different classes")
        pairs.append((n, i.item, float(sim[a, j]), status))
    same = sorted(s for *_, s, st in pairs if st == "same class")
    threshold = float(np.quantile(same, QUARTILE)) if same else 1.0
    with (OUT / "name_pairs.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["taco_food", "nevo_item", "similarity", "status", "kept"])
        for n, it, s, st in pairs:
            w.writerow([n, it, f"{s:.6f}", st, "yes" if s >= threshold else "no"])
    by_item = {i.item: i for i in nevo}
    with (OUT / "name_cases.csv").open("w", encoding="utf-8", newline="") as fh:  # semicolons, for Excel in Portuguese
        w = csv.writer(fh, delimiter=";", lineterminator="\r\n")
        w.writerow(["case", "similarity", "taco_food", "taco_name_en", "taco_class", "taco_class_label", "nevo_item", "nevo_name_en",
                    "nevo_class", "nevo_class_label", "decision", "justification"])
        for n, it, s, st in sorted(pairs, key=lambda p: (p[3], -p[2])):
            if s >= threshold and st in ("different classes", "NEVO food without a class"):
                i = by_item[it]
                w.writerow([st, f"{s:.3f}", n, tnames[n], taco[n], label.get(taco[n], ""), it, i.name_en, i.foodon, label.get(i.foodon, ""), "", ""])
    meta = {"model": lm.EMBEDDING_MODEL, "revision": revision, "dtype": lm.DTYPE, "taco_foods": len(foods), "nevo_items": len(nevo),
            "mutual_pairs": len(pairs), "threshold_quantile": QUARTILE, "threshold": round(threshold, 6)}
    (OUT / "names_run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"{len(pairs)} mutual pairs; threshold {threshold:.4f}; {OUT / 'name_cases.csv'}", file=sys.stderr)


def read_name_pairs() -> list[tuple[int, str, float, str, bool]]:
    with (OUT / "name_pairs.tsv").open(encoding="utf-8", newline="") as fh:
        return [(int(r["taco_food"]), r["nevo_item"], float(r["similarity"]), r["status"], r["kept"] == "yes") for r in csv.DictReader(fh, delimiter="\t")]


# ---------------------------------------------------------------- 3. report

STATUSES = ("same class", "one step apart", "different classes", "NEVO food without a class")


def figures() -> dict:
    taco, nevo = taco_types(), lm.read_nevo()
    same = same_class_pairs(taco, nevo)
    h = read_hierarchy()
    same_foods = {n for n, _ in same}
    h_foods = {t for _, t, _, _, _ in h}
    out = {"same_pairs": len(same), "same_foods": len(same_foods), "hierarchy_pairs": len(h),
           "hierarchy_by_relation": {r: sum(1 for x in h if x[0] == r) for r in ("NEVO more specific", "TACO more specific")},
           "hierarchy_foods": len(h_foods), "hierarchy_new_foods": len(h_foods - same_foods),
           "linked_foods": len(same_foods | h_foods)}
    if (OUT / "hierarchy_marks.tsv").exists():
        m = read_marks()
        out["marks"] = {"A": sum(1 for x in m if x[5][0]), "B": sum(1 for x in m if x[5][1]), "C": sum(1 for x in m if x[5][2]),
                        "none": sum(1 for x in m if not any(x[5])),
                        "broad_at": {k: sum(1 for x in m if x[4] >= k) for k in BROAD_SENSITIVITY},
                        "below": max((x[4] for x in m if x[4] < BROAD), default=0), "from": min((x[4] for x in m if x[4] >= BROAD), default=BROAD)}
    if (OUT / "name_pairs.tsv").exists():
        p = read_name_pairs()
        out["name_pairs"] = len(p)
        out["name_by_status"] = {s: [sum(1 for x in p if x[3] == s), sum(1 for x in p if x[3] == s and x[4])] for s in STATUSES}
        label, nevo_class = labels(), {i.item: i.foodon for i in nevo}
        def efsa(c: str) -> bool:
            return "(efsa foodex2)" in label.get(c, "").lower()
        kept = [(t, i) for t, i, _, st, k in p if k and st == "different classes"]
        out["efsa_in_cases"] = {"taco": sum(1 for t, i in kept if efsa(taco[t]) and not efsa(nevo_class[i])),
                                "nevo": sum(1 for t, i in kept if efsa(nevo_class[i]) and not efsa(taco[t])),
                                "both": sum(1 for t, i in kept if efsa(taco[t]) and efsa(nevo_class[i])),
                                "neither": sum(1 for t, i in kept if not efsa(taco[t]) and not efsa(nevo_class[i]))}
    return out


def report() -> None:
    f = figures()
    meta = json.loads((OUT / "names_run.json").read_text(encoding="utf-8")) if (OUT / "names_run.json").exists() else None
    lines = [
        "# TACO's foods and NEVO's in NICE-Food: linked by FoodOn class, hierarchy and name",
        "",
        "Generated by `scripts/taco_nevo_links.py`; checked by `verification/taco_nevo_links_check.py`. Counts only:",
        "the lists naming NEVO's foods stay in `build/taco_nevo_links/`, as NEVO's names may not be redistributed.",
        "",
        "In NICE-Food's pattern a TACO food and a NEVO food are linked when both have the same FoodOn class (rdf:type),",
        "with no SKOS link. Review round 1 typed all 597 TACO foods; NICE-Food typed 1,300 of its 1,673 NEVO items.",
        "",
        "## By FoodOn class and hierarchy",
        "",
        "| Link | TACO-NEVO pairs | TACO foods with a NEVO food |",
        "| --- | --- | --- |",
        f"| the same class | {f['same_pairs']} | {f['same_foods']} |",
        f"| classes one step apart (queries/nevo/taco_nevo_related_foodon_class.rq) | {f['hierarchy_pairs']} | {f['hierarchy_foods']}, of which {f['hierarchy_new_foods']} have no NEVO food of the same class |",
        f"| either | {f['same_pairs'] + f['hierarchy_pairs']} | {f['linked_foods']} of 597 |",
        "",
        f"Of the pairs one step apart, the NEVO food's class is the more specific for {f['hierarchy_by_relation']['NEVO more specific']},",
        f"the TACO food's for {f['hierarchy_by_relation']['TACO more specific']}. Siblings under a common superclass are not paired:",
        "FoodOn's superclasses include facets such as food (raw), whose subclasses are unrelated foods.",
        "",
        "A pair one step apart is two related foods, not two equal ones: some are nearly the same food (breadcrumbs and",
        "wheat breadcrumbs), others only of one broad kind (a cake and a tiramisu). Nothing is removed; each pair is",
        "marked for whoever reviews it, by rules written in the script:",
    ]
    if "marks" in f:
        mk = f["marks"]
        lines += [
            "",
            "| Mark | Rule | Pairs |",
            "| --- | --- | --- |",
            f"| {MARKS[0]} | that food's name states a state (raw, cooked or dried), its class does not: a case to review that food's class | {mk['A']} |",
            f"| {MARKS[1]} | both names state a state, and they differ (raw against boiled, dried against canned...); a name that states cooking is cooked, whatever else it states | {mk['B']} |",
            f"| {MARKS[2]} | the more general class has {BROAD} or more direct FoodOn subclasses | {mk['C']} |",
            "| none of the three | the rules see no difference; only a person can say whether the two are the same food | " + str(mk["none"]) + " |",
            "",
            "The state words were chosen from the words these pairs' names actually use: NEVO's \"unprepared\" is read as raw",
            "and its \"prepared\" as cooked (a raw dish such as steak tartare is the exception a reviewer will see), canned and",
            "blanched as cooked, and \"fresh\" not at all, as in these names it is either redundant with raw or on a cooked food.",
            "TACO's \"raw\" for legumes and salted fish is the dry product as bought (TACO's raw lentil is NEVO's dried lentil),",
            "so for those foods raw counts as dried too.",
            f"The cut-off for C is a choice. At {', '.join(str(k) for k in BROAD_SENSITIVITY[:-1])} and {BROAD_SENSITIVITY[-1]} subclasses it would mark",
            f"{', '.join(str(mk['broad_at'][k]) for k in BROAD_SENSITIVITY[:-1])} and {mk['broad_at'][BROAD_SENSITIVITY[-1]]} pairs. In these pairs the more general",
            f"classes' counts jump from {mk['below']} to {mk['from']} subclasses, so any cut-off from {mk['below'] + 1} to {mk['from']} marks the same pairs.",
            "",
            "The pairs with their marks, names and classes are in `build/taco_nevo_links/hierarchy_review.csv`.",
        ]
    if (OUT / "comparable_values.tsv").exists():
        cv = read_comparable()
        fixes = json.loads((OUT / "comparable_fixes.json").read_text(encoding="utf-8"))
        now, after = sum(x[2] for x in cv), sum(x[3] for x in cv)
        false_cho = sum(1 for x in cv if "CDNO_0200005" in x[5])
        gained: dict[str, int] = {}
        for x in cv:
            for c in x[4]:
                gained[c] = gained.get(c, 0) + 1
        code_of = {c: code for code, cs in fixes.items() for c in cs}
        lines += [
            "",
            "## Comparable values in the pairs of the same class",
            "",
            f"In the {len(cv)} TACO-NEVO pairs of the same FoodOn class, a value is comparable when both foods have a number for it,",
            "typed with the same CDNO class (Fuseki's nicefood dataset, TACO's NICE-Food export and NICE-Food's NEVO graphs).",
            "With four fixes to NEVO's annotations, each NEVO value of the code taking the CDNO class TACO's values of that",
            "code carry (" + ", ".join(f"{code} {', '.join(cs)}" for code, cs in fixes.items()) + "), replacing NEVO's class where it has one:",
            "",
            "| | Comparable values |",
            "| --- | --- |",
            f"| now, as NICE-Food's graph stands | {now} |",
            f"| of which NEVO's available carbohydrate (CHO) on TACO's total carbohydrate, the same CDNO class for two quantities | {false_cho} |",
            f"| now, without those | {now - false_cho} |",
            f"| with the four fixes | {after} |",
            "",
            "Gained with the fixes, by pairs: " + "; ".join(f"{code_of.get(c, c)} ({c}) {n}" for c, n in sorted(gained.items())) + ". "
            "Tryptophan gains none: no pair has a tryptophan value on both sides. A simulation: nothing in NICE-Food's graph",
            "is changed.",
        ]
    if meta:
        lines += [
            "",
            "## By name",
            "",
            f"Lemay et al. (2026)'s best method, used food to food as in the paper: TACO's {meta['taco_foods']} English names against",
            f"NEVO's {meta['nevo_items']}, by `{meta['model']}` embeddings ({meta['dtype']}). {f['name_pairs']} pairs are each other's most",
            f"similar food. A pair is kept when its similarity is at least {meta['threshold']:.3f}, the lower quartile of the mutual pairs",
            "that already share a class.",
            "",
            "| Mutual pair | Pairs | Kept |",
            "| --- | --- | --- |",
        ]
        lines += [f"| {s} | {a} | {b} |" for s, (a, b) in f["name_by_status"].items()]
        e = f["efsa_in_cases"]
        lines += [
            "",
            f"Of the {f['name_by_status']['different classes'][1]} kept pairs with different classes, {e['taco']} have an EFSA FoodEx2 class on TACO's side only,",
            f"{e['nevo']} on NEVO's side only, {e['both']} on both and {e['neither']} on neither. The first are the same food typed in",
            "FoodEx2's branch on one side and in FoodOn's own on the other, which FoodOn does not connect; the others are",
            "FoodOn's own classes that are not one step apart, such as a frozen and a raw form, or a food and a more general",
            "product two or more steps above it.",
            "",
            "The kept pairs with different classes are cases for a person to look at: one of the two foods may deserve",
            "another class, or the two may be different foods with similar names. The kept pairs whose NEVO food has no",
            "class give TACO's reviewed class as a candidate for it. Both lists are in `build/taco_nevo_links/name_cases.csv`.",
            "They are suggestions, not links: nothing is added to the graph.",
        ]
    if (OUT / "link_sources.tsv").exists() and (OUT / "gemma_matches.tsv").exists():
        s = source_figures()
        run, oc, ref, kinds = s["run"], s["outcomes"], s["reference"], s["gemma_kinds"]
        lines += [
            "",
            "## Every source together, with Vivishwan Dubey's Gemma 4 run",
            "",
            f"Vivishwan Dubey matched TACO's foods to NEVO's on WUR's Anunna cluster (workbook SHA256 `{run['workbook_sha256'][:16]}…`,",
            f"kept in `build/` as it names NEVO's foods). `{run['retrieval']}` retrieves each TACO food's ten most similar NEVO",
            f"items, by English and by bilingual names, and `{run['selection']}` picks one or abstains, given the names and",
            "TACO's food group only, with no FoodOn class and no nutrient. "
            f"Of the {run['foods']} foods: {oc['MATCH']} MATCH, {oc['NO_MATCH']} NO_MATCH, {oc['UNCERTAIN']} UNCERTAIN. "
            + ("A person's review of the matches follows below." if GEMMA_REVIEW.exists() and RELATED_REVIEW.exists()
               else "No person has reviewed the matches yet."),
            "",
            "As the run saw no FoodOn class, the pairs of the same class are an independent reference, though a coarser one",
            f"than a food-to-food match. Of the {ref['foods']} TACO foods with a NEVO food of the same class, {ref['in_top10']} had one among",
            f"their ten candidates; Gemma 4 matched {ref['matched']} of them, {ref['matched_same']} to a NEVO food of the same class and",
            f"{ref['matched'] - ref['matched_same']} to another, and abstained for {ref['abstained']}. Of its {oc['MATCH']} matches, {kinds['same']} are to a NEVO food of the same class,",
            f"{kinds['one step']} one step apart, {kinds['different class']} of a class neither the same nor one step apart (cases for review: the two",
            f"tables may type one food differently) and {kinds['NEVO without a class']} to a NEVO food without a class (TACO's reviewed class is a",
            "candidate for it).",
            "",
            "| Source | Pairs | TACO foods | Comparable values now | With NEVO's four fixes | Pairs with the false carbohydrate comparison |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        lines += [f"| {name} | {v['pairs']} | {v['foods']} | {v['now']} | {v['with_fixes']} | {v['false']} |" for name, v in s["groups"].items()]
        lines += [
            "",
            "Comparable values now leave out the comparison of NEVO's available carbohydrate with TACO's total",
            "carbohydrate, which share one CDNO class. Pairs one step apart are related foods rather than equal ones, so for",
            f"comparing values the group without them is the one to use. {s['unlinked']} of TACO's {len(taco_types())} foods have no NEVO counterpart",
            "from any source.",
        ]
    if GEMMA_REVIEW.exists() and RELATED_REVIEW.exists() and (OUT / "link_sources.tsv").exists():
        rv = review_figures()
        acc = {c: rv["by"][c]["exact"] + rv["by"][c]["generic"] for c in CATEGORIES}
        tot = {lv: sum(rv["by"][c][lv] for c in CATEGORIES) for lv in LEVELS}
        lines += [
            "",
            "## Vitória Maia's review of the Gemma 4 matches (7 December 2026)",
            "",
            f"Each of the {rv['matches']} matches was judged: the same food (exact), the same food that NEVO describes at a more general",
            "level (generic: an average of cuts or varieties, such as lean beef for a named cut), or not (a different",
            "species, cut, composition or preparation). The decisions name NEVO's items, so they stay in `build/`.",
            "",
            "| Gemma 4's match | Matches | Exact | Generic | Not | Accepted |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        lines += [f"| {c} | {sum(rv['by'][c].values())} | {rv['by'][c]['exact']} | {rv['by'][c]['generic']} | {rv['by'][c]['none']} | "
                  f"{100 * acc[c] / sum(rv['by'][c].values()):.1f}% |" for c in CATEGORIES]
        lines += [
            f"| all | {rv['matches']} | {tot['exact']} | {tot['generic']} | {tot['none']} | {100 * (tot['exact'] + tot['generic']) / rv['matches']:.1f}% |",
            "",
            "Where Gemma 4 and the FoodOn classes agree (the same class or one step apart), nearly every match is accepted;",
            "where they disagree, fewer are: agreement between the model and the expert-reviewed classes is a sign of when",
            f"the model can be trusted. Of the {rv['related']} TACO foods linked to NEVO only through FoodOn's hierarchy with no warning mark,",
            f"{rv['related_same']} were judged the same food as a NEVO item.",
            "",
            "| TACO's foods with a NEVO counterpart | Foods | Share |",
            "| --- | --- | --- |",
        ]
        lines += [f"| {name} | {n} | {100 * n / rv['foods']:.1f}% |" for name, n in rv["coverage"]]
        lines += [
            "",
            "Equivalent foods are the exact and the generic ones; foods of the same FoodOn family are related, for queries by",
            "kind of food, not for comparing values.",
        ]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {REPORT}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("hierarchy", help="pairs one step apart in FoodOn's hierarchy (Fuseki's taco_nevo dataset)")
    sub.add_parser("classify", help="mark the pairs one step apart for review; nothing is removed (Fuseki's taco_nevo dataset)")
    sub.add_parser("nutrients", help="comparable values in the pairs of the same class, now and with NEVO's four fixes (Fuseki's nicefood dataset)")
    sub.add_parser("names", help="mutual nearest neighbours by name (the paper's libraries)")
    sub.add_parser("gemma", help="Vivishwan's Gemma 4 matching, codes only (the workbook in build/taco_nevo_links/gemma/)")
    sub.add_parser("sources", help="comparable values for every source of links and their union (Fuseki's nicefood dataset)")
    sub.add_parser("report", help="analysis/taco_nevo_links.md")
    args = parser.parse_args()
    {"hierarchy": hierarchy, "classify": classify, "nutrients": nutrients, "names": names, "gemma": gemma, "sources": sources,
     "report": report}[args.command]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
