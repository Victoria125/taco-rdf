# ruff: noqa: E501
"""Two consistent versions of TACO's English food names: one written as FoodOn writes, one as NICE-Food's NEVO writes.

TACO publishes Portuguese names only; data/labels/food_names_en.csv is the project's own translation, mixed
between American and British English. FoodOn's labels are mostly American, NEVO's English names in NICE-Food
(RIVM's translation) British, so the two references disagree. Before choosing, both versions are measured
(scripts/foodon_lemay_methods.py names-variants). Each change follows, word by word, the form the reference uses
more often (counted in the pinned FoodOn index and in NICE-Food's NEVO graphs on 28 November 2026); where it uses
neither form, or both equally, the current name stays. Changes that both references agree on (a cracker is a
cracker; 'paste' and 'in syrup' instead of 'sweet' as a noun) are made in both versions, so that the two differ in
dialect only. Translation fixes that are not about dialect (polvilho 'doce' means unfermented, not sweet) are left
out of both. Beef cuts change only where the reference writes the cut's name (NEVO: sirloin, rump).

The source is the names as round 1's reviewers saw them, in the round's frozen copy, so that the versions can be
made again after the official file changes. Writes build/english_variants/american.csv and british.csv, with the
columns of the source. With --apply, also writes the chosen version to data/labels/food_names_en.csv: on 28
November 2026 the American one, as FoodOn writes (analysis/foodon_lemay_methods.md, 'The English names').

    $env:PYTHONPATH = "src"; python scripts/food_names_variants.py
    $env:PYTHONPATH = "src"; python scripts/food_names_variants.py --apply american
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys

from taco_rdf.namespaces import FOOD_NAMES_EN, REVIEW_DIR, ROOT

SOURCE = REVIEW_DIR / "round-1" / "baseline" / "data" / "labels" / "food_names_en.csv"  # mixed, as reviewed
OUT = ROOT / "build" / "english_variants"
SAME = None  # the current name stays in that version

# food -> (current name, American version, British version, evidence: FoodOn count / NEVO count)
CHANGES: dict[int, tuple[str, str | None, str | None, str]] = {
    8: ("Biscuit, sweet, cornstarch (maisena)", "Cookie, corn starch (maisena)", SAME, "FoodOn cookie 87 / biscuit 30, corn starch 4 / cornstarch 0; NEVO biscuit 1 / cookie 0"),
    9: ("Biscuit, sweet, chocolate filled", "Cookie, chocolate filled", SAME, "FoodOn cookie 87 / biscuit 30; NEVO biscuit 1 / cookie 0"),
    10: ("Biscuit, sweet, strawberry filled", "Cookie, strawberry filled", SAME, "as 9"),
    11: ("Biscuit, sweet, wafer, chocolate filled", "Cookie, wafer, chocolate filled", SAME, "as 9"),
    12: ("Biscuit, sweet, wafer, strawberry filled", "Cookie, wafer, strawberry filled", SAME, "as 9"),
    13: ("Biscuit, savoury, cream cracker", "Cracker, cream cracker", "Cracker, cream cracker", "both: FoodOn cracker 27, NEVO cracker 3 / biscuit 1"),
    21: ("Cereal, corn flakes, with salt", SAME, "Cereal, cornflakes, with salt", "NEVO cornflakes 3 / corn flakes 0; FoodOn corn flakes 3 / cornflakes 0"),
    22: ("Cereal, corn flakes, without salt", SAME, "Cereal, cornflakes, without salt", "as 21"),
    32: ("Flour, rye, wholemeal", "Flour, rye, whole grain", SAME, "FoodOn whole wheat 21 + whole grain 9 / wholemeal 12; NEVO wholemeal 32 / 1"),
    37: ("Lasagne, fresh pasta, cooked", "Lasagna, fresh pasta, cooked", SAME, "FoodOn lasagna 4 / lasagne 1; NEVO neither"),
    38: ("Lasagne, fresh pasta, raw", "Lasagna, fresh pasta, raw", SAME, "as 37"),
    44: ("Corn, sweet (milho verde), raw", SAME, "Sweetcorn (milho verde), raw", "NEVO sweetcorn 2 / sweet corn 0; FoodOn sweet corn 18 / sweetcorn 1"),
    45: ("Corn, sweet (milho verde), canned, drained", SAME, "Sweetcorn (milho verde), canned, drained", "as 44"),
    52: ("Bread, wheat, sandwich loaf, wholemeal", "Bread, whole wheat, sandwich loaf", SAME, "FoodOn whole wheat 21 / wholemeal 12; NEVO wholemeal 32 / whole wheat 0"),
    90: ("Potato, crisps, industrialised", "Potato chips, industrialized", "Potato chips, industrialised", "both chips: FoodOn chips 11 / crisps 7, NEVO 10 / 0; -ized: FoodOn's -ize spellings (pasteurized 91 ...), -ised kept for NEVO"),
    97: ("Beet, cooked", SAME, "Beetroot, cooked", "NEVO beetroot 3 / beet 0; FoodOn beet 40 / beetroot 11"),
    98: ("Beet, raw", SAME, "Beetroot, raw", "as 97"),
    143: ("Bell pepper, yellow, raw", SAME, "Sweet pepper, yellow, raw", "NEVO sweet pepper 10 / bell pepper 0; FoodOn bell pepper 29 / 10"),
    144: ("Bell pepper, green, raw", SAME, "Sweet pepper, green, raw", "as 143"),
    145: ("Bell pepper, red, raw", SAME, "Sweet pepper, red, raw", "as 143"),
    152: ("Arugula, raw", SAME, "Rocket, raw", "NEVO rocket 1 / arugula 0; FoodOn arugula 5 / rocket 6, about even: kept"),
    159: ("Tomato, sauce, industrialised", "Tomato, sauce, industrialized", SAME, "as 90"),
    176: ("Banana, sweet paste bar", "Banana, paste bar", "Banana, paste bar", "both: 'sweet' as a noun; FoodOn paste 69, NEVO paste 15"),
    198: ("Guava, sweet paste (goiabada)", "Guava, paste (goiabada)", "Guava, paste (goiabada)", "as 176"),
    199: ("Guava, sweet paste with peel (cascão)", "Guava, paste with peel (cascão)", "Guava, paste with peel (cascão)", "as 176"),
    224: ("Papaya, sweet in syrup, drained", "Papaya, in syrup, drained", "Papaya, in syrup, drained", "both: FoodOn in syrup 8, NEVO in syrup 15"),
    227: ("Papaya, green, sweet in syrup, drained", "Papaya, green, in syrup, drained", "Papaya, green, in syrup, drained", "as 224"),
    326: ("Beef, chuck (acém), ground, cooked", SAME, "Beef, chuck (acém), minced, cooked", "NEVO minced beef 10 / ground beef 0; FoodOn ground beef 11 / minced beef 0"),
    327: ("Beef, chuck (acém), ground, raw", SAME, "Beef, chuck (acém), minced, raw", "as 326"),
    340: ("Beef, striploin (contra-filé), breaded and fried (milanesa)", "Beef, strip loin (contra-filé), breaded and fried (milanesa)", "Beef, sirloin (contra-filé), breaded and fried (milanesa)", "FoodOn strip loin 4 / striploin 0 (its 'sirloin' is the American cut, another one); NEVO sirloin 1, the British name of this cut"),
    343: ("Beef, striploin (contra-filé), with fat, raw", "Beef, strip loin (contra-filé), with fat, raw", "Beef, sirloin (contra-filé), with fat, raw", "as 340"),
    344: ("Beef, striploin (contra-filé), with fat, grilled", "Beef, strip loin (contra-filé), with fat, grilled", "Beef, sirloin (contra-filé), with fat, grilled", "as 340"),
    345: ("Beef, striploin (contra-filé), fat trimmed, raw", "Beef, strip loin (contra-filé), fat trimmed, raw", "Beef, sirloin (contra-filé), fat trimmed, raw", "as 340"),
    346: ("Beef, striploin (contra-filé), fat trimmed, grilled", "Beef, strip loin (contra-filé), fat trimmed, grilled", "Beef, sirloin (contra-filé), fat trimmed, grilled", "as 340"),
    369: ("Beef, top sirloin (miolo de alcatra), fat trimmed, raw", SAME, "Beef, rump (miolo de alcatra), fat trimmed, raw", "NEVO rump 2 / top sirloin 0; FoodOn top sirloin 14 / rump 4"),
    370: ("Beef, top sirloin (miolo de alcatra), fat trimmed, grilled", SAME, "Beef, rump (miolo de alcatra), fat trimmed, grilled", "as 369"),
    380: ("Beef, picanha (top sirloin cap), with fat, raw", SAME, "Beef, picanha (rump cap), with fat, raw", "as 369"),
    381: ("Beef, picanha (top sirloin cap), with fat, grilled", SAME, "Beef, picanha (rump cap), with fat, grilled", "as 369"),
    382: ("Beef, picanha (top sirloin cap), fat trimmed, raw", SAME, "Beef, picanha (rump cap), fat trimmed, raw", "as 369"),
    383: ("Beef, picanha (top sirloin cap), fat trimmed, grilled", SAME, "Beef, picanha (rump cap), fat trimmed, grilled", "as 369"),
    448: ("Yogurt, plain", SAME, "Yoghurt, plain", "NEVO yoghurt 40 / yogurt 2; FoodOn yogurt 36 / yoghurt 25"),
    449: ("Yogurt, plain, skimmed", "Yogurt, plain, nonfat", "Yoghurt, plain, skimmed", "FoodOn nonfat 32 + skim 54 / skimmed 19; NEVO skimmed 14 / 0, yoghurt 40 / 2"),
    450: ("Yogurt, pineapple flavoured", "Yogurt, pineapple flavored", "Yoghurt, pineapple flavoured", "FoodOn flavored 398 / flavoured 20; NEVO flavoured 13 / 0, yoghurt 40 / 2"),
    451: ("Yogurt, strawberry flavoured", "Yogurt, strawberry flavored", "Yoghurt, strawberry flavoured", "as 450"),
    452: ("Yogurt, peach flavoured", "Yogurt, peach flavored", "Yoghurt, peach flavoured", "as 450"),
    455: ("Milk, cow, chocolate flavoured", "Milk, cow, chocolate flavored", SAME, "FoodOn flavored 398 / 20; NEVO flavoured 13 / 0"),
    456: ("Milk, cow, skimmed, powder", "Milk, cow, skim, powder", SAME, "FoodOn skim 54 / skimmed 19; NEVO skimmed 14 / 0"),
    457: ("Milk, cow, skimmed, UHT", "Milk, cow, skim, UHT", SAME, "as 456"),
    470: ("Sports drink, assorted flavours", "Sports drink, assorted flavors", SAME, "FoodOn's flavor family (flavored 398, flavoring 59) / flavour family (flavour 249, flavours 7); NEVO flavours 6 / 0"),
    499: ("Cocada, white (coconut candy)", SAME, "Cocada, white (coconut sweet)", "NEVO sweets 5 / candy 3; FoodOn candy 169 / sweets 11"),
    500: ("Pumpkin sweet, creamy (doce de abóbora)", "Pumpkin dessert, creamy (doce de abóbora)", "Pumpkin dessert, creamy (doce de abóbora)", "both: 'sweet' as a noun; FoodOn dessert 117, NEVO dessert 5"),
    515: ("Gelatin, assorted flavours, powder", "Gelatin, assorted flavors, powder", SAME, "as 470"),
    529: ("Bife à cavalo (steak with fried egg), striploin", "Bife à cavalo (steak with fried egg), strip loin", "Bife à cavalo (steak with fried egg), sirloin", "as 340"),
    579: ("Paçoca (peanut candy)", SAME, "Paçoca (peanut sweet)", "as 499"),
    585: ("Lupin (tremoço), raw", "Lupine (tremoço), raw", SAME, "FoodOn lupine 10 / lupin 9; NEVO neither"),
    586: ("Lupin (tremoço), pickled", "Lupine (tremoço), pickled", SAME, "as 585"),
}
VARIANTS = ("american", "british")


def variant_rows(rows: list[dict[str, str]], variant: str) -> list[dict[str, str]]:
    index = VARIANTS.index(variant) + 1
    out = []
    for r in rows:
        n = int(r["food_number"])
        if n in CHANGES:
            if r["name_en"] != CHANGES[n][0]:
                raise ValueError(f"food {n}: the current name is {r['name_en']!r}, the table expects {CHANGES[n][0]!r}")
            new = CHANGES[n][index]
            r = {**r, "name_en": new} if new is not SAME else r
        out.append(r)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", choices=VARIANTS, help="also write this version to data/labels/food_names_en.csv")
    args = parser.parse_args()
    with SOURCE.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    OUT.mkdir(parents=True, exist_ok=True)
    for variant in VARIANTS:
        new = variant_rows(rows, variant)
        with (OUT / f"{variant}.csv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
            w.writeheader()
            w.writerows(new)
        changed = sum(1 for a, b in zip(rows, new, strict=True) if a["name_en"] != b["name_en"])
        print(f"{variant}: {changed} names changed; {OUT / f'{variant}.csv'}")
    if args.apply:
        shutil.copyfile(OUT / f"{args.apply}.csv", FOOD_NAMES_EN)
        print(f"applied the {args.apply} version to {FOOD_NAMES_EN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
