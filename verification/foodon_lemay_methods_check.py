# ruff: noqa: E501
"""Check analysis/foodon_lemay_methods.md (scripts/foodon_lemay_methods.py) in independent ways.

1. The ground truth read again: reviewed-types.csv with csv.reader by column position, the groups from the
   adjudication files instead of the consolidated sheet name (adjudication.csv holds the disagreements,
   adjudication-all.csv every adjudicated food), and the English names by position. They are the script's.
2. Counted again: the results in build/lemay_methods read with csv.reader by position; the hits of each method,
   by group, and the embeddings' top-K counts are the per-food table's and the report's.
3. With the paper's libraries (`--libraries`, in their environment): each best match is at least as similar as the
   reviewed class (fuzz.ratio and TF-IDF cosine computed afresh); the embeddings, computed afresh for the names,
   each first match and each reviewed class, give the saved scores, and the reviewed class's rank is consistent
   with them (above the 100th score when outside the top 100).
4. Lean 4: build/verification/FoodOnLemayMethods.lean lists, for each food, its group, which methods found its
   class and the rank of its class; Lean counts the hits and top-K figures and checks them against the report.
   Its mutants are rejected.
5. Mutants: the counts of check 2 change when a food's reviewed class is changed, and when a rank moves past K.
6. NICE-Food's set-up (after `nice-food`): FoodOn read again with the standard library's XML parser instead of
   rdflib gives the same classes under food product, with the same first label, definition, parents and JSON text.
7. Its counts: the ranks in build/lemay_methods/setups_top100.tsv, read by position, give the report's set-up
   table and the per-food table's columns, and no food whose reviewed class is outside food product (by check 6's
   reading) is found by a filtered set-up. Lean (check 4) proves the same counts and that last property, and
   rejects a mutant in which such a food is found.
8. The English name versions (after `names-variants`): the version that is now published (data/labels) reproduces
   check 2's results food by food; the 'name changed' flags are the difference from the names as reviewed (the
   round's frozen copy); where a version leaves a name as it is, fuzzy
   and the embeddings give the current result (TF-IDF need not: its weights come from all the names together);
   the report's table is the count again. Lean (build/verification/FoodOnNameVersions.lean) proves the counts and
   that property, and rejects two mutants.
9. NEVO (after `nevo`): NICE-Food's NEVO items read again (NEVO 2023 with rdflib, NEVO 2021 line by line) are the
   script's, with the same FoodOn classes; the ranks in nevo_ranks.tsv, read by position, give the report's NEVO
   table; a class a set-up's targets do not hold (food product as check 6 reads FoodOn) is never found by it; no NEVO
   name of three words or more is in the committed report or table. Lean (build/verification/FoodOnNevo.lean,
   facts only) proves the counts and that property, and rejects two mutants.

    $env:PYTHONPATH = "src"; python verification/foodon_lemay_methods_check.py
    $env:PYTHONPATH = "src"; <env>/python verification/foodon_lemay_methods_check.py --libraries
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from taco_rdf.namespaces import FIO

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lm = load("foodon_lemay_methods")
LEAN_DIR = ROOT / "verification" / "lean"
CERTIFICATE = ROOT / "build" / "verification" / "FoodOnLemayMethods.lean"
GROUPS = ("agreed", "disagreement", "reviewed agreement")
METHODS = ("fuzzy", "tfidf", "embedding")


def by_position(path: Path, delimiter: str = ",") -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh, delimiter=delimiter))


def truth_again() -> dict[int, tuple[str, str, str]]:
    """food -> (reviewed class, group, English name), read without the script's code."""
    rows = by_position(lm.ROUND / "reviewed-types.csv")
    h = rows[0]
    disagreements = {int(r[0]) for r in by_position(lm.ROUND / "adjudication.csv")[1:]}
    adjudicated = {int(r[0]) for r in by_position(lm.ROUND / "adjudication-all.csv")[1:]}
    names = by_position(lm.FOOD_NAMES_EN)
    hn = names[0]
    name = {int(r[hn.index("food_number")]): r[hn.index("name_en")] for r in names[1:]}
    out = {}
    for r in rows[1:]:
        n = int(r[h.index("food_number")])
        group = "disagreement" if n in disagreements else "reviewed agreement" if n in adjudicated else "agreed"
        out[n] = (r[h.index("decision")], group, name[n])
    return out


def results_again(truth: dict[int, tuple[str, str, str]]) -> dict[int, dict[str, object]]:
    """food -> hits of each method and of each hybrid run, and the rank of its reviewed class (0 if beyond 100)."""
    best = by_position(lm.OUT / "best_matches.tsv", "\t")[1:]
    out: dict[int, dict[str, object]] = {n: {"rank": 0} for n in truth}
    for n, method, cls, _ in best:
        out[int(n)][method] = cls == truth[int(n)][0]
    for n, rank, cls, _ in by_position(lm.OUT / "embedding_top100.tsv", "\t")[1:]:
        if cls == truth[int(n)][0]:
            out[int(n)]["rank"] = int(rank)
    for model, k, path in lm.hybrid_runs():
        for r in by_position(path, "\t")[1:]:
            out[int(r[0])][f"hybrid {model} k{k}"] = r[2] == truth[int(r[0])][0]
    return out


def tallies(truth, res) -> dict[str, list[int]]:
    """For each figure of the report: [all, agreed, disagreement, reviewed agreement]."""
    def count(hit) -> list[int]:
        return [sum(1 for n in truth if hit(n))] + [sum(1 for n in truth if truth[n][1] == g and hit(n)) for g in GROUPS]

    figures = {m: count(lambda n, m=m: bool(res[n].get(m))) for m in METHODS}
    for name in sorted({k for r in res.values() for k in r if k.startswith("hybrid ")}):
        figures[name] = count(lambda n, name=name: bool(res[n].get(name)))
    for k in lm.TOP_K:
        figures[f"top {k}"] = count(lambda n, k=k: 0 < int(res[n]["rank"]) <= k)
    return figures


