# ruff: noqa: E501
"""Check build/english_variants (scripts/food_names_variants.py) in independent ways.

1. Read by column position: each version lists the same 597 foods as data/labels/food_names_en.csv, with the
   same Portuguese name, status and note; only English names differ.
2. The names that differ are exactly the table's, each the table's new name.
3. VarCon (SCOWL's list of spellings by dialect, pinned by checksum): the spellings preferred in only one of
   American and British English that each version and the source contain. The American version may keep a British
   spelling only where FoodOn's labels prefer it, the British version an American one only where NEVO's names give
   no British form.
4. Mutants: check 2 fails when a name outside the table is changed, and check 1 when a Portuguese name is changed.
5. The official data/labels/food_names_en.csv is, byte for byte, one of the versions (the applied one) or still the
   reviewed source; which one is reported.

The source is the names round 1's reviewers saw (the round's frozen copy).

    $env:PYTHONPATH = "src"; python verification/food_names_variants_check.py
"""

from __future__ import annotations

import collections
import csv
import hashlib
import importlib.util
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fv = load("food_names_variants")
VARCON = ROOT / "build" / "external" / "varcon" / "varcon.txt"
VARCON_URL = "https://raw.githubusercontent.com/en-wl/wordlist/master/varcon/varcon.txt"
VARCON_SHA256 = "75af63da46ec12d7eb14b9f1ba8d3898d484dd6872755b73c921b215875a3629"  # fetched 28 November 2026
# British spellings the American version keeps because FoodOn's labels use them more, and the reverse for NEVO
KEPT_IN_AMERICAN = {"omelette"}  # FoodOn omelette 7 / omelet 3
KEPT_IN_BRITISH: set[str] = set()


def by_position(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def varcon() -> dict[str, set[str]]:
    if not VARCON.exists():
        VARCON.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(VARCON_URL, timeout=60) as r:
            VARCON.write_bytes(r.read())
    data = VARCON.read_bytes()
    if hashlib.sha256(data).hexdigest() != VARCON_SHA256:
        raise SystemExit(f"{VARCON} is not the pinned VarCon (sha256 differs); delete it to fetch again, or update the pin")
    preferred: dict[str, set[str]] = collections.defaultdict(set)
    for line in data.decode("utf-8", errors="replace").splitlines():
        line = line.split("|", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        for part in line.split("/"):
            if ":" in part:
                tags, word = part.split(":", 1)
                word = word.strip().lower()
                if word and " " not in word:
                    preferred[word] |= {t for t in tags.split() if len(t) == 1 and t in "AB"}
    return preferred


def markers(names: list[str], preferred: dict[str, set[str]]) -> tuple[collections.Counter, collections.Counter]:
    words = collections.Counter(w for n in names for w in re.findall(r"[a-z]+", n.lower()))
    us = collections.Counter({w: c for w, c in words.items() if preferred.get(w, set()) == {"A"} and w != "seed"})
    uk = collections.Counter({w: c for w, c in words.items() if preferred.get(w, set()) == {"B"}})
    return us, uk


def check_rows(source: list[list[str]], version: list[list[str]], name: str) -> list[str]:
    h = source[0]
    if version[0] != h or len(version) != len(source):
        return [f"1. {name}: header or number of rows differs"]
    i_en = h.index("name_en")
    other = [k for k in range(len(h)) if k != i_en]
    return [f"1. {name}: food {a[0]} differs outside the English name" for a, b in zip(source[1:], version[1:], strict=True)
            if [a[k] for k in other] != [b[k] for k in other]]


def check_changes(source: list[list[str]], version: list[list[str]], name: str) -> tuple[list[str], int]:
    i = source[0].index("name_en")
    index = fv.VARIANTS.index(name) + 1
    expected = {n: c[index] for n, c in fv.CHANGES.items() if c[index] is not fv.SAME}
    changed = {int(a[0]): b[i] for a, b in zip(source[1:], version[1:], strict=True) if a[i] != b[i]}
    out = []
    if set(changed) != set(expected):
        out.append(f"2. {name}: changed {sorted(set(changed) - set(expected))[:5]} outside the table, unchanged {sorted(set(expected) - set(changed))[:5]}")
    out += [f"2. {name}: food {n} is {changed[n]!r}, the table says {expected[n]!r}" for n in set(changed) & set(expected) if changed[n] != expected[n]]
    return out, len(changed)


def main() -> int:
    problems: list[str] = []
    source = by_position(fv.SOURCE)
    versions = {v: by_position(fv.OUT / f"{v}.csv") for v in fv.VARIANTS}
    preferred = varcon()
    i = source[0].index("name_en")
    for v, rows in versions.items():
        found = check_rows(source, rows, v)
        more, n = check_changes(source, rows, v)
        problems += found + more
        print(f"1-2. {v}: {len(rows) - 1} foods, {n} English names changed, {len(found) + len(more)} problems")
    for name, rows in (("source", source), *versions.items()):
        us, uk = markers([r[i] for r in rows[1:]], preferred)
        print(f"3. {name}: VarCon American-only spellings {dict(us) or 'none'}; British-only {dict(uk) or 'none'}")
        if name == "american" and set(uk) - KEPT_IN_AMERICAN:
            problems.append(f"3. american keeps British spellings {sorted(set(uk) - KEPT_IN_AMERICAN)}")
        if name == "british" and set(us) - KEPT_IN_BRITISH:
            problems.append(f"3. british keeps American spellings {sorted(set(us) - KEPT_IN_BRITISH)}")
    # 4. mutants
    am = versions["american"]
    outside = next(k for k in range(1, len(am)) if int(am[k][0]) not in fv.CHANGES)
    m1 = [r[:] for r in am]
    m1[outside][i] += " x"
    m2 = [r[:] for r in am]
    m2[1][source[0].index("name_pt")] += " x"
    for label, result in (("a name changed outside the table", check_changes(source, m1, "american")[0]),
                          ("a Portuguese name changed", check_rows(source, m2, "american"))):
        print(f"4. {'rejected' if result else 'NOT rejected'}: {label}")
        if not result:
            problems.append(f"4. not rejected: {label}")
    official = fv.FOOD_NAMES_EN.read_bytes()
    same = [name for name, path in (("the reviewed source", fv.SOURCE), *((v, fv.OUT / f"{v}.csv") for v in fv.VARIANTS))
            if path.read_bytes() == official]
    print(f"5. the official names file is {same[0] if same else 'NONE of the versions'}")
    if not same:
        problems.append("5. data/labels/food_names_en.csv is neither the reviewed source nor a version")
    for p in problems:
        print(f"PROBLEM: {p}")
    print("all checks passed" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
