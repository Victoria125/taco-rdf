# ruff: noqa: E501
"""Check that scripts/foodon_lemay_methods.py reproduces Lemay et al. (2026) on the paper's own data.

The paper's NHANES-to-DFG2 experiment (NLP_experiments/nhanes/nhanes_experiment_4.py in its repository) published,
for each of its 1,304 inputs, the best match and score of the fuzzy, TF-IDF and embedding methods
(results/csv_files/nhanes_experiment_4.csv), and their accuracies (results/accuracy_tables/). This runs the
script's own functions on the same inputs and targets, read as the paper's util.load_nhanes reads them, and checks:

1. The paper's metric, as read here: an item is correct when it has no match in DFG2 and the score is under 0.95,
   or when it has one, the score is at least 0.95 and the match is its target. Recomputed from the paper's
   per-item CSV, it gives the paper's published accuracies exactly; and the CSV lists the same items.
2. The run against the paper, item by item: the best score is the paper's (to 1e-9 for fuzzy and TF-IDF, 1e-4 for
   the embeddings, as library versions differ). The best score does not depend on the order of the targets;
   which target wins a tie does, and the paper's `list(set(...))` order varies between runs. So where the two
   matches differ, the paper's match must score as high as the run's (a tie).
   Strict for the embeddings, the method NICE-Food and the paper's hybrid build on: with gte-large in float32
   (26 November 2026) all 1,304 scores agree to 1.3e-6 and every match is the paper's. For the fuzzy and TF-IDF
   baselines, about 160 and 25 items differ slightly in score, mostly with the same match: their texts are
   cleaned by spaCy, whose version the paper does not pin. spaCy 3.8.18 with en_core_web_sm 3.8.0 is used here;
   spaCy 3.7.5 with 3.7.1 agrees much less (823 and 379 equal scores instead of 1,147 and 1,279), so the paper's
   was a 3.8 release, but which one is not established. These are reported as known differences, and fail only
   with --strict-baselines.
3. Lean 4: build/verification/LemayReplication.lean lists, for each item, the facts read from the paper's CSV and
   the comparison of check 2; Lean counts the paper's correct items for each method and the items where the run
   agrees, and checks them against Python's counts. Mutants, each changing one fact so that a count changes, and
   a count off by one, are rejected.
4. Mutants of check 2: it fails when one of the paper's scores is changed, and when one of the paper's matches is
   replaced by a target that does not tie.

The paper's files are fetched at a pinned commit into build/external/lemay_paper/ (outside git: the repository
declares no licence). They are read as data; none of the paper's code is run.

    $env:PYTHONPATH = "src"; <env>/python verification/foodon_lemay_replication_check.py
    $env:PYTHONPATH = "src"; <env>/python verification/foodon_lemay_replication_check.py --skip-embeddings
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lm = load("foodon_lemay_methods")
COMMIT = "eef9b62288071e0ac8e2b0318ceabc75942fed8d"  # main on 2026-07-22
RAW = f"https://raw.githubusercontent.com/RichardStoker-USDA/usda-food-mapping/{COMMIT}/NLP_experiments/"
LABELS, TARGETS, RESULTS, ACCURACY = ("data/nhanes_dfg2_labels.csv", "data/dfg2_food_descriptions.csv",
                                      "results/csv_files/nhanes_experiment_4.csv",
                                      "results/accuracy_tables/nhanes_experiment_4_accuracy.csv")
PAPER_DIR = ROOT / "build" / "external" / "lemay_paper" / COMMIT[:7]
OUT = ROOT / "build" / "lemay_methods" / "replication_nhanes.tsv"
LEAN_DIR = ROOT / "verification" / "lean"
CERTIFICATE = ROOT / "build" / "verification" / "LemayReplication.lean"
THRESHOLD = 0.95  # the paper's, for every method
METHODS = ("fuzzy", "tfidf", "embed")
TOLERANCE = {"fuzzy": 1e-9, "tfidf": 1e-9, "embed": 1e-4}


def fetch() -> None:
    for name in (LABELS, TARGETS, RESULTS, ACCURACY):
        path = PAPER_DIR / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(RAW + name, timeout=60) as response:
                path.write_bytes(response.read())


def rows(name: str) -> list[dict[str, str]]:
    with (PAPER_DIR / name).open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


@dataclass(frozen=True)
class Item:
    text: str  # the input, lower case
    target: str  # its DFG2 description, lower case
    label: int  # 1: the target is its match; 0: DFG2 has no match for it


def items() -> list[Item]:
    """As util.load_nhanes: descriptions in lower case, the first row of each input kept."""
    out, seen = [], set()
    for r in rows(LABELS):
        text = r["ingred_desc"].lower()
        if text not in seen:
            seen.add(text)
            out.append(Item(text, r["simple_name"].lower(), int(r["label"])))
    return out


def targets() -> list[str]:
    """DFG2's descriptions in lower case, each once (the paper takes list(set(...)); file order here)."""
    return list(dict.fromkeys(r["simple_name"].lower() for r in rows(TARGETS)))