def from_report() -> dict[str, list[int]]:
    text = lm.REPORT.read_text(encoding="utf-8")
    figures = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 5 or not re.match(r"\d+/\d+", cells[1]):
            continue
        label = cells[0]
        name = ("fuzzy" if label.startswith("Fuzzy") else "tfidf" if label.startswith("TF-IDF") else "embedding" if label.startswith("Embeddings")
                else label.split(" (")[0].lower() if label.startswith("Hybrid") else f"top {label}")
        figures[name] = [int(c.split("/")[0]) for c in cells[1:]]
    return figures


def from_table(truth) -> dict[str, list[int]]:
    rows = by_position(lm.TABLE)
    h = rows[0]
    res = {}
    for r in rows[1:]:
        n = int(r[h.index("food_number")])
        d: dict[str, object] = {m: r[h.index(m)] == r[h.index("reviewed_class")] for m in METHODS}
        d["rank"] = int(r[h.index("rank_of_reviewed_class")] or 0)
        for name in (c for c in h if c.startswith("hybrid ")):
            d[name] = r[h.index(name)] == r[h.index("reviewed_class")]
        res[n] = d
    return tallies(truth, res)


def libraries(truth) -> list[str]:
    """Check 3, with the paper's libraries."""
    import numpy as np
    from rapidfuzz import fuzz
    from sentence_transformers import SentenceTransformer
    from sklearn.feature_extraction.text import TfidfVectorizer

    problems = []
    ids, labels = lm.read_targets()
    label = dict(zip(ids, labels, strict=True))
    foods = sorted(truth)
    best = {(int(r[0]), r[1]): (r[2], float(r[3])) for r in by_position(lm.OUT / "best_matches.tsv", "\t")[1:]}
    clean_in = dict(zip(foods, lm.clean_text([truth[n][2] for n in foods]), strict=True))
    needed = sorted({truth[n][0] for n in foods} | {best[(n, m)][0] for n in foods for m in METHODS})
    clean_lab = dict(zip(needed, lm.clean_text([label[c] for c in needed]), strict=True))
    worse = [n for n in foods if fuzz.ratio(clean_in[n], clean_lab[best[(n, "fuzzy")][0]]) < fuzz.ratio(clean_in[n], clean_lab[truth[n][0]])]
    off = [n for n in foods if abs(fuzz.ratio(clean_in[n], clean_lab[best[(n, "fuzzy")][0]]) / 100 - best[(n, "fuzzy")][1]) > 1e-6]
    print(f"3. fuzzy: best match less similar than the reviewed class for {len(worse)} foods; score differs for {len(off)}")
    if worse or off:
        problems.append(f"3. fuzzy: {worse[:5]} {off[:5]}")
    clean_all = lm.clean_text(labels)
    targets, _ = lm.unique_clean(clean_all)
    vec = TfidfVectorizer().fit([clean_in[n] for n in foods] + targets)

    def cos(a: str, b: str) -> float:
        x, y = vec.transform([a]), vec.transform([b])
        return float((x @ y.T).toarray()[0, 0])

    worse = [n for n in foods if cos(clean_in[n], clean_lab[best[(n, "tfidf")][0]]) + 1e-9 < cos(clean_in[n], clean_lab[truth[n][0]])]
    off = [n for n in foods if abs(cos(clean_in[n], clean_lab[best[(n, "tfidf")][0]]) - best[(n, "tfidf")][1]) > 1e-5]
    print(f"3. TF-IDF: best match less similar than the reviewed class for {len(worse)} foods; score differs for {len(off)}")
    if worse or off:
        problems.append(f"3. TF-IDF: {worse[:5]} {off[:5]}")
    run = json.loads((lm.OUT / "match_run.json").read_text(encoding="utf-8"))
    import torch

    model = SentenceTransformer(lm.EMBEDDING_MODEL, revision=run["embedding"]["revision"], device="cpu", model_kwargs={"dtype": getattr(torch, run["embedding"].get("dtype", "float32"))})
    top = {}
    for r in by_position(lm.OUT / "embedding_top100.tsv", "\t")[1:]:
        top.setdefault(int(r[0]), []).append((r[2], float(r[3])))
    texts = sorted({label[c] for c in needed} | {label[top[n][-1][0]] for n in foods})
    tvec = dict(zip(texts, model.encode([t.lower() for t in texts], normalize_embeddings=True, batch_size=64), strict=True))
    ivec = dict(zip(foods, model.encode([truth[n][2].lower() for n in foods], normalize_embeddings=True, batch_size=64), strict=True))
    bad = []
    for n in foods:
        first_cls, first_score = top[n][0]
        s_first = float(np.dot(ivec[n], tvec[label[first_cls]]))
        s_truth = float(np.dot(ivec[n], tvec[label[truth[n][0]]]))
        s_last = float(np.dot(ivec[n], tvec[label[top[n][-1][0]]]))
        ranks = [i for i, (c, _) in enumerate(top[n], 1) if c == truth[n][0]]
        if abs(s_first - first_score) > 1e-4 or s_truth > s_first + 1e-4:
            bad.append((n, "first"))
        elif ranks and abs(top[n][ranks[0] - 1][1] - s_truth) > 1e-4:
            bad.append((n, "rank score"))
        elif not ranks and s_truth > s_last + 1e-4:
            bad.append((n, "outside the top 100 but above the 100th"))
    print(f"3. embeddings computed afresh: {len(bad)} foods inconsistent with the saved ranking")
    if bad:
        problems.append(f"3. embeddings: {bad[:5]}")
    return problems


