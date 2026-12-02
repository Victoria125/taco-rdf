# ruff: noqa: E501
"""Lemay et al. (2026)'s food-mapping methods, applied to TACO's foods and FoodOn and scored against the review.

Negar pointed to Lemay et al., "Evaluation of Large Language Models for Mapping Dietary Data to Food Databases",
J Nutr 2026, doi:10.1016/j.tjnut.2026.101678, for mapping food entities to FoodOn. This script follows the
paper's public code (github.com/RichardStoker-USDA/usda-food-mapping):

- fuzzy: rapidfuzz `process.extractOne` with `fuzz.ratio`, on text cleaned as the paper's `util.clean_text`
  (letters only, lower case, spaCy en_core_web_sm lemmas without stop words);
- TF-IDF: scikit-learn `TfidfVectorizer` fitted on inputs and targets together, cosine similarity, same cleaning;
- embeddings: `SentenceTransformer("thenlper/gte-large")`, normalised, cosine similarity, on lower-cased text;
- top-K accuracy of the embeddings for K = 1, 5, 10, 25, 50, 100 (the paper's `semantic_topK_accuracy.py`);
- hybrid: the embeddings' top K go to Claude with the prompt of the paper's ASA24-to-FooDB experiment, whose
  ground truth, like this one, has an answer for every input; Claude returns one item of the list.

Inputs are TACO's English food names (data/labels/food_names_en.csv, the project's own translation: TACO
publishes Portuguese names only). Targets are the 28,684 labels of the pinned FoodOn release
(ontology/imports/foodon-classes.tsv). The ground truth is the reviewed class of each food
(data/alignment/review/round-1/reviewed-types.csv). The paper compares texts; FoodOn's labels are unique in the
index, so a label and its class are the same answer here.

Differences from the paper, reported in the analysis: the paper's Claude models (claude-3-haiku-20240307 and
claude-sonnet-4-20250514) are retired, so the hybrid runs on their current successors; the current API rejects
`temperature`, so it is left at its default; thinking is turned off, as the paper's models had none.

    # in an environment with the paper's libraries (see verification/README.md):
    $env:PYTHONPATH = "src"; <env>/python scripts/foodon_lemay_methods.py match
    $env:PYTHONPATH = "src"; <env>/python scripts/foodon_lemay_methods.py hybrid --model claude-haiku-5-5 --k 5
    # the report, from the saved results (standard library only):
    $env:PYTHONPATH = "src"; python scripts/foodon_lemay_methods.py report
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from taco_rdf.namespaces import FOOD_NAMES_EN, FOODON_CLASSES, REVIEW_DIR, ROOT

ROUND = REVIEW_DIR / "round-1"
OUT = ROOT / "build" / "lemay_methods"
TABLE = ROOT / "analysis" / "data" / "foodon_lemay_methods.csv"
REPORT = ROOT / "analysis" / "foodon_lemay_methods.md"
PAPER = "Lemay et al. 2026, J Nutr, doi:10.1016/j.tjnut.2026.101678"
CODE = "https://github.com/RichardStoker-USDA/usda-food-mapping"
EMBEDDING_MODEL = "thenlper/gte-large"
TOP_K = (1, 5, 10, 15, 25, 50, 100)  # 15: the candidates NICE-Food's annotation tool showed
KEEP = max(TOP_K)
GROUPS = ("agreed", "disagreement", "reviewed agreement")

# The hybrid prompt and system prompt of the paper's ASA24-to-FooDB experiment
# (Claude_API_experiments/hybrid_topK_to_Claude/ASA24-to-FooDB/scripts/hybrid_semantic_Claude.py), verbatim,
# including its indentation. `{top}` is the Python list of the top-K target texts, as the paper's f-string renders it.
PROMPT = '''Given the food item: "{food}"

                Find the most nutritionally similar match from this list:
                {top}

Matching criteria (in order of priority):
1. Same animal or plant source
2. Nutritional profile similarity (macronutrients, micronutrients, calories per serving)
3. Same preparation method
4. Semantic/name similarity

Rules:
- Return ONLY the exact text of the best matching item from the list
- Your response must contain ONLY the matching text - no explanations

Best food match:'''
SYSTEM = "You are a strict food matching assistant. Return the best matching text from the provided list. Do not include additional text."
# The paper's models had no thinking. Claude Haiku 5.5 turns it off with "disabled"; Claude Sonnet 5.5 with "between_tools".
THINKING_OFF = {"claude-haiku-5-5": {"type": "disabled"}, "claude-sonnet-5-5": {"type": "between_tools"}}
PAPER_MODEL = {"claude-haiku-5-5": "claude-3-haiku-20240307", "claude-sonnet-5-5": "claude-sonnet-4-20250514"}


@dataclass(frozen=True)
class Food:
    number: int
    name_en: str
    truth: str  # FoodOn class decided in the review
    group: str  # one of GROUPS


def read_foods() -> list[Food]:
    with FOOD_NAMES_EN.open(encoding="utf-8", newline="") as fh:
        names = {int(r["food_number"]): r["name_en"] for r in csv.DictReader(fh)}
    foods = []
    with (ROUND / "reviewed-types.csv").open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["decision_source"] == "reviewer_agreement":
                group = "agreed"
            elif r["adjudication_sheet"] == "Discordâncias":
                group = "disagreement"
            else:
                group = "reviewed agreement"
            foods.append(Food(int(r["food_number"]), names[int(r["food_number"])], r["decision"], group))
    return sorted(foods, key=lambda f: f.number)


def read_targets() -> tuple[list[str], list[str]]:
    """FoodOn classes and labels of the pinned index, in file order."""
    ids, labels = [], []
    with FOODON_CLASSES.open(encoding="utf-8", newline="") as fh:
        rows = csv.reader((line for line in fh if not line.startswith("#")), delimiter="\t")
        if next(rows) != ["class", "label"]:
            raise ValueError(f"{FOODON_CLASSES.name}: unexpected header")
        for cls, label in rows:
            ids.append(cls)
            labels.append(label)
    lowered = [label.lower() for label in labels]
    if len(set(lowered)) != len(lowered):
        raise ValueError("two FoodOn classes share a label; comparing texts would be ambiguous")
    return ids, labels


def release() -> str:
    with FOODON_CLASSES.open(encoding="utf-8") as fh:
        return fh.readline().removeprefix("# release:").strip()


# ---------------------------------------------------------------- the paper's three text-matching methods


def clean_text(texts: list[str]) -> list[str]:
    """The paper's util.clean_text: letters only, lower case, then spaCy lemmas without stop words."""
    import spacy

    nlp = spacy.load("en_core_web_sm")
    arr = [re.sub(r"[^a-zA-Z\s]", " ", s).lower().strip() for s in texts]
    return [" ".join(t.lemma_.lower() for t in doc if not t.is_stop and not t.is_punct and not t.is_space and t.is_alpha) for doc in nlp.pipe(arr, batch_size=1000)]


