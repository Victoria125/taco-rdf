# ruff: noqa: E501
"""Check analysis/taco_nevo_links.md (scripts/taco_nevo_links.py) in independent ways.

1. Pairs of the same class, counted again: TACO's types from alignments.csv read by column position, NEVO's items
   read as verification/foodon_lemay_methods_check.py reads them (NEVO 2023 with rdflib, NEVO 2021 line by line).
2. Pairs one step apart, computed again without Fuseki: FoodOn's asserted hierarchy read from the pinned release
   with Python's XML parser, the query's rules applied in Python. The set of pairs is the SPARQL query's.
3. With the paper's libraries (`--libraries`): the names embedded again; every listed pair is each other's most
   similar food, no such pair is missing, similarities agree to 1e-4, and the threshold and kept flags follow
   from the pairs.
4. The report's figures counted again from the build files; no NEVO name of three words or more is in the report.
5. Lean 4: build/verification/TacoNevoLinks.lean lists, for each TACO food, how many NEVO foods share its class
   and how many are one step apart, and the status and kept flag of each mutual pair; Lean counts them and checks
   the report's figures. Mutants are rejected.
6. Comparable values, read again from the files (see comparable_again).
7. The marks on the pairs one step apart (scripts/taco_nevo_links.py classify), computed again: NEVO's English names
   read again (2023 with rdflib, 2021 line by line), the state words found with a tokenizer of its own, the more
   general class's direct subclasses counted in the release read with xml.etree (not Fuseki), the side taken from
   the pairs computed again in check 2. The report's marks table and cut-offs must agree, and the Lean certificate
   applies the rules to these facts and must give the script's marks. Words ending in -ed that no state group
   takes are printed, so a reviewer can judge what the rules leave out.
8. Vivishwan's Gemma 4 run and every source together: the workbook read again with openpyxl (the script uses
   pandas); each source's pairs taken from checks 1-3 and the workbook; the values of every pair counted again from
   the files (the script asks Fuseki); per pair, the same flags and counts as build/taco_nevo_links/link_sources.tsv;
   the report's source table, unlinked foods and Gemma 4 figures counted again; Lean sums the groups' totals from the
   per-pair facts, and its mutants are rejected.
9. Vitória Maia's review of the Gemma 4 matches: the decisions read by column position; each match's category
   computed again from the pairs of checks 1-2 and NEVO read again; the report's table by category and level and its
   coverage by level counted again; Lean checks the table from the per-match facts, and a mutant is rejected.

    $env:PYTHONPATH = "src"; python verification/taco_nevo_links_check.py
    $env:PYTHONPATH = "src"; <env>/python verification/taco_nevo_links_check.py --libraries
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import re
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from taco_rdf.namespaces import FIO, NEVONUT, OM

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tl = load(ROOT / "scripts" / "taco_nevo_links.py", "taco_nevo_links")
mc = load(ROOT / "verification" / "foodon_lemay_methods_check.py", "foodon_lemay_methods_check")
LEAN_DIR = ROOT / "verification" / "lean"
CERTIFICATE = ROOT / "build" / "verification" / "TacoNevoLinks.lean"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
SUBCLASS = "{http://www.w3.org/2000/01/rdf-schema#}subClassOf"


def by_position(path: Path, delimiter: str = ",") -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh, delimiter=delimiter))


def taco_again() -> dict[int, str]:
    rows = by_position(ROOT / "data" / "alignment" / "alignments.csv")
    h = rows[0]
    return {int(r[h.index("source_key")]): r[h.index("target_iri")].rsplit("/", 1)[-1] for r in rows[1:]
            if r[h.index("source_type")] == "food" and r[h.index("predicate")] == "type"}


def nevo_again() -> dict[str, str]:
    """NEVO item (prefixed name) -> its FoodOn class, '' when none."""
    return {f"{'nevocode21' if g == 0 else 'nevocode23'}:{local}": c for (g, local), c in mc.nevo_again().items()}


def parents_again() -> dict[str, set[str]]:
    """FoodOn class -> its direct named FoodOn superclasses, from every rdfs:subClassOf with an IRI in the release."""
    parents: dict[str, set[str]] = {}
    depth = 0

    def walk(e) -> None:
        s = e.get(f"{RDF}about")
        for p in e:
            if p.tag == SUBCLASS and s and p.get(f"{RDF}resource"):
                o = p.get(f"{RDF}resource")
                if "/FOODON_" in s and "/FOODON_" in o and o != s:
                    parents.setdefault(s.rsplit("/", 1)[1], set()).add(o.rsplit("/", 1)[1])
            for child in p:
                walk(child)

    for event, e in ET.iterparse(ROOT / "data" / "external" / "foodon" / "foodon.owl", events=("start", "end")):
        if event == "start":
            depth += 1
            continue
        depth -= 1
        if depth == 1:
            walk(e)
            e.clear()
    return parents


def hierarchy_again(taco: dict[int, str], nevo: dict[str, str], parents: dict[str, set[str]]) -> set[tuple[str, int, str]]:
    out = set()
    for n, tc in taco.items():
        for item, nc in nevo.items():
            if not nc or nc == tc:
                continue
            if tc in parents.get(nc, set()):
                out.add(("NEVO more specific", n, item))
            if nc in parents.get(tc, set()):
                out.add(("TACO more specific", n, item))
    return out


def nevo_names_again() -> dict[str, str]:
    """NEVO item -> RIVM's English name, read without the script's code: NEVO 2023 with rdflib, NEVO 2021 line by
    line (a subject starts at column 0 and ends at ' .')."""
    from rdflib import Graph, Literal, URIRef
    from rdflib.namespace import RDF as RDF_NS
    from rdflib.namespace import SKOS

    def tail(text: str) -> str:
        return re.split(r"[/#:]", text)[-1]

    out: dict[str, str] = {}
    g = Graph().parse(tl.lm.NEVO_GRAPHS[1])
    for s in g.subjects(RDF_NS.type, URIRef(f"{FIO}FoodItem")):
        en = sorted(str(o) for o in g.objects(s, SKOS.prefLabel) if isinstance(o, Literal) and o.language == "en")
        if en:
            out[f"nevocode23:{tail(str(s))}"] = en[0]
    subject, lines = None, []
    with tl.lm.NEVO_GRAPHS[0].open(encoding="utf-8") as fh:
        for line in fh:
            if subject is None:
                if line[:1].strip() and not line.startswith("@"):
                    subject, lines = line.split(None, 1)[0], [line]
                    if line.rstrip().endswith(" ."):
                        subject = None
                continue
            lines.append(line)
            if line.rstrip().endswith(" ."):
                block = "".join(lines)
                m = re.search(r'skos:prefLabel\s+"((?:[^"\\]|\\.)*)"@en', block)
                if "fio:FoodItem" in block and m:
                    out[f"nevocode21:{tail(subject)}"] = re.sub(r"\\(.)", r"\1", m[1])
                subject = None
    return out


STATE_BIT = (("raw", 1), ("heat", 2), ("dried", 4))  # bits of a name's states, as the Lean certificate takes them


def state_bits(text: str) -> int:
    """The states a name states, as bits, with a tokenizer of its own: accents dropped after NFD decomposition and the
    text split at anything that is not a letter (the script uses NFKD and a regular expression for words)."""
    plain = "".join(ch for ch in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(ch))
    found = {w for w in re.split(r"[^a-z]+", plain) if w}
    groups = {"raw": tl.RAW, "heat": tl.HEAT, "dried": tl.DRIED}
    return sum(bit for name, bit in STATE_BIT if found & groups[name])


def groups_again() -> dict[int, str]:
    """Each TACO food's group, from round 1's reviewed-types.csv read by column position (food number first, group fourth)."""
    rows = by_position(ROOT / "data" / "alignment" / "review" / "round-1" / "reviewed-types.csv")
    assert rows[0][0] == "food_number" and rows[0][3] == "group", rows[0][:4]
    return {int(r[0]): r[3] for r in rows[1:]}


def one_state(bits: int) -> int:
    """One state bit by precedence, written again: cooked (2) over dried (4) over raw (1)."""
    return 2 if bits & 2 else 4 if bits & 4 else 1 if bits & 1 else 0


def taco_bits(name: str, group: str) -> int:
    """A TACO name's state bit, written again: TACO's raw for legumes and salted fish is the dry product as bought."""
    bit = one_state(state_bits(name))
    plain = "".join(ch for ch in unicodedata.normalize("NFD", name.lower()) if not unicodedata.combining(ch))
    salted = "salted" in re.split(r"[^a-z]+", plain)
    if bit == 1 and (group == "Leguminosas e derivados" or (group == "Pescados e frutos do mar" and salted)):
        return 4
    return bit


def marks_again(again: set[tuple[str, int, str]], taco: dict[int, str], nevo: dict[str, str], taco_names: dict[int, str],
                nevo_names: dict[str, str], label: dict[str, str], parents: dict[str, set[str]],
                taco_group: dict[int, str] | None = None) -> dict[tuple[str, int, str], tuple]:
    """(relation, TACO food, NEVO item) -> (more general class, its direct FOODON subclasses, [A, B, C], bits), the
    subclasses counted from the release read with xml.etree, the side taken from the relation computed again."""
    children: dict[str, int] = {}
    for ps in parents.values():
        for p in ps:
            children[p] = children.get(p, 0) + 1
    group = taco_group or {}
    out = {}
    for r, t, item in again:
        tb, nb = taco_bits(taco_names[t], group.get(t, "")), one_state(state_bits(nevo_names[item]))
        g_bits, g_class = (tb, taco[t]) if r == "NEVO more specific" else (nb, nevo[item])
        bits = (g_bits, state_bits(label.get(g_class, "")), tb, nb)
        n = children.get(g_class, 0)
        out[(r, t, item)] = (g_class, n, [bits[0] != 0 and bits[1] == 0, bits[2] != 0 and bits[3] != 0 and bits[2] & bits[3] == 0, n >= tl.BROAD], bits)
    return out


VALUE_IRI = re.compile(r"(?:nevonut:([A-Za-z0-9_.\-]+)|<" + re.escape(str(NEVONUT)) + r"([^>]+)>)")


def values_again() -> tuple[dict[int, set[str]], dict[str, set[str]], dict[str, tuple[str, list[str]]], dict[str, tuple[str, set[str], bool]]]:
    """Read from the files: TACO's export with rdflib (CDNO classes with a number, by food and by NEVO code), NEVO's
    graphs block by block (each item's FoodOn class and value ids; each value's code, CDNO classes and whether it has a
    number)."""
    from rdflib import Graph, URIRef
    from rdflib.namespace import RDF

    fio, om = str(FIO), str(OM)
    g = Graph().parse(ROOT / "build" / "taco_nice_food.ttl")
    taco_vals: dict[int, set[str]] = {}
    taco_codes: dict[str, set[str]] = {}
    for f in g.subjects(RDF.type, URIRef(fio + "FoodItem")):
        n = int(str(f).rstrip("/").rsplit("/", 1)[-1])
        for v in g.objects(f, URIRef(fio + "hasNutritionalValue")):
            if (v, URIRef(om + "hasValue"), None) not in g:
                continue
            code = str(g.value(v, URIRef(fio + "hasNutrient"))).rsplit("#", 1)[-1]
            for c in g.objects(v, RDF.type):
                if "/CDNO_" in str(c):
                    taco_vals.setdefault(n, set()).add(str(c).rsplit("/", 1)[-1])
                    taco_codes.setdefault(code, set()).add(str(c).rsplit("/", 1)[-1])
    items: dict[str, tuple[str, list[str]]] = {}
    values: dict[str, tuple[str, set[str], bool]] = {}
    for path in tl.lm.NEVO_GRAPHS:
        prefix = "nevocode21" if "nevo21" in path.name else "nevocode23"
        block: list[str] = []
        with path.open(encoding="utf-8") as fh:
            for line in [*fh, "\n"]:
                if line.strip():
                    block.append(line)
                    continue
                if not block:
                    continue
                text, block = "".join(block), []
                head = text.split(None, 1)[0]
                if "fio:FoodItem" in text and head.startswith(prefix + ":"):
                    cls = re.findall(r"FOODON_\d{8}", text)
                    items[head] = (cls[0] if cls else "", [a or b for a, b in VALUE_IRI.findall(text.split("fio:hasNutritionalValue", 1)[-1])])
                elif "fio:NutritionalValue" in text:
                    m = VALUE_IRI.match(head)
                    code = VALUE_IRI.search(text.split("fio:hasNutrient", 1)[1])
                    if m and code:
                        values[m[1] or m[2]] = (code[1] or code[2], set(re.findall(r"CDNO_\d+", text)), "om:hasValue" in text)
    return taco_vals, taco_codes, items, values


def gemma_again(path: Path) -> tuple[dict[int, tuple[str, str]], dict[int, list[str]]]:
    """Vivishwan's workbook read with openpyxl, by column header (the script reads it with pandas): each TACO food's
    outcome and chosen NEVO item, and its ten candidates in rank order, as this project's prefixed items."""
    import openpyxl

    def item(candidate: str) -> str:
        year, code = candidate.split(":", 1)
        return f"nevocode{year[-2:]}:{code}"

    wb = openpyxl.load_workbook(path, read_only=True)
    rows = wb["Final_Matches"].iter_rows(values_only=True)
    head = list(next(rows))
    outcome: dict[int, tuple[str, str]] = {}
    for r in rows:
        if r[head.index("taco_id")] is not None:
            chosen = r[head.index("selected_candidate_id")]
            outcome[int(r[head.index("taco_id")])] = (r[head.index("outcome")], item(chosen) if chosen else "")
    rows = wb["Top10_Candidates"].iter_rows(values_only=True)
    head = list(next(rows))
    ranked: dict[int, list[tuple[int, str]]] = {}
    for r in rows:
        if r[head.index("taco_id")] is not None:
            ranked.setdefault(int(r[head.index("taco_id")]), []).append((int(r[head.index("rank")]), item(r[head.index("candidate_id")])))
    wb.close()
    return outcome, {t: [it for _, it in sorted(v)] for t, v in ranked.items()}