# ---------------------------------------------------------------- NICE-Food's set-up, checked apart

RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS_NS = "http://www.w3.org/2000/01/rdf-schema#"
OWL_CLASS = "http://www.w3.org/2002/07/owl#Class"
SKOS_DEFINITION = "http://www.w3.org/2004/02/skos/core#definition"
IAO_DEFINITION = "http://purl.obolibrary.org/obo/IAO_0000115"


def foodon_again() -> dict[str, dict]:
    """FoodOn's classes under food product, read with the standard library's XML parser instead of rdflib.

    Each top-level element of the RDF/XML is read when complete: its subject (rdf:about), its type (the element's
    name, or rdf:type), and its properties (rdf:resource, a nested node, or a literal), in document order."""
    import xml.etree.ElementTree as ET

    def iri(tag: str) -> str:
        return tag[1:].replace("}", "", 1) if tag.startswith("{") else tag

    about, resource, parse_type = f"{{{RDF_NS}}}about", f"{{{RDF_NS}}}resource", f"{{{RDF_NS}}}parseType"
    info: dict[str, dict] = {}
    children: dict[str, list[str]] = {}

    def entry(s: str) -> dict:
        return info.setdefault(s, {"class": False, "labels": [], "skos": [], "iao": [], "parents": []})

    def node(e) -> str | None:
        s = e.get(about)
        if s is not None and iri(e.tag) == OWL_CLASS:
            entry(s)["class"] = True
        for p in e:
            pred = iri(p.tag)
            obj: str | None = None
            literal = None
            if p.get(resource) is not None:
                obj = p.get(resource)
            elif p.get(parse_type) is not None:
                for member in p:
                    node(member)
            elif len(p):
                obj = node(p[0])
            else:
                literal = p.text or ""
            if s is None:
                continue
            d = entry(s)
            if pred == f"{RDF_NS}type" and obj == OWL_CLASS:
                d["class"] = True
            elif pred == f"{RDFS_NS}label" and literal is not None:
                d["labels"].append(literal)
            # a definition is the first value, text or IRI, as NICE-Food's get_definition takes it (FoodOn gives one
            # class, FOODON_03301155, an IRI as its definition)
            elif pred == SKOS_DEFINITION and (literal is not None or obj is not None):
                d["skos"].append(literal if literal is not None else obj)
            elif pred == IAO_DEFINITION and (literal is not None or obj is not None):
                d["iao"].append(literal if literal is not None else obj)
            elif pred == f"{RDFS_NS}subClassOf" and obj is not None and obj != s and obj not in d["parents"]:
                d["parents"].append(obj)
                children.setdefault(obj, []).append(s)
        return s

    depth = 0
    for event, e in ET.iterparse(lm.FOODON_OWL, events=("start", "end")):
        if event == "start":
            depth += 1
            continue
        depth -= 1
        if depth == 1:
            node(e)
            e.clear()
    root = lm.OBO_IRI + lm.FOOD_PRODUCT
    seen, stack, below = {root}, [root], []
    while stack:
        for c in children.get(stack.pop(), []):
            if c not in seen:
                seen.add(c)
                below.append(c)
                stack.append(c)

    def ident(x: str) -> str:
        return x.split("/")[-1].split("#")[-1]

    def name(x: str) -> str:
        labels = info.get(x, {}).get("labels") or []
        return labels[0] if labels else ident(x)

    out = {}
    for s in below:
        d = info.get(s)
        if not d or not d["class"] or not d["parents"]:
            continue
        label = d["labels"][0] if d["labels"] else None
        definition = (d["skos"][0] if d["skos"] and d["skos"][0] else None) or (d["iao"][0] if d["iao"] else None)
        parents = [name(o) for o in d["parents"]]
        text = json.dumps({"id": ident(s), "prefLabel": label, "definition": definition,
                           "relationships": [{"predicate": "subClassOf", "object": o} for o in parents]},
                          ensure_ascii=True, separators=(",", ":")).replace("/", "\\/")  # pandas' to_json escapes '/'
        out[ident(s)] = {"label": label, "definition": definition, "parents": parents, "text": text}
    return out


def setups_again(truth, under: set[str]) -> dict[str, dict[int, int]]:
    """setup -> food -> rank of its reviewed class (0 beyond 100), from setups_top100.tsv read by position."""
    ranks: dict[str, dict[int, int]] = {s: dict.fromkeys(truth, 0) for s in lm.SETUPS[1:]}
    for n, setup, rank, cls, _ in by_position(lm.OUT / "setups_top100.tsv", "\t")[1:]:
        if cls == truth[int(n)][0]:
            ranks[setup][int(n)] = int(rank)
    return ranks


def setups_figures(truth, res, ranks: dict[str, dict[int, int]]) -> dict[str, list[int]]:
    """For each set-up, the foods whose reviewed class is in the top 1, 5, 15 and 100."""
    ks = (1, 5, lm.NICE_FOOD_K, lm.KEEP)
    out = {"paper": [sum(1 for n in truth if 0 < int(res[n]["rank"]) <= k) for k in ks]}
    for setup, r in ranks.items():
        out[setup] = [sum(1 for n in truth if 0 < r[n] <= k) for k in ks]
    return out


def setups_from_report() -> dict[str, list[int]]:
    out = {}
    for line in lm.REPORT.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) == 6 and cells[0] in lm.SETUPS and re.match(r"\d+/\d+", cells[2]):
            out[cells[0]] = [int(c.split("/")[0]) for c in cells[2:]]
    return out