def unique_clean(clean: list[str]) -> tuple[list[str], dict[str, int]]:
    """Distinct cleaned targets, each mapped back to the first raw target that cleans to it, as the paper does.

    The paper takes `list(set(...))`, whose order varies between runs; first-seen order keeps ties reproducible."""
    first: dict[str, int] = {}
    for i, c in enumerate(clean):
        first.setdefault(c, i)
    return list(first), first


def fuzzy(inputs: list[str], targets: list[str]) -> list[tuple[int, float]]:
    from rapidfuzz import fuzz, process

    out = []
    for s in inputs:
        _, score, index = process.extractOne(s, targets, scorer=fuzz.ratio)
        out.append((index, score / 100.0))
    return out


def tfidf(inputs: list[str], targets: list[str]) -> list[tuple[int, float]]:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    vectorizer = TfidfVectorizer()
    vectorizer.fit(inputs + targets)
    sim = cosine_similarity(vectorizer.transform(inputs), vectorizer.transform(targets))
    return [(int(row.argmax()), float(row.max())) for row in sim]


DTYPE = "float32"  # the paper's libraries loaded gte-large in float32; current ones default to its stored float16


def gte_large(revision: str | None = None):
    """The paper's embedding model at its current revision (or the one given), on CPU, in float32."""
    import torch
    from huggingface_hub import model_info
    from sentence_transformers import SentenceTransformer

    revision = revision or model_info(EMBEDDING_MODEL).sha
    model = SentenceTransformer(EMBEDDING_MODEL, revision=revision, device="cpu", model_kwargs={"dtype": getattr(torch, DTYPE)})
    return model, revision


def target_vectors(model, revision: str, targets: list[str], cache_name: str):
    """Normalised embeddings of the targets, kept in OUT/<cache_name>_<hash of targets, revision and dtype>.npy."""
    import numpy as np

    key = hashlib.sha256(("\n".join(targets) + revision + DTYPE).encode("utf-8")).hexdigest()[:16]
    cache = OUT / f"{cache_name}_{key}.npy"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists():
        return np.load(cache)
    started = time.time()
    vecs = model.encode(targets, normalize_embeddings=True, batch_size=32, show_progress_bar=True)
    np.save(cache, vecs)
    print(f"  {len(targets)} targets embedded in {time.time() - started:.0f} s", file=sys.stderr)
    return vecs


def rank(input_vecs, target_vecs, keep: int = KEEP) -> list[list[tuple[int, float]]]:
    """The `keep` most similar targets of each input, best first (unit vectors: the dot product is the cosine)."""
    import numpy as np

    sim = input_vecs @ target_vecs.T
    out = []
    for row in sim:
        top = np.argsort(row)[-keep:][::-1]
        out.append([(int(j), float(row[j])) for j in top])
    return out


def embeddings(inputs: list[str], targets: list[str], cache_name: str = "foodon_gte_large") -> tuple[list[list[tuple[int, float]]], dict]:
    """Cosine similarity of gte-large embeddings; the KEEP best targets of each input, best first."""
    model, revision = gte_large()
    target_vecs = target_vectors(model, revision, targets, cache_name)
    input_vecs = model.encode(inputs, normalize_embeddings=True, batch_size=64)
    return rank(input_vecs, target_vecs), {"model": EMBEDDING_MODEL, "revision": revision, "dtype": DTYPE, "dimensions": int(target_vecs.shape[1])}