# Report groups, written again: the sources a pair must have one of (bits: 1 same class, 2 hierarchy, 4 names, 8 Gemma 4).
LINK_GROUPS = (("same FoodOn class", 1), ("names (kept mutual pairs)", 4), ("Gemma 4", 8), ("all but the hierarchy", 13),
               ("FoodOn hierarchy (one step)", 2), ("all four", 15))


def comparable_again(taco_types_: dict[int, str]) -> dict[tuple[int, str], tuple[set[str], set[tuple[str, str]], bool]]:
    """(TACO food, NEVO item) of the same class -> (TACO's CDNO classes with a number, NEVO's (code, class) values with a
    number as fixed, whether both have a tryptophan value), read from the files: TACO's export with rdflib, NEVO's graphs
    block by block (rdflib writes a blank line between subjects)."""
    from rdflib import Graph, URIRef
    from rdflib.namespace import RDF

    fio, om = str(FIO), str(OM)
    g = Graph().parse(ROOT / "build" / "taco_nice_food.ttl")
    taco_vals: dict[int, set[str]] = {}
    taco_codes: dict[str, set[str]] = {}
    for f in g.subjects(RDF.type, URIRef(fio + "FoodItem")):
        n = int(str(f).rstrip("/").rsplit("/", 1)[-1])
        for v in g.objects(f, URIRef(fio + "hasNutritionalValue")):
            if (v, URIRef(om + "hasValue"), None) not in g:
                continue
            code = str(g.value(v, URIRef(fio + "hasNutrient"))).rsplit("#", 1)[-1]
            for c in g.objects(v, RDF.type):
                if "/CDNO_" in str(c):
                    taco_vals.setdefault(n, set()).add(str(c).rsplit("/", 1)[-1])
                    taco_codes.setdefault(code, set()).add(str(c).rsplit("/", 1)[-1])
    items: dict[str, tuple[str, list[str]]] = {}
    values: dict[str, tuple[str, set[str], bool]] = {}
    for path in tl.lm.NEVO_GRAPHS:
        prefix = "nevocode21" if "nevo21" in path.name else "nevocode23"
        block: list[str] = []
        with path.open(encoding="utf-8") as fh:
            for line in [*fh, "\n"]:
                if line.strip():
                    block.append(line)
                    continue
                if not block:
                    continue
                text, block = "".join(block), []
                head = text.split(None, 1)[0]
                if "fio:FoodItem" in text and head.startswith(prefix + ":"):
                    cls = re.findall(r"FOODON_\d{8}", text)
                    items[head] = (cls[0] if cls else "", [a or b for a, b in VALUE_IRI.findall(text.split("fio:hasNutritionalValue", 1)[-1])])
                elif "fio:NutritionalValue" in text:
                    m = VALUE_IRI.match(head)
                    code = VALUE_IRI.search(text.split("fio:hasNutrient", 1)[1])
                    if m and code:
                        values[m[1] or m[2]] = (code[1] or code[2], set(re.findall(r"CDNO_\d+", text)), "om:hasValue" in text)
    fixes = {code: taco_codes.get(code, set()) for code in tl.FIXED_CODES}
    out = {}
    for n, tc in taco_types_.items():
        for it, (nc, vids) in items.items():
            if nc != tc:
                continue
            vals = [values[v] for v in vids if v in values and values[v][2]]
            plain = {(code, c) for code, cs, _ in vals for c in (cs or {""})}
            trp = any(code == "TRP" for code, _, _ in vals) and bool(taco_vals.get(n, set()) & fixes["TRP"])
            out[(n, it)] = (taco_vals.get(n, set()), plain, trp)
    COMPARABLE_FIXES.update(fixes)
    return out