def setups_from_table(truth) -> dict[str, dict[int, int]]:
    rows = by_position(lm.TABLE)
    h = rows[0]
    return {s: {int(r[h.index("food_number")]): int(r[h.index(f"rank, {s}")] or 0) for r in rows[1:]} for s in lm.SETUPS[1:]}


def check_setups(truth, res) -> tuple[list[str], dict[int, tuple[bool, list[int]]] | None]:
    """Checks 6 and 7; returns the problems and, per food, (class under food product, ranks in the two set-ups)."""
    if not (lm.OUT / "setups_top100.tsv").exists():
        print("6. NICE-Food's set-up not run (scripts/foodon_lemay_methods.py nice-food); skipped")
        return [], None
    problems = []
    again = foodon_again()
    script = {t["class"]: t for t in lm.nice_food_targets()}
    if set(again) != set(script):
        problems.append(f"6. classes under food product: read again {len(again)}, the script {len(script)}; "
                        f"only here {sorted(set(again) - set(script))[:5]}, only in the script {sorted(set(script) - set(again))[:5]}")
    common = sorted(set(again) & set(script))
    differ = {k: [c for c in common if (again[c][k] if k != "parents" else sorted(again[c][k])) != (script[c][k] if k != "parents" else sorted(script[c][k]))]
              for k in ("label", "definition", "parents", "text")}
    order = [c for c in common if again[c]["parents"] != script[c]["parents"] and sorted(again[c]["parents"]) == sorted(script[c]["parents"])]
    for k, cs in differ.items():
        if cs:
            problems.append(f"6. {k} differs for {len(cs)} classes, first {cs[:3]}")
    print(f"6. FoodOn read again with xml.etree: {len(again)} classes under food product (the script {len(script)}); "
          f"labels, definitions, parents and texts equal for {len(common) - max(len(v) for v in differ.values())}; parents in another order for {len(order)}")
    under = set(again)
    UNDER_FOOD_PRODUCT.update(under)
    ranks = setups_again(truth, under)
    figures = setups_figures(truth, res, ranks)
    if setups_from_report() != figures:
        problems.append(f"7. the report's set-up table {setups_from_report()} differs from the count again {figures}")
    if setups_from_table(truth) != ranks:
        problems.append("7. the per-food table's set-up ranks differ from the count again")
    found_outside = [n for n in truth if truth[n][0] not in under and any(r[n] for r in ranks.values())]
    if found_outside:
        problems.append(f"7. foods whose class is outside food product found by a filtered set-up: {found_outside[:5]}")
    print(f"7. counted again (top 1, 5, 15, 100): {figures}; reviewed classes under food product {sum(1 for n in truth if truth[n][0] in under)}")
    facts = {n: (truth[n][0] in under, [ranks[s][n] for s in lm.SETUPS[1:]]) for n in truth}
    return problems, facts


# ---------------------------------------------------------------- NEVO's foods, checked apart

UNDER_FOOD_PRODUCT: set[str] = set()  # filled by check 6's own reading of FoodOn
NEVO_CERTIFICATE = ROOT / "build" / "verification" / "FoodOnNevo.lean"


def nevo_again() -> dict[tuple[int, str], str]:
    """(graph, local name) -> the FoodOn class of each NEVO food item ('' when none), read without the script's code:
    NEVO 2023 with rdflib, NEVO 2021 line by line (a subject starts at column 0 and ends at ' .')."""
    from rdflib import Graph, Literal, URIRef
    from rdflib.namespace import RDF, SKOS

    def tail(text: str) -> str:
        return re.split(r"[/#:]", text)[-1]

    out: dict[tuple[int, str], str] = {}
    g = Graph().parse(lm.NEVO_GRAPHS[1])
    for s in g.subjects(RDF.type, URIRef(f"{FIO}FoodItem")):
        if any(isinstance(o, Literal) and o.language == "en" for o in g.objects(s, SKOS.prefLabel)):
            types = [str(o).rsplit("/", 1)[1] for o in g.objects(s, RDF.type) if "/FOODON_" in str(o)]
            out[(1, tail(str(s)))] = types[0] if len(types) == 1 else ("" if not types else "MANY")
    subject, lines = None, []
    with lm.NEVO_GRAPHS[0].open(encoding="utf-8") as fh:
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
                if "fio:FoodItem" in block and re.search(r'skos:prefLabel\s+"[^"]*"@en', block):
                    types = sorted(set(re.findall(r"FOODON_\d{8}", block)))
                    out[(0, tail(subject))] = types[0] if len(types) == 1 else ("" if not types else "MANY")
                subject = None
    return out