@dataclass(frozen=True)
class Answer:
    match: str
    score: float  # on the paper's scale: fuzzy 0-100, the others 0-1


def paper_answers() -> list[dict[str, Answer]]:
    return [{m: Answer(r[f"match_{m}"], float(r[f"score_{m}"])) for m in METHODS} for r in rows(RESULTS)]


def correct(item: Item, a: Answer) -> bool:
    above = a.score >= THRESHOLD
    return (item.label == 0 and not above) or (item.label == 1 and above and a.match == item.target)


# ---------------------------------------------------------------- the run, with the script's functions


@dataclass
class Run:
    methods: tuple[str, ...]
    answers: list[dict[str, Answer]]
    clean_of: dict[str, str]  # raw target -> cleaned
    pair: dict  # method -> function (input index, raw target) -> score, or None when not known


def run(xs: list[Item], ts: list[str], with_embeddings: bool) -> Run:
    from rapidfuzz import fuzz
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    clean_in = lm.clean_text([x.text for x in xs])
    clean_all = lm.clean_text(ts)
    clean_t, first = lm.unique_clean(clean_all)
    clean_of = dict(zip(ts, clean_all, strict=True))
    answers: list[dict[str, Answer]] = [{} for _ in xs]
    for i, (j, s) in enumerate(lm.fuzzy(clean_in, clean_t)):
        answers[i]["fuzzy"] = Answer(ts[first[clean_t[j]]], s * 100.0)
    for i, (j, s) in enumerate(lm.tfidf(clean_in, clean_t)):
        answers[i]["tfidf"] = Answer(ts[first[clean_t[j]]], s)
    # pair scores for the tie test, computed here, not by the script
    vectorizer = TfidfVectorizer().fit(clean_in + clean_t)
    sim = cosine_similarity(vectorizer.transform(clean_in), vectorizer.transform(clean_t))
    column = {c: k for k, c in enumerate(clean_t)}
    pair = {"fuzzy": lambda i, t: fuzz.ratio(clean_in[i], clean_of[t]) if t in clean_of else None,
            "tfidf": lambda i, t: float(sim[i, column[clean_of[t]]]) if t in clean_of else None}
    methods: tuple[str, ...] = ("fuzzy", "tfidf")
    if with_embeddings:
        ranked, _ = lm.embeddings([x.text for x in xs], ts, cache_name="lemay_nhanes_dfg2")
        top = [{ts[j]: s for j, s in r} for r in ranked]
        for i, r in enumerate(ranked):
            answers[i]["embed"] = Answer(ts[r[0][0]], r[0][1])
        pair["embed"] = lambda i, t: top[i].get(t)  # None beyond the 100 best: not a tie
        methods += ("embed",)
    return Run(methods, answers, clean_of, pair)


@dataclass(frozen=True)
class Comparison:
    score_equal: bool
    same: bool  # the same match (for fuzzy and TF-IDF, the same cleaned target)
    tie: bool  # different matches, the paper's scoring as high as the run's

    @property
    def agrees(self) -> bool:
        return self.score_equal and (self.same or self.tie)


def compare(paper: list[dict[str, Answer]], r: Run) -> list[dict[str, Comparison]]:
    out = []
    for i, (p, mine) in enumerate(zip(paper, r.answers, strict=True)):
        row = {}
        for m in r.methods:
            a, b = p[m], mine[m]
            tolerance = TOLERANCE[m] * (100.0 if m == "fuzzy" else 1.0)
            score_equal = abs(a.score - b.score) <= tolerance
            if m == "embed":
                same = a.match == b.match
            else:
                same = a.match in r.clean_of and r.clean_of[a.match] == r.clean_of[b.match]
            theirs = None if same else r.pair[m](i, a.match)
            tie = not same and theirs is not None and abs(theirs - b.score) <= tolerance
            row[m] = Comparison(score_equal, same, tie)
        out.append(row)
    return out


# ---------------------------------------------------------------- Lean


