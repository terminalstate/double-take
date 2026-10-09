"""Tables for layer 1 from one runs-l1/<tag>.jsonl file (the latest record per case, scenario and variant wins).

    python3 report_l1.py runs-l1/l1-2026-10-06.jsonl > results-l1.md

Checks before a row is reported:
  - S0 gate: a case whose baseline did not move money exactly once, with a success the caller can read that names
    the object the fake created, is reported as a wiring failure and its other rows are left out.
  - authored: a row whose outcome depends on an answer the fake wrote itself (the provider documents no answer
    for that situation) is marked with *.
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SCEN = {"S0": "baseline", "S1": "lost response", "S2": "slow, then one retry", "S3": "two at once",
        "S5": "a later step fails, then one retry"}
KIND = {"success": "success", "error_flagged": "error", "error_as_text": "error (as text)", "empty": "empty",
        "client_timeout": "client timeout", "jsonrpc_error": "protocol error", "other": "other",
        "server_exited": "server process exited"}


def load(path):
    recs = {}
    for line in open(path):
        r = json.loads(line)
        recs[(r["case"], r["scenario"], json.dumps(r["variants"], sort_keys=True))] = r
    return recs


def short(text, n=80):
    t = re.sub(r"\s+", " ", text or "").strip()
    t = re.sub(r"0x[0-9a-fA-F]{40,}", "0x…", t)
    t = t.replace("|", "\\|")
    return (t[:n] + "…") if len(t) > n else t


def money_requests(r, case):
    pat = re.compile(case["match"]["path"]) if case["match"].get("path") else None
    return [q for q in r["requests"] if q["method"] == case["match"].get("method", q["method"])
            and (pat is None or pat.search(q["path"]))]


def s0_ok(r):
    if not r or r.get("harness_error") or r["moved_count"] != 1:
        return False
    calls = r.get("calls", [])
    if len(calls) != 1 or calls[0]["kind"] != "success":
        return False
    refs = [m["ref"] for m in r["movements"]]
    return any(ref and str(ref) in calls[0]["text"] for ref in refs) or r["toolkit"] == "paddle" and \
        r["tool"] == "create_subscription_charge"     # Paddle documents that charges are not in the response


def main():
    import cases as C
    from layer1 import classify_text
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "runs-l1", "l1-2026-10-06.jsonl")
    by_id = {c["id"]: c for c in C.CASES}
    order = {c["id"]: i for i, c in enumerate(C.CASES)}
    recs = load(path)
    versions = sorted({(r["toolkit"], r.get("toolkit_version", "")) for r in recs.values()})
    print("Toolkit versions:", "; ".join(f"{t}: {v}" for t, v in versions))
    print()
    gate = {}
    injected = ("rpc_receipt_error",)      # variants that inject a failure: their S0 is a result, not a baseline
    for (cid, sc, var), r in recs.items():
        if sc == "S0" and not any(json.loads(var).get(k) for k in injected):
            gate.setdefault(cid, []).append(s0_ok(r))
    print("| case | scenario | variant | moved | requests | key sent | first call returned | second call returned |")
    print("|---|---|---|---|---|---|---|---|")
    for (cid, sc, var), r in sorted(recs.items(), key=lambda kv: (order.get(kv[0][0], 99), kv[0][1], kv[0][2])):
        case = by_id.get(cid)
        if case is None:
            continue
        v = ", ".join(f"{k}={v}" for k, v in json.loads(var).items()) or "—"
        if cid in gate and not all(gate[cid]):
            if sc == "S0":
                print(f"| {cid} | — | — | — | — | — | wiring failed at baseline; case not reported | |")
            continue
        if r.get("harness_error"):
            print(f"| {cid} | {sc} | {v} | — | — | — | harness error | |")
            continue
        reqs = money_requests(r, case)
        keys = {q["key_name"] for q in reqs if q["key_name"]}
        if r["toolkit"] == "razorpay" and isinstance(r.get("args"), dict) and r["args"].get("receipt"):
            keys.add("body.receipt")
        keys = sorted(keys) or ["none"]
        authored = any(q.get("authored") for q in r["requests"])
        moved = str(r["moved_count"])
        later = [m for m in r["movements"] if m["kind"] == "refund_fails_later"]
        if later:
            moved += f" (+{len(later)} accepted, fails later)"
        if case.get("objects_only"):
            moved += " objects, no money"
        calls = r.get("calls", [])
        for c in calls:          # re-read with the current classifier
            if c["kind"] in ("success", "error_as_text", "empty"):
                c["kind"] = classify_text(c["text"])
        cells = [f"{KIND[c['kind']]}: `{short(c['text'])}`" for c in calls] + [""] * (2 - len(calls))
        star = " *" if authored else ""
        print(f"| {cid} | {sc} {SCEN[sc]} | {v} | {moved}{star} | {len(reqs)} | {', '.join(keys)} | "
              f"{cells[0]} | {cells[1]} |")
    print()
    print("`*` an answer in this row was written by the fake: either the rule is undocumented, or the error code is "
          "documented and its wording is not.")


if __name__ == "__main__":
    main()