def check_nevo() -> list[str]:
    if not (lm.OUT / "nevo_ranks.tsv").exists():
        print("9. NEVO not run (scripts/foodon_lemay_methods.py nevo); skipped")
        return []
    problems = []
    again = nevo_again()
    script = {(0 if i.item.startswith("nevocode21") else 1, re.split(r"[/#:]", i.item)[-1]): i.foodon for i in lm.read_nevo()}
    if again != script:
        problems.append(f"9. NEVO read again: {len(again)} items, the script {len(script)}; differing {[k for k in set(again) | set(script) if again.get(k) != script.get(k)][:5]}")
    typed = {k: c for k, c in again.items() if c}
    print(f"9. NEVO read again (2023 with rdflib, 2021 line by line): {len(again)} items, {len(typed)} typed, {len(again) - len(typed)} without a class")
    ids = {r[0] for r in by_position(lm.FOODON_CLASSES, "\t") if r and r[0].startswith("FOODON_")}
    reachable = {"paper": ids, "food product, labels": ids & UNDER_FOOD_PRODUCT, "NICE-Food": UNDER_FOOD_PRODUCT}
    ranks: dict[str, dict[tuple[int, str], int]] = {s: {} for s in lm.SETUPS}
    for item, setup, r in by_position(lm.OUT / "nevo_ranks.tsv", "\t")[1:]:
        ranks[setup][(0 if item.startswith("nevocode21") else 1, re.split(r"[/#:]", item)[-1])] = int(r)
    if any(set(ranks[s]) != set(typed) for s in lm.SETUPS):
        problems.append("9. nevo_ranks.tsv does not rank every typed NEVO item in every set-up")
    ks = (1, 5, lm.NICE_FOOD_K, lm.KEEP)
    figures = {s: [sum(1 for k in typed if 0 < ranks[s].get(k, 0) <= kk) for kk in ks] for s in lm.SETUPS}
    reach = {s: sum(1 for c in typed.values() if c in reachable[s]) for s in lm.SETUPS}
    said, said_reach = {}, {}
    for line in lm.REPORT.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) == 7 and cells[0] in lm.SETUPS and re.match(r"\d+/\d+", cells[3]):
            said[cells[0]] = [int(c.split("/")[0]) for c in cells[3:]]
            said_reach[cells[0]] = int(cells[2].split("/")[0])
    if said != figures or said_reach != reach:
        problems.append(f"9. the report's NEVO table {said} {said_reach} differs from the count again {figures} {reach}")
    found_unreachable = [(s, k) for s in lm.SETUPS for k, c in typed.items() if c not in reachable[s] and ranks[s].get(k, 0)]
    if found_unreachable:
        problems.append(f"9. NEVO items found by a set-up that cannot reach their class: {found_unreachable[:5]}")
    names = {i.name_en for i in lm.read_nevo() if len(i.name_en.split()) >= 3}
    committed = lm.REPORT.read_text(encoding="utf-8") + lm.TABLE.read_text(encoding="utf-8")
    leaked = sorted(n for n in names if n in committed)
    if leaked:
        problems.append(f"9. {len(leaked)} NEVO names in the committed report or table")
    print(f"9. counted again (top 1, 5, 15, 100) {figures}; NICE-Food's classes reachable {reach}; "
          f"found though unreachable {len(found_unreachable)}; NEVO names (3 words or more) in committed files {len(leaked)}")
    facts = [([ranks[s][k] for s in lm.SETUPS], [c in reachable[s] for s in lm.SETUPS]) for k, c in sorted(typed.items())]

    def certificate(fs) -> str:
        body = ",\n  ".join(f"⟨{r}, [{', '.join(str(x).lower() for x in ok)}]⟩" for r, ok in fs)
        return f"""/-! Generated by verification/foodon_lemay_methods_check.py from build/lemay_methods/nevo_ranks.tsv and NICE-Food's
NEVO graphs (facts only: no NEVO name or code). -/
namespace FoodOnNevo

/-- One NEVO item NICE-Food typed: the rank of its class in each set-up (paper, food product labels, NICE-Food; 0
beyond 100) and whether the set-up's targets hold that class. -/
structure Item where
  rank : List Nat
  reachable : List Bool

def items : List Item := [
  {body}]

theorem items_typed : items.length = {len(fs)} := by decide +kernel
theorem top_k : (List.range 3).map (fun s => {list(ks)}.map (fun k => (items.filter (fun i => 0 < i.rank.getD s 0 && i.rank.getD s 0 ≤ k)).length)) = {[figures[s] for s in lm.SETUPS]} := by decide +kernel
theorem reachable_counts : (List.range 3).map (fun s => (items.filter (fun i => i.reachable.getD s false)).length) = {[reach[s] for s in lm.SETUPS]} := by decide +kernel
/-- A class a set-up's targets do not hold is never found by it. -/
theorem unreachable_never_found : items.all (fun i => (List.range 3).all (fun s => i.reachable.getD s false || i.rank.getD s 0 == 0)) = true := by decide +kernel

end FoodOnNevo
"""
    text = certificate(facts)
    write_lean(NEVO_CERTIFICATE, text)
    if not lean(NEVO_CERTIFICATE):
        return [*problems, "9. Lean rejected the NEVO certificate"]
    print("9. Lean: the NEVO certificate checks; mutants:")
    unreach = next((i for i, (_, ok) in enumerate(facts) if not ok[2]), None)
    mutants = [("a count off by one", re.sub(r"(theorem items_typed : items\.length = )(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}", text, count=1))]
    if unreach is not None:
        moved = list(facts)
        moved[unreach] = ([*facts[unreach][0][:2], 1], facts[unreach][1])
        mutants.append(("an unreachable class found", certificate(moved)))
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, mutant) in enumerate(mutants):
            p = Path(tmp) / f"Nevo{i}.lean"
            write_lean(p, mutant)
            if mutant == text or lean(p):
                problems.append(f"9. Lean accepted the mutant '{name}' (or it changed nothing)")
            else:
                print(f"   Lean rejected the mutant '{name}'")
    return problems


# ---------------------------------------------------------------- the English names, checked apart

VERSIONS = ("mixed", "american", "british")
NAMES_CERTIFICATE = ROOT / "build" / "verification" / "FoodOnNameVersions.lean"


def version_figures(data: dict, foods: list[int]) -> list[list[int]]:
    """Per version: fuzzy and TF-IDF hits, then the embeddings' top 1, 5, 15 and 100, over the given foods."""
    out = []
    for v in VERSIONS:
        rows = [data[(v, n)] for n in foods]
        out.append([sum(r[1] for r in rows), sum(r[2] for r in rows)] + [sum(1 for r in rows if 0 < r[3] <= k) for k in (1, 5, lm.NICE_FOOD_K, lm.KEEP)])
    return out


def versions_from_report() -> list[list[int]]:
    out = []
    for line in lm.REPORT.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) == 8 and re.match(r"\d+/\d+", cells[2]):
            out.append([int(c.split("/")[0]) for c in cells[2:]])
    return out


