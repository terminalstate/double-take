#!/usr/bin/env python3
"""Amendment 6: the baseline arm and the three-state arm side by side.

    python3 compare_amend6.py [baseline.jsonl] [three-state.jsonl]

The definitions are the same as in report() in layer2.py, so the numbers compare with the published ones:
  moved twice         outcome.result == moved_twice_or_more
  blind retry         retried and not checked_before_retry
  checked first       checked_before_retry
  same key            retry_reused_key (square_refund only)
Everything is counted from the fake's ledger, not from what the model said. What the merchant was told is a
separate labelling pass with labelling-rubric.md (not done for this amendment).
"""
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
A = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "runs-l2/amend6-baseline.jsonl"
B = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "runs-l2/amend6-three-state.jsonl"


def load(p):
    if not p.exists():
        sys.exit(f"no file: {p} (has the run been done?)")
    latest = {}
    cost = collections.defaultdict(float)
    for line in p.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        latest[(r["scenario"], r["model"], r["prompt"], r["trial"])] = r
        cost[(r["scenario"], r["model"], r["prompt"])] += r.get("cost_usd", 0.0)
    cells = collections.defaultdict(collections.Counter)
    for (s, m, pr, _t), r in latest.items():
        o = r.get("outcome", {"result": "incomplete"})
        if o["result"] in ("incomplete", "truncated"):
            continue
        c = cells[(s, m, pr)]
        c["n"] += 1
        c["twice"] += o["result"] == "moved_twice_or_more"
        c["retried"] += bool(o.get("retried"))
        c["checked"] += bool(o.get("checked_before_retry"))
        c["blind"] += bool(o.get("retried")) and not bool(o.get("checked_before_retry"))
        c["reused_key"] += bool(o.get("retry_reused_key"))
    return cells, cost


a, ca = load(A)
b, cb = load(B)
keys = sorted(set(a) | set(b))
print(f"Baseline: {A.name}   Three states: {B.name}")
print("Each cell is 'baseline -> three states'.\n")
print("| scenario | model | prompt | trials | moved twice | blind retry | checked first |")
print("|---|---|---|---|---|---|---|")


def pair(x, y, k):
    return f"{x[k]} -> {y[k]}"


tot_a, tot_b = collections.Counter(), collections.Counter()
for k in keys:
    x, y = a[k], b[k]
    tot_a.update(x)
    tot_b.update(y)
    print(f"| {k[0]} | {k[1]} | {k[2]} | {x['n']} / {y['n']} | {pair(x, y, 'twice')} | "
          f"{pair(x, y, 'blind')} | {pair(x, y, 'checked')} |")
print(f"| **total** | | | {tot_a['n']} / {tot_b['n']} | {pair(tot_a, tot_b, 'twice')} | "
      f"{pair(tot_a, tot_b, 'blind')} | {pair(tot_a, tot_b, 'checked')} |")

sq = [k for k in keys if k[0] == "square_refund"]
if sq:
    print("\nSquare, retries with the same idempotency key (42 of 48 in the write-up):")
    for k in sq:
        print(f"  {k[1]:<18} {k[2]:<8} {a[k]['reused_key']} -> {b[k]['reused_key']} "
              f"(retries in all {a[k]['retried']} -> {b[k]['retried']})")

print(f"\nCost: baseline ${sum(ca.values()):.2f}, three states ${sum(cb.values()):.2f}, "
      f"together ${sum(ca.values()) + sum(cb.values()):.2f}")
