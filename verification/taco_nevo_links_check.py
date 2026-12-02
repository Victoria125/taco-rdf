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


def marks_again(again: set[tuple[str, int, str]], taco: dict[int, str], nevo: dict[str, str], taco_names: dict[int, str],
                nevo_names: dict[str, str], label: dict[str, str], parents: dict[str, set[str]]) -> dict[tuple[str, int, str], tuple]:
    """(relation, TACO food, NEVO item) -> (more general class, its direct FOODON subclasses, [A, B, C], bits), the
    subclasses counted from the release read with xml.etree, the side taken from the relation computed again."""
    children: dict[str, int] = {}
    for ps in parents.values():
        for p in ps:
            children[p] = children.get(p, 0) + 1
    out = {}
    for r, t, item in again:
        g_name, g_class = (taco_names[t], taco[t]) if r == "NEVO more specific" else (nevo_names[item], nevo[item])
        bits = (state_bits(g_name), state_bits(label.get(g_class, "")), state_bits(taco_names[t]), state_bits(nevo_names[item]))
        n = children.get(g_class, 0)
        out[(r, t, item)] = (g_class, n, [bits[0] != 0 and bits[1] == 0, bits[2] != 0 and bits[3] != 0 and bits[2] & bits[3] == 0, n >= tl.BROAD], bits)
    return out


VALUE_IRI = re.compile(r"(?:nevonut:([A-Za-z0-9_.\-]+)|<" + re.escape(str(NEVONUT)) + r"([^>]+)>)")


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
                totals: tuple[int, int, int] | None = None, marks: list[tuple] | None = None) -> str:
    """values: the script's per-pair counts; totals: (pairs, now, with fixes) counted again from the files; marks: per
    pair one step apart, the state bits and subclass count computed again, then the script's marks A, B, C."""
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
{values_theorems}{marks_theorems}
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
        again_marks = marks_again(again, taco, nevo, taco_names, nevo_names, label, parents)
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
    facts = [(count_same[n], near[n]) for n in sorted(taco)]
    pair_facts = [(tl.STATUSES.index(st), k) for _, _, _, st, k in pairs]
    value_facts = [(now, after) for _, _, now, after, _, _ in tl.read_comparable()] if (tl.OUT / "comparable_values.tsv").exists() else None
    totals = (COMPARABLE_TOTALS[0], COMPARABLE_TOTALS[1], COMPARABLE_TOTALS[2]) if COMPARABLE_TOTALS else None
    text = certificate(facts, pair_facts, f, value_facts, totals, mark_facts)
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
            mark_mutants = [("a mark B flipped", certificate(facts, pair_facts, f, value_facts, totals, b_flipped)),
                            ("a class's subclasses moved across the cut-off", certificate(facts, pair_facts, f, value_facts, totals, across))]
        with tempfile.TemporaryDirectory() as tmp:
            value_mutant = [(value_facts[0][0], value_facts[0][1] + 1), *value_facts[1:]] if value_facts else None
            for i, (name, mutant) in enumerate([("a food linked by hierarchy only read as sharing a class", certificate(moved, pair_facts, f, value_facts, totals, mark_facts)),
                                                ("a kept flag flipped", certificate(facts, flipped, f, value_facts, totals, mark_facts)),
                                                *([("a comparable value added", certificate(facts, pair_facts, f, value_mutant, totals, mark_facts))] if value_mutant and totals else []),
                                                *mark_mutants]):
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