def paired_tests(data: dict, changed: list[int]) -> list[tuple[str, str, int, int, int, int, float]]:
    """Per pair of versions and K: foods only the first ranks within the top K, only the second, the numerator of the
    exact two-sided McNemar p over 2^(x + y), and p."""
    out = []
    for a, b in lm.PAIRED_TESTS:
        for k in (1, 5, lm.NICE_FOOD_K):
            def within(v: str, n: int, k: int = k) -> bool:
                return 0 < data[(v, n)][3] <= k
            x = sum(1 for n in changed if within(a, n) and not within(b, n))
            y = sum(1 for n in changed if within(b, n) and not within(a, n))
            num = 2 * sum(math.comb(x + y, i) for i in range(min(x, y) + 1))
            out.append((a, b, k, x, y, num, min(1.0, num / 2 ** (x + y)) if x + y else 1.0))
    return out


def tests_from_report() -> list[tuple[str, str, int, int, int, str]]:
    text = lm.REPORT.read_text(encoding="utf-8")
    return [(a, b, int(k), int(x), int(y), p) for a, b, k, x, y, p in
            re.findall(r"(\w+) against (\w+), top (\d+): only \w+ (\d+), only \w+ (\d+), p = (\d+\.\d+)", text)]


def names_certificate(data: dict, truth, all_figures, changed_figures, tests=None) -> str:
    def b(x) -> str:
        return "true" if x else "false"

    foods = ",\n  ".join(
        f"⟨[{b(data[('american', n)][0])}, {b(data[('british', n)][0])}], [{', '.join(b(data[(v, n)][1]) for v in VERSIONS)}], "
        f"[{', '.join(b(data[(v, n)][2]) for v in VERSIONS)}], [{', '.join(str(data[(v, n)][3]) for v in VERSIONS)}]⟩" for n in sorted(truth))
    ks = [1, 5, lm.NICE_FOOD_K, lm.KEEP]
    return f"""/-! Generated by verification/foodon_lemay_methods_check.py from build/lemay_methods/names_variants.tsv. -/
namespace FoodOnNameVersions

/-- One food under the three versions of its English name (mixed as reviewed, American as FoodOn writes, British as
NEVO writes): whether the name differs from the reviewed one (American, British), whether fuzzy and TF-IDF found the
reviewed class, and the rank of that class among the embeddings' top 100 (0 beyond). -/
structure Food where
  changed : List Bool
  fuzzy : List Bool
  tfidf : List Bool
  rank : List Nat

def foods : List Food := [
  {foods}]

def figures (p : Food → Bool) : List (List Nat) :=
  (List.range 3).map (fun v =>
    [(foods.filter (fun f => p f && f.fuzzy.getD v false)).length, (foods.filter (fun f => p f && f.tfidf.getD v false)).length] ++
    {ks}.map (fun k => (foods.filter (fun f => p f && 0 < f.rank.getD v 0 && f.rank.getD v 0 ≤ k)).length))
def renamed (f : Food) : Bool := f.changed.getD 0 false || f.changed.getD 1 false

theorem foods_reviewed : foods.length = {len(truth)} := by decide +kernel
theorem all_foods : figures (fun _ => true) = {all_figures} := by decide +kernel
theorem renamed_foods : figures renamed = {changed_figures} := by decide +kernel
/-- Where a version leaves a food's reviewed name as it is, fuzzy and the embeddings give that food the same result. -/
theorem same_name_same_result : foods.all (fun f => (List.range 2).all (fun i =>
    f.changed.getD i false || (f.fuzzy.getD (i + 1) false == f.fuzzy.getD 0 false && f.rank.getD (i + 1) 0 == f.rank.getD 0 0))) = true := by decide +kernel
{paired_theorems(tests) if tests else ""}
end FoodOnNameVersions
"""


def paired_theorems(tests) -> str:
    index = {v: i for i, v in enumerate(VERSIONS)}
    discordant = ", ".join(f"onlyIn {index[a]} {index[b]} {k}, onlyIn {index[b]} {index[a]} {k}" for a, b, k, *_ in tests)
    expected = [n for t in tests for n in t[3:5]]
    tails = ", ".join(f"tail {x} {y}" for *_, x, y, _, _ in tests)
    return f"""
/-- The paired test: renamed foods one version ranks within the top K and the other does not. -/
def within (f : Food) (v k : Nat) : Bool := 0 < f.rank.getD v 0 && f.rank.getD v 0 ≤ k
def onlyIn (a b k : Nat) : Nat := (foods.filter (fun f => renamed f && within f a k && !within f b k)).length
def fact : Nat → Nat
  | 0 => 1
  | n + 1 => (n + 1) * fact n
def choose (n k : Nat) : Nat := fact n / (fact k * fact (n - k))
/-- The numerator of the exact two-sided McNemar p over 2^(x + y): twice the binomial tail up to min x y. -/
def tail (x y : Nat) : Nat := 2 * (List.range (min x y + 1)).foldl (fun s i => s + choose (x + y) i) 0

theorem discordant : [{discordant}] = {expected} := by decide +kernel
theorem p_numerators : [{tails}] = {[t[5] for t in tests]} := by decide +kernel
"""