def write_lean(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def lean(path: Path) -> bool:
    return subprocess.run(["lean", str(path)], cwd=LEAN_DIR, capture_output=True).returncode == 0


@dataclass(frozen=True)
class Fact:
    label: bool
    above: tuple[bool, ...]  # the paper's score at least 0.95, per method in METHODS
    is_target: tuple[bool, ...]  # the paper's match is the item's target
    agrees: tuple[bool, ...]  # the run agrees with the paper, per method run


def facts(xs: list[Item], paper: list[dict[str, Answer]], cmp: list[dict[str, Comparison]], methods: tuple[str, ...]) -> list[Fact]:
    return [Fact(x.label == 1, tuple(p[m].score >= THRESHOLD for m in METHODS), tuple(p[m].match == x.target for m in METHODS),
                 tuple(c[m].agrees for m in methods)) for x, p, c in zip(xs, paper, cmp, strict=True)]


def counts(fs: list[Fact], n_run: int) -> tuple[list[int], list[int]]:
    paper = [sum((not f.label and not f.above[m]) or (f.label and f.above[m] and f.is_target[m]) for f in fs) for m in range(len(METHODS))]
    agree = [sum(f.agrees[m] for f in fs) for m in range(n_run)]
    return paper, agree


def certificate(fs: list[Fact], paper: list[int], agree: list[int]) -> str:
    def b(xs) -> str:
        return "[" + ", ".join(str(x).lower() for x in xs) + "]"
    body = ",\n  ".join(f"⟨{str(f.label).lower()}, {b(f.above)}, {b(f.is_target)}, {b(f.agrees)}⟩" for f in fs)
    below = sum(not f.label and not f.above[0] for f in fs)
    return f"""/-! Generated by verification/foodon_lemay_replication_check.py from Lemay et al. (2026)'s NHANES-to-DFG2
results (commit {COMMIT[:7]}) and a run of scripts/foodon_lemay_methods.py on the same data. -/
namespace LemayReplication

/-- One input. Lists are per method: fuzzy, TF-IDF, embeddings (agrees: the methods run). -/
structure Item where
  label : Bool      -- DFG2 has a match for it
  above : List Bool -- the paper's score is at least the threshold 0.95
  isTarget : List Bool -- the paper's match is its target
  agrees : List Bool -- the run's score is the paper's, and its match is the paper's or ties with it

def items : List Item := [
  {body}]

/-- The paper's metric (util.compute_accuracy_with_tresholding). -/
def correct (m : Nat) (x : Item) : Bool :=
  (!x.label && !(x.above.getD m false)) || (x.label && x.above.getD m false && x.isTarget.getD m false)
def count (p : Item → Bool) : Nat := (items.filter p).length

theorem items_n : items.length = {len(fs)} := by decide +kernel
theorem paper_correct : (List.range 3).map (fun m => count (correct m)) = {paper} := by decide +kernel
theorem run_agrees : (List.range {len(agree)}).map (fun m => count (fun x => x.agrees.getD m false)) = {agree} := by decide +kernel
/-- Items without a match whose fuzzy score is under 0.95 (fuzzy scores run from 0 to 100). -/
theorem fuzzy_below : count (fun x => !x.label && !(x.above.getD 0 false)) = {below} := by decide +kernel

end LemayReplication
"""


def lean_mutants(fs: list[Fact], paper: list[int], agree: list[int], text: str, problems: list[str]) -> None:
    def flip_label(f: Fact) -> Fact:
        return replace(f, label=not f.label)

    def flip_target(f: Fact) -> Fact:
        return replace(f, is_target=(f.is_target[0], not f.is_target[1], *f.is_target[2:]))

    def flip_agree(f: Fact) -> Fact:
        return replace(f, agrees=(not f.agrees[0], *f.agrees[1:]))

    with tempfile.TemporaryDirectory() as tmp:
        for k, (name, change) in enumerate([("an item's label flipped", flip_label),
                                            ("a TF-IDF match read as the target", flip_target),
                                            ("a fuzzy agreement flipped", flip_agree)]):
            index = next((i for i, f in enumerate(fs) if counts([change(f)], len(agree)) != counts([f], len(agree))), None)
            if index is None:
                problems.append(f"3. no item where the mutant '{name}' changes a count")
                continue
            mutated = [change(f) if i == index else f for i, f in enumerate(fs)]
            path = Path(tmp) / f"Mutant{k}.lean"
            write_lean(path, certificate(mutated, paper, agree))
            if lean(path):
                problems.append(f"3. Lean accepted the mutant '{name}'")
            else:
                print(f"   Lean rejected the mutant '{name}' (item {index})")
        off = text.replace(f"(fun m => count (correct m)) = [{paper[0]}", f"(fun m => count (correct m)) = [{paper[0] + 1}", 1)
        path = Path(tmp) / "Mutant9.lean"
        write_lean(path, off)
        if off == text or lean(path):
            problems.append("3. Lean accepted the mutant 'a count off by one' (or it changed nothing)")
        else:
            print("   Lean rejected the mutant 'a count off by one'")


# ---------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-embeddings", action="store_true", help="fuzzy and TF-IDF only (no model download)")
    parser.add_argument("--strict-baselines", action="store_true", help="count the fuzzy and TF-IDF differences as failures")
    args = parser.parse_args()
    problems: list[str] = []
    fetch()
    xs, ts, paper = items(), targets(), paper_answers()

    # 1. the metric
    listed = [(r["input_desc"], r["target_desc"], int(r["label"])) for r in rows(RESULTS)]
    if listed != [(x.text, x.target, x.label) for x in xs]:
        problems.append("1. the paper's CSV does not list the items load_nhanes gives")
    published = {r["method"]: float(r["accuracy"]) for r in rows(ACCURACY)}
    paper_hits = {m: sum(correct(x, p[m]) for x, p in zip(xs, paper, strict=True)) for m in METHODS}
    for m in METHODS:
        if paper_hits[m] / len(xs) != published[m]:
            problems.append(f"1. {m}: {paper_hits[m]}/{len(xs)} correct by the metric read here, published {published[m]}")
    print(f"1. {len(xs)} items, {sum(x.label == 0 for x in xs)} without a match in DFG2's {len(ts)} descriptions; the paper's "
          "accuracies recomputed: " + ", ".join(f"{m} {paper_hits[m]}/{len(xs)} = {paper_hits[m] / len(xs):.4f} (published {published[m]:.4f})" for m in METHODS))

    # 2. the run
    r = run(xs, ts, not args.skip_embeddings)
    cmp = compare(paper, r)
    for m in r.methods:
        c = [row[m] for row in cmp]
        worst = max(abs(p[m].score - a[m].score) for p, a in zip(paper, r.answers, strict=True))
        mine = sum(correct(x, a[m]) for x, a in zip(xs, r.answers, strict=True))
        print(f"2. {m}: scores equal {sum(x.score_equal for x in c)}/{len(c)} (largest difference {worst:.2e}); "
              f"same match {sum(x.same for x in c)}, tie {sum(x.tie for x in c)}, other {sum(not x.same and not x.tie for x in c)}; "
              f"accuracy of this run by the paper's metric {mine}/{len(xs)} = {mine / len(xs):.4f}")
        bad = [i for i, x in enumerate(c) if not x.agrees]
        if bad and (m == "embed" or args.strict_baselines):
            problems.append(f"2. {m}: {len(bad)} items disagree with the paper, first {[(xs[i].text, paper[i][m], r.answers[i][m]) for i in bad[:3]]}")
        elif bad:
            print(f"   known difference ({m}, a baseline): {len(bad)} items differ from the paper, in the text cleaning (see the docstring)")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["item", "method", "paper_match", "paper_score", "run_match", "run_score", "same", "tie"])
        for i, (p, a, c) in enumerate(zip(paper, r.answers, cmp, strict=True)):
            for m in r.methods:
                w.writerow([i, m, p[m].match, p[m].score, a[m].match, a[m].score, c[m].same, c[m].tie])

    # 3. Lean
    fs = facts(xs, paper, cmp, r.methods)
    paper_n, agree_n = counts(fs, len(r.methods))
    if paper_n != [paper_hits[m] for m in METHODS]:
        problems.append(f"3. the facts give {paper_n}, check 1 {paper_hits}")
    text = certificate(fs, paper_n, agree_n)
    write_lean(CERTIFICATE, text)
    if not lean(CERTIFICATE):
        problems.append("3. Lean rejected the certificate")
    else:
        print(f"3. Lean: the certificate checks (paper's correct items {paper_n}, run agreeing {agree_n}); mutants:")
        lean_mutants(fs, paper_n, agree_n, text, problems)

    # 4. mutants of check 2
    i0 = 0
    changed_score = [dict(p) for p in paper]
    changed_score[i0]["fuzzy"] = Answer(paper[i0]["fuzzy"].match, paper[i0]["fuzzy"].score + 1.0)
    worst_target = min(ts, key=lambda t: r.pair["fuzzy"](i0, t))
    changed_match = [dict(p) for p in paper]
    changed_match[i0]["fuzzy"] = Answer(worst_target, paper[i0]["fuzzy"].score)
    for name, mutant in (("a paper score changed", changed_score), ("a paper match replaced by a target that does not tie", changed_match)):
        if all(row["fuzzy"].agrees for row in compare(mutant, r)):
            problems.append(f"4. not rejected: {name}")
        else:
            print(f"4. rejected: {name}")

    OUT.with_suffix(".json").write_text(json.dumps({"commit": COMMIT, "items": len(xs), "targets": len(ts), "methods": list(r.methods),
                                                    "paper_correct": paper_n, "run_agrees": agree_n}, indent=2) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
