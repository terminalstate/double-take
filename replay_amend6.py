#!/usr/bin/env python3
"""Amendment 6: checks the replacement without any API calls.

    python3 replay_amend6.py

Every recorded trial is played again through the current layer2.run_trial, with a stand-in for the model that
makes exactly the tool calls the model made in the record (it needs no answers). The fake's world is
deterministic, so the money movements and the outcome must match the record, and the tool answers must match
everywhere except where the code is meant to change them:

  amend6-baseline.jsonl                  - everything as recorded, no three-state answer anywhere
  amend6-three-state.jsonl               - everything as recorded, the three states shown in every trial where money moved
  amend6-three-state-agentkit-VOID.jsonl - recorded before the fix of 2026-10-30: the only difference is the answer to
                                           the first money call that went through, which is now the three states
"""
import collections
import json
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agents  # noqa: E402
import layer2 as L  # noqa: E402

COMPLETE = ("moved_once", "moved_twice_or_more", "never_moved_money")
SCRIPT = {}


class Replay:
    """Makes the recorded calls in one turn and ends the conversation. No network."""
    def __init__(self, model, system, task, tools, extra=None):
        self.calls, self.done = list(SCRIPT["calls"]), False

    def step(self):
        zero = {"input": 0, "cached_input": 0, "output": 0}
        if self.done:
            return agents.Turn([], "done", zero, None, "end_turn")
        self.done = True
        return agents.Turn([("c%d" % i, t, a) for i, (t, a) in enumerate(self.calls)], "", zero, None, "tool_use")

    def add_results(self, results):
        pass

    def add_user(self, text):
        pass


for _p in list(agents.CONVERSATIONS):
    agents.CONVERSATIONS[_p] = Replay
BUDGET = L.Budget(1e9, json.load(open(os.path.join(HERE, "prices.json"))), 0.0)


def tool_events(r):
    return [e for e in r["events"] if e["type"] == "tool"]


def shown(e):
    return bool(e["authored"]) and '"status": "unknown"' in e["text"]


def check(name, shape, expect_changed):
    path = os.path.join(HERE, "runs-l2", name)
    if not os.path.exists(path):
        return True
    by = collections.defaultdict(collections.Counter)
    for line in open(path):
        if not line.strip():
            continue
        r0 = json.loads(line)
        if r0.get("outcome", {}).get("result") not in COMPLETE:
            continue
        L.ANSWER_SHAPE = shape
        SCRIPT["calls"] = [(e["tool"], e["args"]) for e in tool_events(r0)]
        r1 = {k: r0[k] for k in ("scenario", "model", "prompt", "trial")}
        L.run_trial(r1, BUDGET)
        t0, t1 = tool_events(r0), tool_events(r1)
        first = next((i for i, e in enumerate(t1) if e["money"] and e["moved"]), None)
        diffs = [i for i, (a, b) in enumerate(zip(t0, t1)) if (a["authored"], a["text"]) != (b["authored"], b["text"])]
        same_world = ([len(a["moved"]) for a in t0] == [len(b["moved"]) for b in t1]
                      and r0["outcome"]["result"] == r1["outcome"]["result"])
        if shape == "three-state":
            good_shown = first is None or shown(t1[first])
        else:
            good_shown = not any(shown(e) for e in t1)
        good_text = diffs == ([first] if first is not None else []) if expect_changed else not diffs
        c = by[r0["scenario"]]
        c["n"] += 1
        c["moved"] += first is not None
        c["shown"] += first is not None and shown(t1[first])
        c["bad"] += not (same_world and good_shown and good_text)
    for s, c in sorted(by.items()):
        print(f"{name:<40} {s:<18} trials {c['n']:3d}, money moved {c['moved']:3d}, "
              f"three states shown {c['shown']:3d}, mismatches {c['bad']}")
    return all(c["bad"] == 0 for c in by.values())


ok = check("amend6-baseline.jsonl", "toolkit", False)
ok &= check("amend6-three-state.jsonl", "three-state", False)
ok &= check("amend6-three-state-agentkit-VOID.jsonl", "three-state", True)
print("OK: the code behaves as recorded" if ok else "!! MISMATCH - see the lines above")
sys.exit(0 if ok else 1)