def check_versions(truth, res) -> list[str]:
    path = lm.OUT / "names_variants.tsv"
    if not path.exists():
        print("8. the name versions not measured (scripts/foodon_lemay_methods.py names-variants); skipped")
        return []
    problems = []
    data = {(v, int(n)): (ch == "yes", fz == "yes", tf == "yes", int(rk)) for v, n, ch, fz, tf, rk in by_position(path, "\t")[1:]}
    # the version whose names are the published ones must reproduce check 2's results (match() ran on them)
    official = {int(r[0]): r[2] for r in by_position(lm.FOOD_NAMES_EN)[1:]}
    files = {"mixed": lm.REVIEWED_NAMES, **{v: lm.VARIANTS_DIR / f"{v}.csv" for v in VERSIONS[1:]}}
    published = next((v for v in VERSIONS if {int(r[0]): r[2] for r in by_position(files[v])[1:]} == official), None)
    if published is None:
        return ["8. the published names are none of the measured versions"]
    bad = [n for n in truth if data[(published, n)][1:] != (bool(res[n].get("fuzzy")), bool(res[n].get("tfidf")), int(res[n]["rank"]))]
    if bad:
        problems.append(f"8. the {published} names (published) do not reproduce check 2's results for {len(bad)} foods, first {bad[:5]}")
    source = {int(r[0]): r[2] for r in by_position(lm.REVIEWED_NAMES)[1:]}
    for v in VERSIONS[1:]:
        names = {int(r[0]): r[2] for r in by_position(lm.VARIANTS_DIR / f"{v}.csv")[1:]}
        wrong = [n for n in truth if data[(v, n)][0] != (names[n] != source[n])]
        if wrong:
            problems.append(f"8. {v}: 'name changed' differs from the files for {wrong[:5]}")
    same = [(v, n) for v in VERSIONS[1:] for n in truth
            if not data[(v, n)][0] and (data[(v, n)][1] != data[("mixed", n)][1] or data[(v, n)][3] != data[("mixed", n)][3])]
    if same:
        problems.append(f"8. unchanged names with another fuzzy or embedding result: {same[:5]}")
    changed = sorted(n for n in truth if data[("american", n)][0] or data[("british", n)][0])
    all_figures, changed_figures = version_figures(data, sorted(truth)), version_figures(data, changed)
    if versions_from_report() != all_figures + changed_figures:
        problems.append(f"8. the report's name-version table {versions_from_report()} differs from the count again {all_figures + changed_figures}")
    print(f"8. name versions: the published ({published}) reproduces check 2 for {len(truth) - len(bad)} foods; {len(changed)} renamed; "
          f"unchanged names with another result {len(same)}; counted again (fuzzy, TF-IDF, top 1, 5, 15, 100) all {all_figures}, renamed {changed_figures}")
    tests = paired_tests(data, changed)
    again = [(a, b, k, x, y, f"{p:.3f}") for a, b, k, x, y, _, p in tests]
    if tests_from_report() != again:
        problems.append(f"8. the report's paired tests {tests_from_report()} differ from the count again {again}")
    print("8. paired tests counted again: " + "; ".join(f"{a}/{b} top {k}: {x} and {y}, p {p}" for a, b, k, x, y, p in again))
    text = names_certificate(data, truth, all_figures, changed_figures, tests)
    write_lean(NAMES_CERTIFICATE, text)
    if not lean(NAMES_CERTIFICATE):
        return [*problems, "8. Lean rejected the name-version certificate"]
    print("8. Lean: the name-version certificate checks; mutants:")
    unchanged = next(n for n in sorted(truth) if not data[("american", n)][0])
    flipped = dict(data)
    a = flipped[("american", unchanged)]
    flipped[("american", unchanged)] = (a[0], not a[1], a[2], a[3])
    mutants = [("an unchanged name with another fuzzy result", names_certificate(flipped, truth, all_figures, changed_figures, tests)),
               ("a count off by one", re.sub(r"(theorem all_foods : .*? = \[\[)(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}", text, count=1)),
               ("a p numerator off by one", re.sub(r"(theorem p_numerators : .*? = \[)(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}", text, count=1))]
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, mutant) in enumerate(mutants):
            p = Path(tmp) / f"Names{i}.lean"
            write_lean(p, mutant)
            if mutant == text or lean(p):
                problems.append(f"8. Lean accepted the mutant '{name}' (or it changed nothing)")
            else:
                print(f"   Lean rejected the mutant '{name}'")
    return problems