COMPARABLE_FIXES: dict[str, set[str]] = {}
COMPARABLE_TOTALS: list[int] = []  # (pairs, now, with fixes), counted again from the files


def classes_both(taco_cs: set[str], nevo_vals: set[tuple[str, str]], fixes: dict[str, set[str]] | None) -> set[str]:
    nevo_cs: set[str] = set()
    for code, c in nevo_vals:
        if fixes is not None and code in fixes:
            nevo_cs |= fixes[code]
        elif c:
            nevo_cs.add(c)
    return taco_cs & nevo_cs


def lean(path: Path) -> bool:
    return subprocess.run(["lean", str(path)], cwd=LEAN_DIR, capture_output=True).returncode == 0


def certificate(foods: list[tuple[int, int]], pairs: list[tuple[int, bool]], f: dict, values: list[tuple[int, int]] | None = None,
                totals: tuple[int, int, int] | None = None, marks: list[tuple] | None = None, links: tuple | None = None,
                review: tuple | None = None) -> str:
    """values: the script's per-pair counts; totals: (pairs, now, with fixes) counted again from the files; marks: per
    pair one step apart, the state bits and subclass count computed again, then the script's marks A, B, C; links:
    every pair any source links (sources as bits, values counted again) and the report's totals per group."""
    links_theorems = ""
    if links is not None:
        lf, lt = links
        ll = ",\n  ".join(f"⟨{m}, {a}, {b}, {str(c).lower()}⟩" for m, a, b, c in lf)
        masks = [m for _, m in LINK_GROUPS]
        expected = [[t[0], t[2], t[3], t[4]] for t in lt]
        links_theorems = f"""
/-- Every pair any source links, counted again from the files: its sources (bits: 1 same FoodOn class, 2 hierarchy,
4 names, 8 Gemma 4), the comparable values now without the false carbohydrate comparison, with NEVO's four fixes,
and whether it has that false comparison. The totals are the report's. -/
structure Link where
  src : Nat
  now : Nat
  fixed : Nat
  falseCho : Bool

def links : List Link := [
  {ll}]

def linkGroup (m : Nat) : List Link := links.filter (fun l => (l.src &&& m) != 0)

/-- Per group of sources, in the report's order: pairs, comparable values now, with the fixes, false comparisons. -/
theorem link_groups : ({masks} : List Nat).map (fun m => [(linkGroup m).length, ((linkGroup m).map (·.now)).foldl (· + ·) 0,
    ((linkGroup m).map (·.fixed)).foldl (· + ·) 0, ((linkGroup m).filter (·.falseCho)).length]) = {expected} := by decide +kernel
"""
    review_theorems = ""
    if review is not None:
        rf, rt = review
        rl = ", ".join(f"({c}, {lv})" for c, lv in rf)
        review_theorems = f"""
/-- Vitória Maia's review of Gemma 4's matches, read again: each match's category (0 same FoodOn class, 1 one step
apart, 2 NEVO food without a class, 3 different class, computed again) and level (0 exact, 1 generic, 2 not). The
table is the report's: per category, the exact, generic and rejected matches. -/
def review : List (Prod Nat Nat) := [{rl}]
theorem review_table : (List.range 4).map (fun c => (List.range 3).map (fun l => (review.filter (fun p => p.1 == c && p.2 == l)).length)) =
    {rt} := by decide +kernel
"""
    marks_theorems = ""
    if marks is not None and "marks" in f:
        ml = ",\n  ".join(f"⟨{g}, {gc}, {t}, {n}, {ch}, {str(a).lower()}, {str(b).lower()}, {str(c).lower()}⟩" for g, gc, t, n, ch, a, b, c in marks)
        mk = f["marks"]
        cuts = list(tl.BROAD_SENSITIVITY)
        marks_theorems = f"""
/-- One pair one step apart: the states stated (bits: raw 1, cooked 2, dried 4) by the more general food's name, by
its class's label, by TACO's name and by NEVO's name, and the more general class's direct FoodOn subclasses, all
computed again by the checker; then the marks A, B, C the script wrote. -/
structure Mark where
  gname : Nat
  gclass : Nat
  taco : Nat
  nevo : Nat
  children : Nat
  a : Bool
  b : Bool
  c : Bool

def marks : List Mark := [
  {ml}]

/-- The script's marks are the report's rules applied to the facts computed again: A, the more general food's name
states a state and its class's label none; B, both names state one and none in common; C, {tl.BROAD} or more subclasses. -/
theorem marks_follow_rules : marks.all (fun m =>
    m.a == (m.gname != 0 && m.gclass == 0) &&
    m.b == (m.taco != 0 && m.nevo != 0 && (m.taco &&& m.nevo) == 0) &&
    m.c == decide ({tl.BROAD} ≤ m.children)) = true := by decide +kernel
theorem marks_pairs : marks.length = {f['hierarchy_pairs']} := by decide +kernel
theorem marks_counts : [(marks.filter (·.a)).length, (marks.filter (·.b)).length, (marks.filter (·.c)).length,
    (marks.filter (fun m => !(m.a || m.b || m.c))).length] = [{mk['A']}, {mk['B']}, {mk['C']}, {mk['none']}] := by decide +kernel
theorem broad_cut_offs : ({cuts} : List Nat).map (fun k => (marks.filter (k ≤ ·.children)).length) = {[mk['broad_at'][k] for k in cuts]} := by decide +kernel
"""
    vl = ", ".join(f"({a}, {b})" for a, b in (values or []))
    values_theorems = f"""
/-- Per pair of the same class (the script's counts): CDNO classes with a number on both sides now, and with NEVO's four
fixes. The totals are those counted again from the files. -/
def comparable : List (Prod Nat Nat) := [{vl}]
theorem comparable_pairs : comparable.length = {totals[0]} := by decide +kernel
theorem comparable_now : (comparable.map (·.1)).foldl (· + ·) 0 = {totals[1]} := by decide +kernel
theorem comparable_with_fixes : (comparable.map (·.2)).foldl (· + ·) 0 = {totals[2]} := by decide +kernel
""" if values is not None and totals is not None else ""
    fl = ",\n  ".join(f"⟨{a}, {b}⟩" for a, b in foods)
    pl = ",\n  ".join(f"⟨{s}, {str(k).lower()}⟩" for s, k in pairs) or ""
    by = [f["name_by_status"][s] for s in tl.STATUSES] if "name_by_status" in f else []
    return f"""/-! Generated by verification/taco_nevo_links_check.py (facts only: no NEVO name or code). -/
namespace TacoNevoLinks

/-- One TACO food: NEVO foods of its class, and NEVO foods one step apart in FoodOn's hierarchy. -/
structure Food where
  same : Nat
  near : Nat

/-- One mutual nearest pair by name: its status (0 same class, 1 one step apart, 2 different classes, 3 NEVO
food without a class) and whether it is at least as similar as the threshold. -/
structure Pair where
  status : Nat
  kept : Bool

def foods : List Food := [
  {fl}]
def pairs : List Pair := [
  {pl}]

theorem taco_foods : foods.length = 597 := by decide +kernel
theorem same_pairs : (foods.map (·.same)).foldl (· + ·) 0 = {f['same_pairs']} := by decide +kernel
theorem near_pairs : (foods.map (·.near)).foldl (· + ·) 0 = {f['hierarchy_pairs']} := by decide +kernel
theorem same_foods : (foods.filter (0 < ·.same)).length = {f['same_foods']} := by decide +kernel
theorem near_foods : (foods.filter (0 < ·.near)).length = {f['hierarchy_foods']} := by decide +kernel
theorem new_by_near : (foods.filter (fun x => x.same == 0 && 0 < x.near)).length = {f['hierarchy_new_foods']} := by decide +kernel
theorem linked_foods : (foods.filter (fun x => 0 < x.same || 0 < x.near)).length = {f['linked_foods']} := by decide +kernel
theorem by_status : (List.range 4).map (fun s => [(pairs.filter (·.status == s)).length, (pairs.filter (fun p => p.status == s && p.kept)).length]) = {by} := by decide +kernel
{values_theorems}{marks_theorems}{links_theorems}{review_theorems}
end TacoNevoLinks
"""


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--libraries", action="store_true", help="also embed the names again (the paper's libraries)")
    args = p.parse_args()
    problems: list[str] = []
    taco, nevo = taco_again(), nevo_again()
    script_taco, script_nevo = tl.taco_types(), {i.item: i.foodon for i in tl.lm.read_nevo()}
    if taco != script_taco or nevo != script_nevo:
        problems.append("1. TACO's types or NEVO's items read again differ from the script's")
    same = {(n, i) for n, tc in taco.items() for i, nc in nevo.items() if nc == tc}
    print(f"1. read again: {len(taco)} TACO foods, {len(nevo)} NEVO items; {len(same)} pairs of the same class, {len({n for n, _ in same})} TACO foods")
    parents = parents_again()
    again = hierarchy_again(taco, nevo, parents)
    sparql_pairs = {(r, t, i) for r, t, _, i, _ in tl.read_hierarchy()}
    if again != sparql_pairs:
        problems.append(f"2. one step apart: computed again {len(again)}, the SPARQL query {len(sparql_pairs)}; only here {sorted(again - sparql_pairs)[:3]}, only in SPARQL {sorted(sparql_pairs - again)[:3]}")
    print(f"2. FoodOn's hierarchy read again with xml.etree ({sum(len(v) for v in parents.values())} direct FOODON edges): {len(again)} pairs one step apart; the SPARQL query gives {len(sparql_pairs)}; {'the same set' if again == sparql_pairs else 'DIFFERENT'}")
    pairs = tl.read_name_pairs()
    if args.libraries:
        model, _ = tl.lm.gte_large()
        names, items = tl.taco_names(), tl.lm.read_nevo()
        foods = sorted(taco)
        et = model.encode([names[n] for n in foods], normalize_embeddings=True, batch_size=64)
        en = model.encode([i.name_en for i in items], normalize_embeddings=True, batch_size=64)
        sim = et @ en.T
        mutual = {(foods[a], items[j].item): float(sim[a, j]) for a, j in enumerate(sim.argmax(axis=1)) if int(sim[:, j].argmax()) == a}
        listed = {(n, i): s for n, i, s, _, _ in pairs}
        off = [k for k in mutual if k in listed and abs(mutual[k] - listed[k]) > 1e-4]
        if set(mutual) != set(listed) or off:
            problems.append(f"3. mutual pairs embedded again {len(mutual)}, listed {len(listed)}; similarities off for {len(off)}")
        print(f"3. names embedded again: {len(mutual)} mutual pairs (listed {len(listed)}); similarities off by more than 1e-4: {len(off)}")
    same_sims = sorted(s for _, _, s, st, _ in pairs if st == "same class")
    import statistics

    threshold = statistics.quantiles(same_sims, n=4, method="inclusive")[0] if len(same_sims) > 1 else 1.0
    wrong_kept = [(n, i) for n, i, s, _, k in pairs if k != (s >= threshold - 1e-9)]
    wrong_status = [(n, i) for n, i, _, st, _ in pairs if st != ("same class" if taco[n] == nevo[i] else "one step apart" if any((r, n, i) in sparql_pairs for r in ("NEVO more specific", "TACO more specific")) else "NEVO food without a class" if not nevo[i] else "different classes")]
    if wrong_kept or wrong_status:
        problems.append(f"3. kept flags wrong for {len(wrong_kept)}, statuses wrong for {len(wrong_status)}")
    print(f"3. threshold recomputed {threshold:.4f}; kept flags wrong {len(wrong_kept)}; statuses wrong {len(wrong_status)}")
    f = tl.figures()
    near = {n: 0 for n in taco}
    for _, t, _ in again:
        near[t] += 1
    count_same = {n: 0 for n in taco}
    for n, _ in same:
        count_same[n] += 1
    expected = {"same_pairs": len(same), "same_foods": sum(1 for v in count_same.values() if v), "hierarchy_pairs": len(again),
                "hierarchy_foods": sum(1 for v in near.values() if v), "hierarchy_new_foods": sum(1 for n in taco if near[n] and not count_same[n]),
                "linked_foods": sum(1 for n in taco if near[n] or count_same[n])}
    if any(f[k] != v for k, v in expected.items()):
        problems.append(f"4. the script's figures {f} differ from the count again {expected}")
    report = tl.REPORT.read_text(encoding="utf-8")
    rows = re.findall(r"^\| (the same class|classes one step apart \(queries[^|]*) \| (\d+) \| (\d+)", report, re.M)
    if [(int(a), int(b)) for _, a, b in rows] != [(expected["same_pairs"], expected["same_foods"]), (expected["hierarchy_pairs"], expected["hierarchy_foods"])]:
        problems.append(f"4. the report's link table {rows} differs from the count again")
    status_rows = {s: [int(a), int(b)] for s, a, b in re.findall(r"^\| (same class|one step apart|different classes|NEVO food without a class) \| (\d+) \| (\d+) \|", report, re.M)}
    if "name_by_status" in f and status_rows != f["name_by_status"]:
        problems.append(f"4. the report's name table {status_rows} differs from {f['name_by_status']}")
    label = {r[0]: r[1] for r in by_position(ROOT / "ontology" / "imports" / "foodon-classes.tsv", "\t") if len(r) == 2 and r[0].startswith("FOODON_")}
    kept_diff = [(n, i) for n, i, _, st, k in pairs if k and st == "different classes"]
    side = {"taco": 0, "nevo": 0, "both": 0, "neither": 0}
    for n, i in kept_diff:
        a, b = "(efsa foodex2)" in label.get(taco[n], "").lower(), "(efsa foodex2)" in label.get(nevo[i], "").lower()
        side["both" if a and b else "taco" if a else "nevo" if b else "neither"] += 1
    m = re.search(r"different classes, (\d+) have an EFSA FoodEx2 class on TACO's side only,\s*(\d+) on NEVO's side only, (\d+) on both and (\d+) on neither", report)
    if not m or [int(x) for x in m.groups()] != [side[k] for k in ("taco", "nevo", "both", "neither")]:
        problems.append(f"4. the report's EFSA count {m.groups() if m else None} differs from the count again {side}")
    print(f"4. EFSA FoodEx2 in the kept pairs with different classes, counted again: {side}")
    leaked = [i.name_en for i in tl.lm.read_nevo() if len(i.name_en.split()) >= 3 and i.name_en in report]
    if leaked:
        problems.append(f"4. {len(leaked)} NEVO names in the report")
    print(f"4. counted again {expected}; the report's tables agree: {not any(p.startswith('4.') for p in problems)}; NEVO names in the report {len(leaked)}")
    if (tl.OUT / "comparable_values.tsv").exists():
        again_values = comparable_again(taco)
        script_values = {(n, it): (now, after, set(g), set(lo)) for n, it, now, after, g, lo in tl.read_comparable()}
        mism = []
        for k, (tcs, nvals, _) in again_values.items():
            now, after = classes_both(tcs, nvals, None), classes_both(tcs, nvals, COMPARABLE_FIXES)
            if script_values.get(k) != (len(now), len(after), after - now, now - after):
                mism.append(k)
        if set(again_values) != set(script_values) or mism:
            problems.append(f"6. comparable values: read again {len(again_values)} pairs, the script {len(script_values)}; per-pair differences {len(mism)}, first {mism[:3]}")
        tot_now = sum(len(classes_both(t, v, None)) for t, v, _ in again_values.values())
        tot_after = sum(len(classes_both(t, v, COMPARABLE_FIXES)) for t, v, _ in again_values.values())
        false_cho = sum(1 for t, v, _ in again_values.values() if "CDNO_0200005" in classes_both(t, v, None) and ("CHO", "CDNO_0200005") in v)
        trp_both = sum(1 for *_, trp in again_values.values() if trp)
        COMPARABLE_TOTALS[:] = [len(again_values), tot_now, tot_after]
        print(f"6. comparable values read again from the files (TACO's export with rdflib, NEVO block by block): {len(again_values)} pairs, "
              f"{tot_now} now ({false_cho} of them NEVO's CHO on TACO's total carbohydrate class), {tot_after} with the fixes; "
              f"per-pair differences from the script {len(mism)}; pairs where both have a tryptophan value {trp_both}")
    mark_facts = None
    if (tl.OUT / "hierarchy_marks.tsv").exists():
        rows_n = by_position(tl.FOOD_NAMES_EN)
        taco_names = {int(r[rows_n[0].index("food_number")]): r[rows_n[0].index("name_en")] for r in rows_n[1:]}
        nevo_names = nevo_names_again()
        if nevo_names != {i.item: i.name_en for i in tl.lm.read_nevo()}:
            problems.append("7. NEVO's English names read again differ from the script's")
        again_marks = marks_again(again, taco, nevo, taco_names, nevo_names, label, parents, groups_again())
        script_marks = {(r, t, it): (g, n, m) for r, t, it, g, n, m in tl.read_marks()}
        differ = sorted(k for k in set(again_marks) | set(script_marks) if k not in again_marks or k not in script_marks or again_marks[k][:3] != script_marks[k])
        if differ:
            problems.append(f"7. marks computed again differ from the script's for {len(differ)} pairs, first {differ[:3]}")
        counted = {"A": sum(1 for v in again_marks.values() if v[2][0]), "B": sum(1 for v in again_marks.values() if v[2][1]),
                   "C": sum(1 for v in again_marks.values() if v[2][2]), "none": sum(1 for v in again_marks.values() if not any(v[2]))}
        broad_at = [sum(1 for v in again_marks.values() if v[1] >= k) for k in tl.BROAD_SENSITIVITY]
        in_report = {k: int(n) for k, n in re.findall(r"^\| ([ABC]): [^|]*\| [^|]*\| (\d+) \|$", report, re.M)}
        none_row = re.search(r"^\| none of the three \| [^|]*\| (\d+) \|$", report, re.M)
        if none_row:
            in_report["none"] = int(none_row[1])
        sens = re.search(r"it would mark\s+(\d+), (\d+) and (\d+) pairs", report)
        counts_seen = sorted({v[1] for v in again_marks.values()})
        gap = (max((n for n in counts_seen if n < tl.BROAD), default=0), min((n for n in counts_seen if n >= tl.BROAD), default=tl.BROAD))
        gap_text = re.search(r"jump from (\d+) to (\d+) subclasses", report)
        if in_report != counted or not sens or [int(x) for x in sens.groups()] != broad_at or not gap_text or (int(gap_text[1]), int(gap_text[2])) != gap:
            problems.append(f"7. the report's marks {in_report}, cut-offs {sens.groups() if sens else None} and gap {gap_text.groups() if gap_text else None} "
                            f"differ from the count again {counted} {broad_at} {gap}")
        left: dict[str, int] = {}
        for _, t, it in again:
            for name in (taco_names[t], nevo_names[it]):
                for w in re.split(r"[^a-z]+", name.lower()):
                    if w.endswith("ed") and w not in tl.RAW | tl.HEAT | tl.DRIED:
                        left[w] = left.get(w, 0) + 1
        print(f"7. marks computed again (names read again, subclasses from xml.etree, own tokenizer): {counted}; differing from the script {len(differ)}; "
              f"C at {tl.BROAD_SENSITIVITY} subclasses: {broad_at}; the report agrees: {not any(p.startswith('7.') for p in problems)}")
        print(f"   words ending in -ed that no state group takes, for a reviewer to judge: {', '.join(f'{w} {n}' for w, n in sorted(left.items()))}")
        mark_facts = [(*again_marks[k][3], again_marks[k][1], *script_marks[k][2]) for k in sorted(again_marks) if k in script_marks]
    link_cert = None
    review_cert = None
    if (tl.OUT / "link_sources.tsv").exists() and (tl.OUT / "gemma_matches.tsv").exists():
        outcome, ranked = gemma_again(tl.GEMMA_WORKBOOK)
        if outcome != {t: (o, it) for t, o, it in tl.read_gemma()} or ranked != tl.read_gemma_top10():
            problems.append("8. Vivishwan's workbook read again with openpyxl differs from the script's gemma files")
        by_bit = {1: set(same), 2: {(t, i) for _, t, i in again}, 4: {(n, i) for n, i, _, _, k in pairs if k},
                  8: {(t, it) for t, (o, it) in outcome.items() if o == "MATCH"}}
        union = set().union(*by_bit.values())
        taco_vals, taco_codes, items, values = values_again()
        fixes = {code: taco_codes.get(code, set()) for code in tl.FIXED_CODES}
        script_rows = {(t, it): (flags, now, fx, fc) for t, it, flags, now, fx, fc in tl.read_sources()}
        link_facts, differ = [], []
        for t, it in sorted(union):
            vals = [values[v] for v in items.get(it, ("", []))[1] if v in values and values[v][2]]
            plain = {(code, c) for code, cs, _ in vals for c in (cs or {""})}
            now = classes_both(taco_vals.get(t, set()), plain, None)
            fixed = classes_both(taco_vals.get(t, set()), plain, fixes)
            false_cho = "CDNO_0200005" in now and ("CHO", "CDNO_0200005") in plain
            mask = sum(b for b, s in by_bit.items() if (t, it) in s)
            if script_rows.get((t, it)) != ([bool(mask & b) for b in (1, 2, 4, 8)], len(now), len(fixed), false_cho):
                differ.append((t, it))
            link_facts.append((mask, len(now) - false_cho, len(fixed), false_cho, t))
        if set(script_rows) != union or differ:
            problems.append(f"8. link sources: {len(union)} pairs again, the script {len(script_rows)}; per-pair differences {len(differ)}, first {differ[:3]}")
        counted = {}
        for name, m in LINK_GROUPS:
            sel = [x for x in link_facts if x[0] & m]
            counted[name] = [len(sel), len({x[4] for x in sel}), sum(x[1] for x in sel), sum(x[2] for x in sel), sum(x[3] for x in sel)]
        said = {name: [int(a), int(b), int(c), int(d), int(e)] for name, a, b, c, d, e in re.findall(
            r"^\| (same FoodOn class|names \(kept mutual pairs\)|Gemma 4|all but the hierarchy|FoodOn hierarchy \(one step\)|all four) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \|$", report, re.M)}
        if said != counted:
            problems.append(f"8. the report's source table {said} differs from the count again {counted}")
        un = re.search(r"(\d+) of TACO's (\d+) foods have no NEVO counterpart", report)
        if not un or (int(un[1]), int(un[2])) != (len(taco) - counted["all four"][1], len(taco)):
            problems.append(f"8. the report's unlinked foods {un.groups() if un else None}; counted {len(taco) - counted['all four'][1]}")
        same_by: dict[int, set[str]] = {}
        for n, i in same:
            same_by.setdefault(n, set()).add(i)
        chosen = {t: it for t, (o, it) in outcome.items() if o == "MATCH"}
        kinds = Counter("same" if it in same_by.get(t, set()) else "step" if (t, it) in by_bit[2] else "untyped" if not nevo.get(it) else "different"
                        for t, it in chosen.items())
        oc = Counter(o for o, _ in outcome.values())
        ref = [len(same_by), sum(1 for t in same_by if same_by[t] & set(ranked.get(t, []))), sum(1 for t in same_by if t in chosen),
               sum(1 for t in same_by if chosen.get(t) in same_by[t]), sum(1 for t in same_by if t in chosen and chosen[t] not in same_by[t]),
               sum(1 for t in same_by if t not in chosen)]
        want = [oc["MATCH"], oc["NO_MATCH"], oc["UNCERTAIN"], *ref, oc["MATCH"], kinds["same"], kinds["step"], kinds["different"], kinds["untyped"]]
        m = re.search(r"Of the \d+ foods: (\d+) MATCH, (\d+) NO_MATCH, (\d+) UNCERTAIN[\s\S]*?Of the (\d+) TACO foods with a NEVO food of the same class, (\d+) had one among\s+"
                      r"their ten candidates; Gemma 4 matched (\d+) of them, (\d+) to a NEVO food of the same class and\s+(\d+) to another, and abstained for (\d+)\. "
                      r"Of its (\d+) matches, (\d+) are to a NEVO food of the same class,\s+(\d+) one step apart, (\d+) of a class[\s\S]*?and (\d+) to a NEVO food without a class", report)
        if not m or [int(x) for x in m.groups()] != want:
            problems.append(f"8. the report's Gemma 4 figures {m.groups() if m else None}; counted {want}")
        print(f"8. Gemma 4 and every source, counted again (workbook with openpyxl, sources from checks 1-3, values from the files): "
              f"{len(union)} pairs, per-pair differences from the script {len(differ)}; groups {counted}; Gemma outcomes {dict(oc)}; "
              f"against the same-class foods {ref}; its matches {dict(kinds)}; the report agrees: {not any(p.startswith('8.') for p in problems)}")
        link_cert = ([x[:4] for x in link_facts], [said.get(name, counted[name]) for name, _ in LINK_GROUPS])
        if tl.GEMMA_REVIEW.exists() and tl.RELATED_REVIEW.exists():
            rows_r = by_position(tl.GEMMA_REVIEW)
            hr = rows_r[0]
            cats = ("same FoodOn class", "FoodOn classes one step apart", "NEVO food without a FoodOn class", "different FoodOn class")
            levels = ("exact", "generic", "none")
            review_facts, wrong_cat = [], []
            for r in rows_r[1:]:
                t = int(r[hr.index("taco_id")])
                year, code = r[hr.index("selected_candidate_id")].split(":", 1)
                it = f"nevocode{year[-2:]}:{code}"
                cat = 0 if (t, it) in by_bit[1] else 1 if (t, it) in by_bit[2] else 2 if not nevo.get(it) else 3
                if cats[cat] != r[hr.index("category")]:
                    wrong_cat.append(t)
                review_facts.append((cat, levels.index(r[hr.index("level")])))
            if len(review_facts) != len(chosen) or wrong_cat:
                problems.append(f"9. review: {len(review_facts)} decisions for {len(chosen)} matches; categories computed again differ for {len(wrong_cat)}, first {wrong_cat[:3]}")
            rows_p = by_position(tl.RELATED_REVIEW)
            hp = rows_p[0]
            related_same = {int(r[hp.index("taco_id")]) for r in rows_p[1:] if r[hp.index("same_food")] == "YES"}
            exact = {int(r[hr.index("taco_id")]) for r in rows_r[1:] if r[hr.index("level")] == "exact"} | related_same
            generic = {int(r[hr.index("taco_id")]) for r in rows_r[1:] if r[hr.index("level")] == "generic"} - exact
            acc_f = exact | generic
            same_f = {n for n, _ in by_bit[1]}
            names_f = {n for n, _ in by_bit[4]}
            fam_f = {t for t, _ in by_bit[2]}
            cov = [len(exact), len(acc_f), len(acc_f | same_f), len(acc_f | same_f | names_f), len(acc_f | same_f | names_f | fam_f)]
            table = [[sum(1 for c, lv in review_facts if c == k and lv == j) for j in range(3)] for k in range(4)]
            said_t = {name: [int(a), int(b), int(c), int(d)] for name, a, b, c, d in re.findall(
                r"^\| (same FoodOn class|FoodOn classes one step apart|NEVO food without a FoodOn class|different FoodOn class) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| [\d.]+% \|$", report, re.M)}
            want_t = {cats[k]: [sum(table[k]), *table[k]] for k in range(4)}
            said_c = [int(n) for n in re.findall(r"^\| (?:exact \(reviewed\)|exact or generic \(reviewed\)|and the same FoodOn class, not reviewed food to food|"
                                                 r"and kept name pairs, not reviewed|and the same FoodOn family \(related, not equivalent\)) \| (\d+) \| [\d.]+% \|$", report, re.M)]
            if said_t != want_t or said_c != cov:
                problems.append(f"9. the report's review table {said_t} or coverage {said_c} differs from the count again {want_t} {cov}")
            print(f"9. review counted again (decisions read by position, categories computed again from checks 1-2): by category and level {want_t}; "
                  f"coverage {cov}; the report agrees: {not any(p.startswith('9.') for p in problems)}")
            review_cert = (review_facts, [said_t.get(cats[k], want_t[cats[k]])[1:] for k in range(4)])
    facts = [(count_same[n], near[n]) for n in sorted(taco)]
    pair_facts = [(tl.STATUSES.index(st), k) for _, _, _, st, k in pairs]
    value_facts = [(now, after) for _, _, now, after, _, _ in tl.read_comparable()] if (tl.OUT / "comparable_values.tsv").exists() else None
    totals = (COMPARABLE_TOTALS[0], COMPARABLE_TOTALS[1], COMPARABLE_TOTALS[2]) if COMPARABLE_TOTALS else None

    def cert(facts_=facts, pairs_=pair_facts, values_=value_facts, marks_=mark_facts, links_=link_cert, review_=review_cert) -> str:
        return certificate(facts_, pairs_, f, values_, totals, marks_, links_, review_)

    text = cert()
    mc.write_lean(CERTIFICATE, text)
    if not lean(CERTIFICATE):
        problems.append("5. Lean rejected the certificate")
    else:
        print("5. Lean: the certificate checks; mutants:")
        first_near_only = next(k for k, (a, b) in enumerate(facts) if a == 0 and b > 0)
        moved = list(facts)
        moved[first_near_only] = (1, facts[first_near_only][1])
        flipped = list(pair_facts)
        flipped[0] = (pair_facts[0][0], not pair_facts[0][1])
        mark_mutants = []
        if mark_facts:
            m0 = mark_facts[0]
            b_flipped = [(*m0[:6], not m0[6], m0[7]), *mark_facts[1:]]
            across = [(*m0[:4], 0 if m0[4] >= tl.BROAD else tl.BROAD, *m0[5:]), *mark_facts[1:]]
            mark_mutants = [("a mark B flipped", cert(marks_=b_flipped)),
                            ("a class's subclasses moved across the cut-off", cert(marks_=across))]
        link_mutants = []
        if link_cert:
            lf, lt = link_cert
            g = next(k for k, x in enumerate(lf) if x[0] & 8)
            link_mutants = [("a link's comparable value with the fixes added", cert(links_=([(lf[0][0], lf[0][1], lf[0][2] + 1, lf[0][3]), *lf[1:]], lt))),
                            ("a Gemma 4 match taken away", cert(links_=([*lf[:g], (lf[g][0] - 8, *lf[g][1:]), *lf[g + 1:]], lt)))]
        if review_cert:
            rf, rt = review_cert
            link_mutants.append(("a rejected match read as accepted", cert(review_=([*[(c, 0 if lv == 2 else lv) for c, lv in rf[:1]], *rf[1:]]
                                                                                    if rf[0][1] == 2 else [(rf[0][0], 2), *rf[1:]], rt))))
        with tempfile.TemporaryDirectory() as tmp:
            value_mutant = [(value_facts[0][0], value_facts[0][1] + 1), *value_facts[1:]] if value_facts else None
            for i, (name, mutant) in enumerate([("a food linked by hierarchy only read as sharing a class", cert(facts_=moved)),
                                                ("a kept flag flipped", cert(pairs_=flipped)),
                                                *([("a comparable value added", cert(values_=value_mutant))] if value_mutant and totals else []),
                                                *mark_mutants, *link_mutants]):
                path = Path(tmp) / f"Links{i}.lean"
                mc.write_lean(path, mutant)
                if lean(path):
                    problems.append(f"5. Lean accepted the mutant '{name}'")
                else:
                    print(f"   Lean rejected the mutant '{name}'")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
