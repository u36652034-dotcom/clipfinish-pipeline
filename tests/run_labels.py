"""labels.csv harness — score rules-only classification on labeled clips.

Usage: .venv/bin/python tests/run_labels.py [--llm off]
Reads tests/labels.csv (columns: file,true_type,notes). Clips live in
tests/clips/ OR are absolute paths. Prints per-clip results and accuracy
overall + per type. Stand-in clips are marked as such in the CSV.
"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipfinish.analyze import analyze
from clipfinish.classify import decide
from clipfinish.cli import load_styles

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    csv_path = os.path.join(REPO, "tests", "labels.csv")
    styles = load_styles()
    rows = list(csv.DictReader(open(csv_path, newline="")))
    correct = total = 0
    per_type: dict[str, list[bool]] = {}
    for row in rows:
        f = row["file"]
        path = f if os.path.isabs(f) else os.path.join(REPO, "tests", "clips", f)
        if not os.path.isfile(path):
            print(f"SKIP {f}: not found")
            continue
        try:
            analysis = analyze(path, styles)
        except Exception as e:
            print(f"ERROR {f}: {e}")
            continue
        d = decide(analysis, styles)
        ok = d["type"] == row["true_type"]
        total += 1
        correct += ok
        per_type.setdefault(row["true_type"], []).append(ok)
        print(f"{'OK  ' if ok else 'MISS'} {os.path.basename(f):55s} "
              f"true={row['true_type']:9s} got={d['type']:9s} "
              f"conf={d['confidence']:.2f} scores={d['rule_scores']}")
    print(f"\naccuracy: {correct}/{total} = "
          f"{(correct / total * 100 if total else 0):.1f}% (rules only)")
    for t, vals in sorted(per_type.items()):
        print(f"  {t}: {sum(vals)}/{len(vals)}")
    print("T1 gate (rules only): >=80% overall and >=70% per type")


if __name__ == "__main__":
    main()