def match() -> None:
    import importlib.metadata as md

    OUT.mkdir(parents=True, exist_ok=True)
    foods = read_foods()
    ids, labels = read_targets()
    raw_inputs = [f.name_en.lower() for f in foods]
    raw_targets = [label.lower() for label in labels]

    print("cleaning texts with spaCy", file=sys.stderr)
    clean_inputs = clean_text([f.name_en for f in foods])
    clean_all = clean_text(labels)
    clean_targets, first = unique_clean(clean_all)

    print("fuzzy matching", file=sys.stderr)
    fz = [(first[clean_targets[i]], s) for i, s in fuzzy(clean_inputs, clean_targets)]
    print("TF-IDF matching", file=sys.stderr)
    tf = [(first[clean_targets[i]], s) for i, s in tfidf(clean_inputs, clean_targets)]
    print("embedding with gte-large (CPU)", file=sys.stderr)
    ranked, model = embeddings(raw_inputs, raw_targets)

    with (OUT / "best_matches.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["food_number", "method", "class", "score"])
        for f, a, b, r in zip(foods, fz, tf, ranked, strict=True):
            w.writerow([f.number, "fuzzy", ids[a[0]], f"{a[1]:.6f}"])
            w.writerow([f.number, "tfidf", ids[b[0]], f"{b[1]:.6f}"])
            w.writerow([f.number, "embedding", ids[r[0][0]], f"{r[0][1]:.6f}"])
    with (OUT / "embedding_top100.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["food_number", "rank", "class", "score"])
        for f, r in zip(foods, ranked, strict=True):
            for rank, (j, s) in enumerate(r, 1):
                w.writerow([f.number, rank, ids[j], f"{s:.6f}"])
    versions = {p: md.version(p) for p in ("torch", "sentence-transformers", "transformers", "scikit-learn", "rapidfuzz", "spacy", "en_core_web_sm")}
    run = {"foodon_release": release(), "targets": len(ids), "distinct_cleaned_targets": len(clean_targets), "foods": len(foods), "embedding": model, "versions": versions}
    (OUT / "match_run.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT / 'best_matches.tsv'} and {OUT / 'embedding_top100.tsv'}", file=sys.stderr)


# ---------------------------------------------------------------- NICE-Food's own set-up for NEVO

FOODON_OWL = ROOT / "data" / "external" / "foodon" / "foodon.owl"
NICE_FOOD = "github.com/rivm-syso/nicekg_processing (commit d3d1edb, nevo_processing.ipynb and ontology_processing_tool)"
OBO_IRI = "http://purl.obolibrary.org/obo/"
FOOD_PRODUCT = "FOODON_00001002"  # NICE-Food's root ("Food item" in its notebook; "food product" in FoodOn)
NICE_FOOD_K = 15  # its annotation tool showed 15 candidates (data/cosine/nevo_foodon_simk15)
SETUPS = ("paper", "food product, labels", "NICE-Food")


def nice_food_targets() -> list[dict]:
    """FoodOn's classes under 'food product' and the text NICE-Food embeds for each, made as its code makes them.

    OntologyProcessor (rdflib) takes, for every owl:Class, its first rdfs:label, its first skos:definition or else
    IAO_0000115, and every (predicate, object) whose object is an IRI, each named by its first label or else the
    IRI's last part; filter_subclasses keeps the classes reached from the root by rdfs:subClassOf. EmbeddingPrep
    keeps the relationships named 'subClassOf', drops a class without one, and embeds pandas' JSON of id, prefLabel,
    definition and those relationships. Kept in OUT/foodon_food_product.jsonl."""
    cache = OUT / "foodon_food_product.jsonl"
    if cache.exists():
        with cache.open(encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]
    import pandas as pd
    from rdflib import OWL, RDF, RDFS, Graph, URIRef

    skos_definition = URIRef("http://www.w3.org/2004/02/skos/core#definition")
    iao_definition = URIRef(OBO_IRI + "IAO_0000115")
    print("parsing FoodOn with rdflib, as NICE-Food's OntologyProcessor does", file=sys.stderr)
    g = Graph()
    g.parse(FOODON_OWL, format="xml")

    def ident(iri) -> str:
        return str(iri).split("/")[-1].split("#")[-1]

    def label(u):
        return next((str(x) for x in g.objects(u, RDFS.label)), None)

    def definition(u):
        return next((str(x) for x in g.objects(u, skos_definition)), None) or next((str(x) for x in g.objects(u, iao_definition)), None)

    root = URIRef(OBO_IRI + FOOD_PRODUCT)
    seen, stack, below = {root}, [root], set()
    while stack:  # get_all_subclasses, without recursion
        for s in g.subjects(RDFS.subClassOf, stack.pop()):
            if s not in seen:
                seen.add(s)
                below.add(s)
                stack.append(s)
    ids = {ident(s) for s in below}
    rows = []
    for s in g.subjects(RDF.type, OWL.Class):
        cid = ident(s)
        if cid not in ids:
            continue
        relationships = [{"predicate": label(p) or ident(p), "object": label(o) or ident(o)} for p, o in g.predicate_objects(s) if isinstance(o, URIRef) and o != s]
        parents = [r for r in relationships if r["predicate"] == "subClassOf"]
        if not parents:
            continue
        pref, dfn = label(s), definition(s)
        text = pd.Series({"id": cid, "prefLabel": pref, "definition": dfn, "relationships": parents}).to_json()
        rows.append({"class": cid, "label": pref, "definition": dfn, "parents": [r["object"] for r in parents], "text": text})
    rows.sort(key=lambda r: r["class"])  # EmbeddingPrep's groupby sorts by id
    OUT.mkdir(parents=True, exist_ok=True)
    with cache.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    meta = {"root": FOOD_PRODUCT, "reached": len(ids), "kept": len(rows), "subClassOf_named": label(RDFS.subClassOf) or ident(RDFS.subClassOf)}
    (OUT / "foodon_food_product.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return rows


def nice_food() -> None:
    """Rank FoodOn for each TACO food in two more set-ups: NICE-Food's (classes under food product, its JSON text)
    and the paper's label text restricted to the same classes, which separates the effect of the filter from that
    of the text. Writes OUT/setups_top100.tsv (food_number, setup, rank, class, score)."""
    foods = read_foods()
    ids, labels = read_targets()
    sub = nice_food_targets()
    model, revision = gte_large()
    print(f"NICE-Food's set-up: {len(sub)} classes under {FOOD_PRODUCT}", file=sys.stderr)
    vec_nice = target_vectors(model, revision, [t["text"] for t in sub], "foodon_food_product_nice_food_text")
    vec_all = target_vectors(model, revision, [label.lower() for label in labels], "foodon_gte_large")  # match()'s cache
    index = {c: i for i, c in enumerate(ids)}
    under = [t["class"] for t in sub if t["class"] in index]
    ranked = {
        "NICE-Food": (rank(model.encode([f.name_en for f in foods], normalize_embeddings=True, batch_size=64), vec_nice), [t["class"] for t in sub]),
        "food product, labels": (rank(model.encode([f.name_en.lower() for f in foods], normalize_embeddings=True, batch_size=64), vec_all[[index[c] for c in under]]), under),
    }
    with (OUT / "setups_top100.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["food_number", "setup", "rank", "class", "score"])
        for setup, (rows, classes) in ranked.items():
            for f, r in zip(foods, rows, strict=True):
                for k, (j, s) in enumerate(r, 1):
                    w.writerow([f.number, setup, k, classes[j], f"{s:.6f}"])
    tokenizer = getattr(model, "tokenizer", None)
    run = {"code": NICE_FOOD, "classes_under_food_product": len(sub), "of_them_in_index": len(under), "revision": revision,
           "lower_cases_input": bool(getattr(tokenizer, "do_lower_case", False)), "example_text": sub[0]["text"] if sub else ""}
    (OUT / "setups_run.json").write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT / 'setups_top100.tsv'}", file=sys.stderr)


# ---------------------------------------------------------------- NEVO's foods in NICE-Food

NEVO_GRAPHS = (ROOT / "data" / "external" / "nice-food" / "nevo21_graph.ttl", ROOT / "data" / "external" / "nice-food" / "nevo23_graph.ttl")
NEVO_SHEET = OUT / "nevo_unmapped_candidates.csv"  # holds NEVO's names: build/ only, never committed


@dataclass(frozen=True)
class NevoItem:
    item: str  # its prefixed name in the graph, e.g. nevocode21:1
    name_en: str  # RIVM's English name (not to be redistributed)
    foodon: str  # the FoodOn class NICE-Food typed it with, or ""


def read_nevo() -> list[NevoItem]:
    """NICE-Food's NEVO food items, read block by block (a block is one subject, ended by ' .')."""
    items = []
    for path in NEVO_GRAPHS:
        for block in path.read_text(encoding="utf-8").split(" .\n"):
            if "fio:FoodItem" not in block:
                continue
            subject = block.strip().split(None, 1)[0]
            names = re.findall(r'skos:prefLabel\s+"((?:[^"\\]|\\.)*)"@en', block)
            classes = sorted(set(re.findall(r"FOODON_\d{8}", block)))
            if not names or len(classes) > 1:
                raise ValueError(f"{path.name} {subject}: {len(names)} English names, {len(classes)} FoodOn classes")
            items.append(NevoItem(subject, json.loads(f'"{names[0]}"'), classes[0] if classes else ""))
    return items


def nevo() -> None:
    """The three set-ups on NICE-Food's NEVO items: for the 1,300 NICE-Food typed, the rank of its class (a second
    reference, made by NICE-Food's annotators); for the others, the 15 best candidates of the set-up that ranks NICE-Food's
    classes best, as a sheet for a person to choose from. Writes OUT/nevo_ranks.tsv (item codes and ranks only) and
    the sheet NEVO_SHEET (with NEVO's names, in build/ only)."""
    items = read_nevo()
    ids, labels = read_targets()
    sub = nice_food_targets()
    model, revision = gte_large()
    vec_all = target_vectors(model, revision, [label.lower() for label in labels], "foodon_gte_large")
    vec_nice = target_vectors(model, revision, [t["text"] for t in sub], "foodon_food_product_nice_food_text")
    index = {c: i for i, c in enumerate(ids)}
    under = [t["class"] for t in sub if t["class"] in index]
    lower = model.encode([i.name_en.lower() for i in items], normalize_embeddings=True, batch_size=64)
    raw = model.encode([i.name_en for i in items], normalize_embeddings=True, batch_size=64)
    ranked = {"paper": (rank(lower, vec_all), ids), "food product, labels": (rank(lower, vec_all[[index[c] for c in under]]), under),
              "NICE-Food": (rank(raw, vec_nice), [t["class"] for t in sub])}
    typed = [k for k, i in enumerate(items) if i.foodon]
    best_setup, best_hits = None, -1
    with (OUT / "nevo_ranks.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["item", "setup", "rank_of_nice_food_class"])
        for setup, (rows, classes) in ranked.items():
            hits = 0
            for k in typed:
                position = next((r for r, (j, _) in enumerate(rows[k], 1) if classes[j] == items[k].foodon), 0)
                hits += 0 < position <= NICE_FOOD_K
                w.writerow([items[k].item, setup, position])
            if hits > best_hits:
                best_setup, best_hits = setup, hits
    label_of = dict(zip(ids, labels, strict=True))
    rows, classes = ranked[best_setup]
    with NEVO_SHEET.open("w", encoding="utf-8", newline="") as fh:  # semicolons, as Excel reads CSV in Portuguese
        w = csv.writer(fh, delimiter=";", lineterminator="\r\n")
        w.writerow(["item", "name_en", "rank", "foodon_class", "foodon_label", "score", "decision (rank, other class, or none)", "chosen_class", "justification"])
        for k, i in enumerate(items):
            if i.foodon:
                continue
            for r, (j, s) in enumerate(rows[k][:NICE_FOOD_K], 1):
                w.writerow([i.item, i.name_en, r, classes[j], label_of.get(classes[j], ""), f"{s:.3f}", "", "", ""])
    meta = {"items": len(items), "typed": len(typed), "untyped": len(items) - len(typed), "sheet_setup": best_setup,
            "classes_used": len({i.foodon for i in items if i.foodon}),
            "classes_under_food_product": len({i.foodon for i in items if i.foodon} & {t["class"] for t in sub})}
    (OUT / "nevo_run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    reach = {setup: {"targets": f"{len(classes)} {'JSON texts' if setup == 'NICE-Food' else 'labels'}",
                     "reachable": sum(1 for k in typed if items[k].foodon in set(classes))} for setup, (_, classes) in ranked.items()}
    (OUT / "nevo_reach.json").write_text(json.dumps(reach, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT / 'nevo_ranks.tsv'} and {NEVO_SHEET} ({meta['untyped']} items, set-up {best_setup})", file=sys.stderr)


# ---------------------------------------------------------------- the English names: American or British

VARIANTS_DIR = ROOT / "build" / "english_variants"
REVIEWED_NAMES = ROUND / "baseline" / "data" / "labels" / "food_names_en.csv"  # mixed, as the reviewers saw them
NAME_VERSIONS = ("mixed", "american", "british")


PAIRED_TESTS = (("american", "mixed"), ("american", "british"))


def mcnemar(rows: list[dict[str, str]], foods: set[str], a: str, b: str, k: int) -> tuple[int, int, float]:
    """Exact two-sided McNemar test: the foods only version a ranks within the top k, those only b does, and p."""
    def within(version: str) -> set[str]:
        return {r["food_number"] for r in rows if r["version"] == version and r["food_number"] in foods and 0 < int(r["embedding_rank"]) <= k}
    in_a, in_b = within(a), within(b)
    only_a, only_b = len(in_a - in_b), len(in_b - in_a)
    m = only_a + only_b
    p = min(1.0, 2 * sum(math.comb(m, i) for i in range(min(only_a, only_b) + 1)) / 2 ** m) if m else 1.0
    return only_a, only_b, p


def names_variants() -> None:
    """The paper's three methods under each version of the English names (scripts/food_names_variants.py): the
    mixed one the reviewers saw, the American as FoodOn writes, the British as NICE-Food's NEVO writes. FoodOn's
    cleaned labels are computed once and its embeddings come from match()'s cache. Writes OUT/names_variants.tsv."""
    foods = read_foods()
    ids, labels = read_targets()
    paths = {"mixed": REVIEWED_NAMES, "american": VARIANTS_DIR / "american.csv", "british": VARIANTS_DIR / "british.csv"}
    names = {}
    for version, path in paths.items():
        with path.open(encoding="utf-8", newline="") as fh:
            names[version] = {int(r["food_number"]): r["name_en"] for r in csv.DictReader(fh)}
    print("cleaning FoodOn's labels with spaCy", file=sys.stderr)
    clean_targets, first = unique_clean(clean_text(labels))
    model, revision = gte_large()
    vec_all = target_vectors(model, revision, [label.lower() for label in labels], "foodon_gte_large")
    with (OUT / "names_variants.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["version", "food_number", "name_changed", "fuzzy_hit", "tfidf_hit", "embedding_rank"])
        for version in NAME_VERSIONS:
            print(f"version {version}", file=sys.stderr)
            texts = [names[version][f.number] for f in foods]
            clean_inputs = clean_text(texts)
            fz = fuzzy(clean_inputs, clean_targets)
            tf = tfidf(clean_inputs, clean_targets)
            ranked = rank(model.encode([t.lower() for t in texts], normalize_embeddings=True, batch_size=64), vec_all)
            for f, a, b, r in zip(foods, fz, tf, ranked, strict=True):
                position = next((k for k, (j, _) in enumerate(r, 1) if ids[j] == f.truth), 0)
                w.writerow([version, f.number, "yes" if names[version][f.number] != names["mixed"][f.number] else "no",
                            "yes" if ids[first[clean_targets[a[0]]]] == f.truth else "no",
                            "yes" if ids[first[clean_targets[b[0]]]] == f.truth else "no", position])
    print(f"wrote {OUT / 'names_variants.tsv'}", file=sys.stderr)


# ---------------------------------------------------------------- the hybrid: top K to Claude


def read_top(k: int) -> dict[int, list[str]]:
    top: dict[int, list[str]] = {}
    with (OUT / "embedding_top100.tsv").open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            if int(r["rank"]) <= k:
                top.setdefault(int(r["food_number"]), []).append(r["class"])
    return top


def hybrid(model: str, k: int) -> None:
    import anthropic

    if model not in THINKING_OFF:
        raise SystemExit(f"model must be one of {sorted(THINKING_OFF)}")
    foods = read_foods()
    ids, labels = read_targets()
    label_of = dict(zip(ids, (label.lower() for label in labels), strict=True))
    class_of = {v: c for c, v in label_of.items()}
    top = read_top(k)
    path = OUT / f"hybrid_{model}_k{k}.tsv"
    done: set[int] = set()
    if path.exists():
        with path.open(encoding="utf-8", newline="") as fh:
            done = {int(r["food_number"]) for r in csv.DictReader(fh, delimiter="\t")}
    client = anthropic.Anthropic()
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        if new:
            w.writerow(["food_number", "answer", "class", "in_list", "stop_reason"])
        for f in foods:
            if f.number in done:
                continue
            choices = [label_of[c] for c in top[f.number]]
            prompt = PROMPT.format(food=f.name_en.lower(), top=choices)
            response = client.messages.create(
                model=model,
                max_tokens=50,
                system=SYSTEM,
                thinking=THINKING_OFF[model],
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(b.text for b in response.content if b.type == "text")
            answer = text.strip().strip("\"'")  # as the paper's script does
            in_list = answer.lower() in choices
            w.writerow([f.number, answer, class_of.get(answer.lower(), ""), "yes" if in_list else "no", response.stop_reason])
            fh.flush()
    meta = {"model": model, "paper_model": PAPER_MODEL[model], "k": k, "max_tokens": 50, "thinking": THINKING_OFF[model], "temperature": "default (the API rejects the paper's 0)", "prompt_sha256": hashlib.sha256((SYSTEM + PROMPT).encode("utf-8")).hexdigest()}
    (OUT / f"hybrid_{model}_k{k}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)


# ---------------------------------------------------------------- the per-food table and the report


def read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def reviewers_candidates() -> dict[int, set[str]]:
    """The classes among the candidates the reviewers saw (context.csv), as scripts/foodon_candidate_recall.py reads them."""
    candidate = re.compile(r"^(FOODON_\d+) ")
    with (ROUND / "context.csv").open(encoding="utf-8", newline="") as fh:
        return {int(r["food_number"]): {m[1] for part in filter(None, r["candidates"].split(" | ")) if (m := candidate.match(part))} for r in csv.DictReader(fh)}


def hybrid_runs() -> list[tuple[str, int, Path]]:
    runs = []
    for path in sorted(OUT.glob("hybrid_*_k*.tsv")):
        m = re.fullmatch(r"hybrid_(.+)_k(\d+)\.tsv", path.name)
        if m:
            runs.append((m[1], int(m[2]), path))
    return runs


def table() -> list[dict[str, str]]:
    foods = read_foods()
    best = {(int(r["food_number"]), r["method"]): r["class"] for r in read_tsv(OUT / "best_matches.tsv")}
    rank: dict[int, int] = {}
    truth = {f.number: f.truth for f in foods}
    for r in read_tsv(OUT / "embedding_top100.tsv"):
        if r["class"] == truth[int(r["food_number"])]:
            rank[int(r["food_number"])] = int(r["rank"])
    seen = reviewers_candidates()
    runs = {f"hybrid {m} k{k}": {int(r["food_number"]): r["class"] for r in read_tsv(p)} for m, k, p in hybrid_runs()}
    setup_rank: dict[tuple[int, str], int] = {}
    under: set[str] = set()
    if (OUT / "setups_top100.tsv").exists():
        under = {t["class"] for t in nice_food_targets()}
        for r in read_tsv(OUT / "setups_top100.tsv"):
            if r["class"] == truth[int(r["food_number"])]:
                setup_rank[(int(r["food_number"]), r["setup"])] = int(r["rank"])
    rows = []
    for f in foods:
        row = {"food_number": str(f.number), "group": f.group, "reviewed_class": f.truth, "fuzzy": best[(f.number, "fuzzy")], "tfidf": best[(f.number, "tfidf")], "embedding": best[(f.number, "embedding")], "rank_of_reviewed_class": str(rank.get(f.number, "")), "among_reviewers_candidates": "yes" if f.truth in seen[f.number] else "no"}
        if under:
            row["under_food_product"] = "yes" if f.truth in under else "no"
            for setup in SETUPS[1:]:
                row[f"rank, {setup}"] = str(setup_rank.get((f.number, setup), ""))
        for name, answers in runs.items():
            row[name] = answers.get(f.number, "")
        rows.append(row)
    return rows


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100 * a / b:.1f}%)" if b else "—"


def by_group(rows: list[dict[str, str]], hit) -> list[str]:
    cells = [pct(sum(1 for r in rows if hit(r)), len(rows))]
    for g in GROUPS:
        sub = [r for r in rows if r["group"] == g]
        cells.append(pct(sum(1 for r in sub if hit(r)), len(sub)))
    return cells


def report(rows: list[dict[str, str]]) -> str:
    run = json.loads((OUT / "match_run.json").read_text(encoding="utf-8"))
    sizes = {g: sum(1 for r in rows if r["group"] == g) for g in GROUPS}
    head = f"| Method | All {len(rows)} foods | Agreed ({sizes['agreed']}) | Disagreement ({sizes['disagreement']}) | Reviewed agreement ({sizes['reviewed agreement']}) |"
    sep = "| --- | --- | --- | --- | --- |"
    lines = [
        "# Lemay et al. (2026)'s mapping methods on TACO's foods and FoodOn",
        "",
        "Generated by `scripts/foodon_lemay_methods.py`; checked by `verification/foodon_lemay_methods_check.py`.",
        "",
        f"Negar suggested the methods of {PAPER} for mapping foods to FoodOn. This applies them as the paper's code",
        f"({CODE}) does, with TACO's {len(rows)} English food names as inputs, the {run['targets']} labels of FoodOn",
        f"{run['foodon_release']} as targets, and the class decided in the review (two nutritionists, a third",
        "deciding the rest) as the ground truth. The paper built such reviewed sets as benchmarks; this is one for FoodOn.",
        "",
        "Groups: *agreed*, both reviewers chose the class; *disagreement*, the adjudicator decided between different",
        "choices; *reviewed agreement*, the adjudicator reviewed an agreement under the protocol's rules.",
        "",
        "## Best match (top 1)",
        "",
        head,
        sep,
        "| Fuzzy (`fuzz.ratio`, cleaned text) | " + " | ".join(by_group(rows, lambda r: r["fuzzy"] == r["reviewed_class"])) + " |",
        "| TF-IDF (cosine, cleaned text) | " + " | ".join(by_group(rows, lambda r: r["tfidf"] == r["reviewed_class"])) + " |",
        "| Embeddings (gte-large, cosine) | " + " | ".join(by_group(rows, lambda r: r["embedding"] == r["reviewed_class"])) + " |",
    ]
    for name in (k for k in rows[0] if k.startswith("hybrid ")):
        lines.append(f"| {name.capitalize()} (embedding top K, then Claude) | " + " | ".join(by_group(rows, lambda r, n=name: r[n] == r["reviewed_class"])) + " |")
    lines += [
        "",
        "## Reviewed class among the embeddings' top K",
        "",
        head.replace("| Method |", "| K |"),
        sep,
    ]
    for k in TOP_K:
        lines.append(f"| {k} | " + " | ".join(by_group(rows, lambda r, k=k: r["rank_of_reviewed_class"] != "" and int(r["rank_of_reviewed_class"]) <= k)) + " |")
    if "under_food_product" in rows[0]:
        nice = json.loads((OUT / "setups_run.json").read_text(encoding="utf-8"))
        column = {"paper": "rank_of_reviewed_class", **{s: f"rank, {s}" for s in SETUPS[1:]}}
        within = sum(1 for r in rows if r["under_food_product"] == "yes")
        lines += [
            "",
            "## NICE-Food's set-up",
            "",
            f"NICE-Food mapped NEVO to FoodOn ({NICE_FOOD}) with embeddings too, in another set-up: only the classes",
            f"under `{FOOD_PRODUCT}` (food product), each embedded as a JSON text of its id, label, definition and parents'",
            f"labels, and the {NICE_FOOD_K} most similar shown to a person, who chose. Here the same {nice['classes_under_food_product']} classes,",
            "with the paper's model instead of NICE-Food's OpenAI text-embedding-ada-002. The middle row keeps the",
            "paper's label text on the same classes, so that the effect of the filter and that of the text show apart.",
            f"{within} of the {len(rows)} reviewed classes are under food product; the other {len(rows) - within} the two filtered",
            "set-ups cannot find. NICE-Food's code takes a class's first definition value, text or IRI, and so does this one:",
            "in the pinned FoodOn, FOODON_03301155 (clam (canned)) has an IRI (a SIREN reference) as its definition, a case",
            "to report to FoodOn.",
            "",
            "| Set-up | Targets | Top 1 | Top 5 | Top 15 | Top 100 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        targets = {"paper": f"all {run['targets']} labels", "food product, labels": f"{nice['of_them_in_index']} labels", "NICE-Food": f"{nice['classes_under_food_product']} JSON texts"}
        for setup in SETUPS:
            cells = [pct(sum(1 for r in rows if r[column[setup]] != "" and int(r[column[setup]]) <= k), len(rows)) for k in (1, 5, NICE_FOOD_K, KEEP)]
            lines.append(f"| {setup} | {targets[setup]} | " + " | ".join(cells) + " |")
        lines += [
            "",
            f"Top {NICE_FOOD_K} by group: " + "; ".join(
                f"{setup}: " + ", ".join(f"{g} {c}" for g, c in zip(("all", *GROUPS), by_group(rows, lambda r, s=setup: r[column[s]] != "" and int(r[column[s]]) <= NICE_FOOD_K), strict=True))
                for setup in SETUPS) + ".",
        ]
    if (OUT / "nevo_ranks.tsv").exists():
        meta = json.loads((OUT / "nevo_run.json").read_text(encoding="utf-8"))
        nevo_rows = read_tsv(OUT / "nevo_ranks.tsv")
        reach = json.loads((OUT / "nevo_reach.json").read_text(encoding="utf-8"))
        outside = meta["typed"] - reach["NICE-Food"]["reachable"]
        lines += [
            "",
            "## NEVO's foods in NICE-Food",
            "",
            f"NICE-Food typed {meta['typed']} of its {meta['items']} NEVO items with a FoodOn class ({meta['classes_used']} classes,",
            f"{meta['classes_under_food_product']} of them under food product). Its notebook proposes, for a person to choose from, the",
            f"{NICE_FOOD_K} classes under food product its OpenAI embeddings rank highest; {outside} of the {meta['typed']} items have a class",
            "outside food product, so its annotators also chose beyond those lists. These choices are a second reference,",
            "made independently of this project; they may favour embedding methods, as at least part of them came from such",
            "lists. The same three set-ups, with NEVO's English names (British, as RIVM writes them) as inputs:",
            "",
            "| Set-up | Targets | NICE-Food's classes among them | Top 1 | Top 5 | Top 15 | Top 100 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for setup in SETUPS:
            ranks = [int(r["rank_of_nice_food_class"]) for r in nevo_rows if r["setup"] == setup]
            cells = [pct(sum(1 for x in ranks if 0 < x <= k), len(ranks)) for k in (1, 5, NICE_FOOD_K, KEEP)]
            lines.append(f"| {setup} | {reach[setup]['targets']} | {pct(reach[setup]['reachable'], len(ranks))} | " + " | ".join(cells) + " |")
        lines += [
            "",
            f"For the {meta['untyped']} NEVO items without a FoodOn class, `build/lemay_methods/nevo_unmapped_candidates.csv` lists the",
            f"{NICE_FOOD_K} best candidates of the {meta['sheet_setup']} set-up (the one ranking NICE-Food's classes best) for a person",
            "to choose from. It holds NEVO's names, which may not be redistributed, so it stays out of git; this report gives",
            "counts only.",
        ]
    if (OUT / "names_variants.tsv").exists():
        variant_rows = read_tsv(OUT / "names_variants.tsv")
        changed = {r["food_number"] for r in variant_rows if r["name_changed"] == "yes"}

        def cells(version: str, only_changed: bool) -> list[str]:
            sub = [r for r in variant_rows if r["version"] == version and (not only_changed or r["food_number"] in changed)]
            n = len(sub)
            hits = [sum(1 for r in sub if r[m] == "yes") for m in ("fuzzy_hit", "tfidf_hit")]
            ranks = [sum(1 for r in sub if 0 < int(r["embedding_rank"]) <= k) for k in (1, 5, NICE_FOOD_K, KEEP)]
            return [pct(h, n) for h in (*hits, *ranks)]

        describe = {"mixed": "mixed, as reviewed", "american": "American, as FoodOn writes", "british": "British, as NICE-Food's NEVO writes"}
        official = FOOD_NAMES_EN.read_bytes()
        applied = next((v for v in NAME_VERSIONS[1:] if (VARIANTS_DIR / f"{v}.csv").read_bytes() == official), None)
        lines += [
            "",
            "## The English names: American or British",
            "",
            "FoodOn's own labels are mostly American English (its classes imported from EFSA FoodEx2 British), NEVO's",
            "English names, written by RIVM and used as they come by NICE-Food, British, and TACO-RDF's own translation",
            "as reviewed mixed both. `scripts/food_names_variants.py` writes two consistent versions, changing each word",
            "to the form FoodOn, or NEVO, uses more often, and only in dialect (`verification/food_names_variants_check.py`",
            f"checks them with VarCon). {len(changed)} foods have a different name in at least one version."
            + (f" The {applied} version is now the published one (data/labels/food_names_en.csv)." if applied else ""),
            "",
            "| Names | Foods | Fuzzy top 1 | TF-IDF top 1 | Embeddings top 1 | Top 5 | Top 15 | Top 100 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for only in (False, True):
            for version in NAME_VERSIONS:
                lines.append(f"| {describe[version]} | {'the ' + str(len(changed)) + ' renamed' if only else 'all ' + str(len(rows))} | " + " | ".join(cells(version, only)) + " |")
        tests = [f"{a} against {b}, top {k}: only {a} {x}, only {b} {y}, p = {p:.3f}"
                 for a, b in PAIRED_TESTS for k in (1, 5, NICE_FOOD_K) for x, y, p in [mcnemar(variant_rows, changed, a, b, k)]]
        lines += ["", f"Paired test on the {len(changed)} renamed foods (exact McNemar, two-sided, on whether the embeddings rank the "
                  "reviewed class within the top K): " + "; ".join(tests) + "."]
    lines += [
        "",
        "For comparison, the unranked candidates the reviewers saw (about four per food: OLS search, name, NEVO and",
        "TACO neighbours, history) held the reviewed class for "
        + ", ".join(f"{g} {c}" for g, c in zip(("all", *GROUPS), by_group(rows, lambda r: r["among_reviewers_candidates"] == "yes"), strict=True))
        + ".",
        "",
        "## How this run differs from the paper",
        "",
        f"- Embedding model `{run['embedding']['model']}` at revision `{run['embedding']['revision']}`, on CPU, in {run['embedding'].get('dtype', 'the stored dtype')} as the paper's",
        "  libraries loaded it (current ones load its stored float16 unless told otherwise); on the paper's own NHANES data",
        "  this reproduces every published embedding score to 1.3e-6 (`verification/foodon_lemay_replication_check.py`).",
        "  Library versions in `build/lemay_methods/match_run.json`.",
        "- Inputs are the project's own English names (all with status `draft`); TACO publishes Portuguese names only.",
        "- The targets are every class of the pinned FoodOn index, including classes that are not foods (organisms, for",
        "  instance), as the paper used each target database whole.",
        "- The paper lists distinct cleaned targets with `list(set(...))`, whose order varies; here they keep first-seen",
        "  order, so ties resolve the same way in every run.",
        "- Hybrid: the paper's models (claude-3-haiku-20240307, claude-sonnet-4-20250514) are retired; their current",
        "  successors run with the paper's prompt, `max_tokens` 50 and thinking off. The API rejects the paper's",
        "  `temperature` 0, so it is left at its default, and answers can vary between runs.",
        "",
        "These are measures of automatic suggestions. Where a method and the review differ, the review's class is the",
        "reference, and the differences are cases for a person to look at, not errors of either. The per-food results",
        "are in `analysis/data/foodon_lemay_methods.csv`.",
    ]
    return "\n".join(lines) + "\n"


def write_report() -> None:
    rows = table()
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    with TABLE.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    REPORT.write_text(report(rows), encoding="utf-8")
    print(f"wrote {REPORT} and {TABLE}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("match", help="fuzzy, TF-IDF and embeddings (needs the paper's libraries)")
    sub.add_parser("nice-food", help="NICE-Food's set-up and the food-product filter alone (after match; needs the paper's libraries and rdflib)")
    sub.add_parser("names-variants", help="the three methods under the current, American and British English names (after match and food_names_variants.py)")
    sub.add_parser("nevo", help="the three set-ups on NICE-Food's NEVO items, and a candidate sheet for those without FoodOn (after nice-food)")
    h = sub.add_parser("hybrid", help="the embeddings' top K to Claude (needs the anthropic package and credentials)")
    h.add_argument("--model", required=True, choices=sorted(THINKING_OFF))
    h.add_argument("--k", type=int, required=True, choices=(5, 10))
    sub.add_parser("report", help="write the per-food table and the report from the saved results")
    args = parser.parse_args()
    if args.command == "match":
        match()
    elif args.command == "nice-food":
        nice_food()
    elif args.command == "names-variants":
        names_variants()
    elif args.command == "nevo":
        nevo()
    elif args.command == "hybrid":
        hybrid(args.model, args.k)
    else:
        write_report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