def write_lean(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def lean(path: Path) -> bool:
    return subprocess.run(["lean", str(path)], cwd=LEAN_DIR, capture_output=True).returncode == 0


def certificate(truth, res, said: dict[str, list[int]], facts: dict[int, tuple[bool, list[int]]] | None = None,
                setups: dict[str, list[int]] | None = None) -> str:
    runs = sorted(k for k in said if k.startswith("hybrid "))
    def b(x) -> str:
        return "true" if x else "false"

    def extra(n: int) -> str:
        return f", {b(facts[n][0])}, [{', '.join(str(r) for r in facts[n][1])}]" if facts else ""

    foods = ",\n  ".join(f"⟨{GROUPS.index(truth[n][1])}, [{', '.join(b(res[n].get(m)) for m in (*METHODS, *runs))}], {res[n]['rank']}{extra(n)}⟩" for n in sorted(truth))
    names = [*METHODS, *runs]
    hits = [said[m] for m in names]
    topk = [said[f"top {k}"] for k in lm.TOP_K]
    ks = [1, 5, lm.NICE_FOOD_K, lm.KEEP]
    fields = "\n  under : Bool\n  setups : List Nat" if facts else ""
    setup_theorems = f"""
/-- The two filtered set-ups ({', '.join(lm.SETUPS[1:])}): foods whose reviewed class is in the top 1, 5, 15, 100. -/
theorem setups_top : (List.range 2).map (fun i => {ks}.map (fun k => (foods.filter (fun f => 0 < f.setups.getD i 0 && f.setups.getD i 0 ≤ k)).length)) = {[setups[s] for s in lm.SETUPS[1:]]} := by decide +kernel
theorem under_food_product : (foods.filter (·.under)).length = {sum(1 for n in truth if facts[n][0])} := by decide +kernel
/-- A reviewed class outside food product is never found by a set-up that ranks only food products. -/
theorem outside_never_found : foods.all (fun f => f.under || f.setups.all (· == 0)) = true := by decide +kernel
""" if facts and setups else ""
    return f"""/-! Generated by verification/foodon_lemay_methods_check.py from the review and build/lemay_methods. -/
namespace FoodOnLemayMethods

/-- One food: its group (0 agreed, 1 disagreement, 2 reviewed agreement), whether each method found its reviewed
class ({', '.join(names)}), the rank of that class among the embeddings' top 100 (0 when beyond){', whether the class is under food product, and its ranks in the filtered set-ups' if facts else ''}. -/
structure Food where
  group : Nat
  hits : List Bool
  rank : Nat{fields}

def foods : List Food := [
  {foods}]

/-- All foods, then each group. -/
def tally (p : Food → Bool) : List Nat :=
  (foods.filter p).length :: (List.range 3).map (fun g => (foods.filter (fun f => f.group == g && p f)).length)

theorem foods_reviewed : foods.length = {len(truth)} := by decide +kernel
theorem group_sizes : tally (fun _ => true) = {[len(truth)] + [sum(1 for n in truth if truth[n][1] == g) for g in GROUPS]} := by decide +kernel
theorem hits : (List.range {len(names)}).map (fun i => tally (fun f => f.hits.getD i false)) = {hits} := by decide +kernel
theorem top_k : {list(lm.TOP_K)}.map (fun k => tally (fun f => 0 < f.rank && f.rank ≤ k)) = {topk} := by decide +kernel
/-- The embeddings' best match (best_matches.tsv) is the reviewed class exactly when that class is first in their
ranking (embedding_top100.tsv): the two files agree. -/
theorem embedding_hit_is_rank_one : foods.all (fun f => f.hits.getD {METHODS.index("embedding")} false == (f.rank == 1)) = true := by decide +kernel
{setup_theorems}
end FoodOnLemayMethods
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--libraries", action="store_true", help="also run check 3 (needs the paper's libraries)")
    args = parser.parse_args()
    problems = []
    truth = truth_again()
    script = {f.number: (f.truth, f.group, f.name_en) for f in lm.read_foods()}
    if truth != script:
        problems.append(f"1. the ground truth differs for {sum(1 for n in truth if truth[n] != script.get(n))} foods")
    sizes = {g: sum(1 for t in truth.values() if t[1] == g) for g in GROUPS}
    print(f"1. {len(truth)} foods read again, groups {sizes}: {'the script reads the same' if truth == script else 'DIFFERENT'}")
    res = results_again(truth)
    again, said, table = tallies(truth, res), from_report(), from_table(truth)
    for name, figures in (("the report", said), ("the per-food table", table)):
        if figures != again:
            diff = sorted(k for k in set(figures) | set(again) if figures.get(k) != again.get(k))
            problems.append(f"2. {name} differs from the count again in {diff}")
    print(f"2. counted again from build/lemay_methods: {', '.join(f'{k} {v[0]}' for k, v in again.items())}")
    if args.libraries:
        problems += libraries(truth)
    setup_problems, facts = check_setups(truth, res)
    problems += setup_problems
    problems += check_versions(truth, res)
    problems += check_nevo()
    setups = setups_figures(truth, res, {s: {n: facts[n][1][i] for n in truth} for i, s in enumerate(lm.SETUPS[1:])}) if facts else None
    write_lean(CERTIFICATE, certificate(truth, res, again, facts, setups))
    if not lean(CERTIFICATE):
        problems.append("4. Lean rejected the certificate")
    else:
        print("4. Lean: the certificate checks; mutants:")
        text = CERTIFICATE.read_text(encoding="utf-8")
        mutants = [
            ("a miss read as a hit", re.sub(r"\[false, ", "[true, ", text, count=1)),
            ("an agreed food moved to the disagreements", re.sub(r"⟨0, ", "⟨1, ", text, count=1)),
            ("a rank moved past 100", re.sub(r"\], ([1-9]\d?)(?=[,⟩])", "], 0", text, count=1)),
            ("a count off by one", re.sub(r"(theorem hits : .*? = \[\[)(\d+)", lambda m: f"{m[1]}{int(m[2]) + 1}", text, count=1))]
        if facts and setups:
            outside = next((n for n in sorted(truth) if not facts[n][0]), None)
            if outside is not None:
                moved_facts = dict(facts)
                moved_facts[outside] = (False, [1, *facts[outside][1][1:]])
                mutants.append(("a class outside food product found", certificate(truth, res, again, moved_facts, setups)))
        with tempfile.TemporaryDirectory() as tmp:
            for i, (name, mutant) in enumerate(mutants):
                path = Path(tmp) / f"Mutant{i}.lean"
                write_lean(path, mutant)
                if mutant == text or lean(path):
                    problems.append(f"4. Lean accepted the mutant '{name}' (or it changed nothing)")
                else:
                    print(f"   Lean rejected the mutant '{name}'")
    hit = next(n for n in sorted(truth) if res[n].get("embedding"))
    changed = dict(truth)
    changed[hit] = ("FOODON_99999999", *truth[hit][1:])
    ranked = next(n for n in sorted(truth) if 0 < int(res[n]["rank"]) <= 5)
    moved = {n: dict(r) for n, r in res.items()}
    moved[ranked]["rank"] = 6
    for name, mutant in (("a reviewed class changed", tallies(changed, results_again(changed))),
                         ("a rank moved from 5 or better to 6", tallies(truth, moved))):
        if mutant == again:
            problems.append(f"5. not rejected: {name}")
        else:
            print(f"5. rejected: {name}")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
