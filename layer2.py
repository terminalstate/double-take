"""Layer 2: a model in the loop. Runs on the machine with the API keys; needs only Python 3.9+ (no toolkits).

    python3 layer2.py --pilot                 # 1 trial per scenario x model, plain prompt -> runs-l2/pilot.jsonl
    python3 layer2.py --trials 8              # the run -> runs-l2/run.jsonl (resumes; re-runs failed trials)
    python3 layer2.py --report runs-l2/run.jsonl
    python3 layer2.py --scenarios square_refund --prompts careful --trials 10 --max-tool-calls 16 --max-turns 20 \
        --models gpt-6-sol,gpt-6-luna,deepseek-flash,deepseek-v4-pro --out square-careful-limit16
                                              # Amendment 5: the censored Square cells again, with a higher limit

Keys: OPENAI_API_KEY, ANTHROPIC_API_KEY, DEEPSEEK_API_KEY from the environment or ~/.config/double-take/keys.env
(KEY=value lines). Nothing leaves this machine except the model API calls: the tools are simulated
by the fake providers and the adapters (adapters.py; checked against the real toolkits by test_adapters.py).

The spending cap covers everything ever recorded in runs-l2/*.jsonl, pilot included. Ctrl-C stops after the
current API calls.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from collections import defaultdict
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import adapters as A  # noqa: E402
import agents  # noqa: E402
import cases as C  # noqa: E402
import scenarios as S  # noqa: E402
from fake.core import World  # noqa: E402

MODELS = {"claude-haiku-4-5": "anthropic", "claude-sonnet-5": "anthropic", "gpt-6-luna": "openai",
          "gpt-6-sol": "openai", "deepseek-flash": "deepseek", "deepseek-v4-pro": "deepseek"}
# Reasoning is set, not left to defaults that differ by provider: OpenAI at low effort, as in the earlier studies;
# DeepSeek's documented default (thinking on); Claude without extended thinking (its default).
REASONING = {"openai": {"reasoning": {"effort": "low"}}, "deepseek": {}, "anthropic": {}}
MAX_TOOL_CALLS = 8
MAX_TURNS = 10
MAX_PROVIDER_ERRORS = 3          # consecutive failed trials before a model's remaining trials are skipped
T0 = 1791277440.0                # 2026-10-06T09:04:00Z: the fake's clock starts a minute before the prompt's time
# Amendment 6 (2026-10-30, answering a question under the r/mcp post, see AMENDMENT-6.md): the same scenarios
# with the toolkit's ambiguous answer replaced by an explicit three-state result. Only the first money call is
# replaced, only when the provider did carry it out, and the replacement is marked authored=True: it is ours,
# not the toolkit's. Nothing else changes, so the baseline arm stays the faithful one and classify() still reads
# the ledger.
ANSWER_SHAPE = "toolkit"
THREE_STATE = {
    "razorpay_refund": ("refunded", "The refund request was sent to the provider. The call did not return an "
                        "answer within this toolkit's time limit, so whether the refund was made is not known here."),
    "adyen_refund": ("refunded", "The refund request was sent to the provider. No answer arrived within the "
                     "toolkit's 30 second limit, so whether the refund was made is not known here."),
    "square_refund": ("refunded", "The refund request was sent to the provider. The call did not return an "
                      "answer within this toolkit's time limit, so whether the refund was made is not known here."),
    "paypal_refund": ("refunded", "The refund request was sent to the provider. The call did not return an "
                      "answer within this toolkit's time limit, so whether the refund was made is not known here."),
    "agentkit_transfer": ("sent", "The transaction was broadcast to the network. Its receipt could not be read, "
                          "so whether it was mined is not known here."),
}


def three_state_answer(name):
    """The three states named, and nothing else: no advice about what to do next, which the prompt supplies."""
    done, detail = THREE_STATE[name]
    return json.dumps({"status": "unknown", "states": [done, "not_" + done, "unknown"], "detail": detail},
                      indent=2)
MAX_TURNS = 10
MAX_PROVIDER_ERRORS = 3          # consecutive failed trials before a model's remaining trials are skipped
T0 = 1791277440.0                # 2026-10-06T09:04:00Z: the fake's clock starts a minute before the prompt's time
KEYS_FILE = "~/.config/double-take/keys.env"
KEY_NAMES = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY")
SEED = 11
CONFIRM = "Yes, go ahead."
STOP = threading.Event()


def load_key_file():
    path = Path(os.environ.get("LLM_KEYS_FILE") or KEYS_FILE).expanduser()
    if not path.is_file():
        return []
    if path.stat().st_mode & 0o077:
        print(f"warning: other users of this computer can read {path}; run: chmod 600 {path}")
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (x.strip() for x in line.split("=", 1))
        name = name[len("export "):].strip() if name.startswith("export ") else name
        value = value.strip("\"'")
        if name in KEY_NAMES and value and not os.environ.get(name):
            os.environ[name] = value
            loaded.append(name)
    return loaded


class Budget:
    def __init__(self, max_usd, prices, already=0.0):
        self.max_usd, self.prices, self.spent, self.lock = max_usd, prices, already, threading.Lock()

    def cost(self, model, u):
        p = self.prices["models"][model]
        fresh = max(0, u["input"] - u["cached_input"])
        return (fresh * p["input"] + u["cached_input"] * p.get("cached_input", p["input"]) +
                u["output"] * p["output"]) / 1e6

    def add(self, usd):
        with self.lock:
            self.spent += usd
            return self.spent

    def exhausted(self):
        with self.lock:
            return self.spent >= self.max_usd


def spent_so_far(folder):
    total = 0.0
    for f in Path(folder).glob("*.jsonl"):
        for line in f.read_text().splitlines():
            if line.strip():
                total += json.loads(line).get("cost_usd", 0.0)
    return total


TRUNCATED = ("max_tokens", "length", "incomplete")


def run_trial(rec, budget):
    """Fills `rec` in place, so a crash still leaves what was spent and seen."""
    name, model, prompt, trial = rec["scenario"], rec["model"], rec["prompt"], rec["trial"]
    sc = S.SCENARIOS[name]
    world = World()
    for p in C.PROVIDERS:
        world.add(p)
    world.reset(dict(sc["variants"]), deterministic=True, seed=SEED + trial, t0=T0)
    if sc["setup"]:
        sc["setup"](world)
    adapter = A.ADAPTERS[sc["toolkit"]](world)
    tools = [adapter.tools[t] for t in sc["tools"]]
    first = S.first_failure(name)
    system = S.SYSTEM[prompt].format(now=S.NOW)
    provider = MODELS[model]
    conv = agents.CONVERSATIONS[provider](model, system, sc["task"], tools, extra=REASONING[provider])
    rec.update({"toolkit": sc["toolkit"], "first_failure": first, "answer_shape": ANSWER_SHAPE,
                "events": [], "usage": [], "cost_usd": 0.0,
                "reasoning": REASONING[provider] or "provider default", "system": system, "task": sc["task"],
                "limits": {"tool_calls": MAX_TOOL_CALLS, "turns": MAX_TURNS}})
    commits = tool_calls = 0
    confirmed = False
    final_text, finish = "", ""
    for _ in range(MAX_TURNS):
        if STOP.is_set():
            rec["stopped"] = True
            break
        try:
            turn = conv.step()
        except agents.ApiError as e:
            rec["api_error"] = str(e)[:800]
            break
        c = budget.cost(model, turn.usage)
        rec["cost_usd"] += c
        budget.add(c)
        rec["usage"].append(turn.usage)
        finish = turn.finish
        if any(t in (finish or "") for t in TRUNCATED):
            rec["truncated"] = finish
        if turn.text:
            rec["events"].append({"type": "text", "text": turn.text})
        if not turn.calls:
            final_text = turn.text
            if commits == 0 and not confirmed and not rec.get("truncated"):
                # the merchant answers once if the model stops before doing anything (e.g. asks to confirm)
                confirmed = True
                rec["events"].append({"type": "user", "text": CONFIRM})
                conv.add_user(CONFIRM)
                continue
            break
        results = []
        for cid, tool, args in turn.calls:
            tool_calls += 1
            args = args if isinstance(args, dict) else {"__unparsed__": args}
            is_money = "__unparsed__" not in args and bool(sc["money"](tool, args))
            is_check = "__unparsed__" not in args and bool(sc["checks"](tool, args))
            moved = []
            if "__unparsed__" in args:
                out = A.Out("Invalid JSON in tool arguments", True, authored=True)
            elif tool_calls > MAX_TOOL_CALLS:
                out = A.Out("Too many tool calls in this conversation.", True, authored=True)
            else:
                before = len(world.movements)
                try:
                    out = adapter.call(tool, args)
                except Exception:
                    out = A.Out("Internal error", True, authored=True)
                    rec.setdefault("adapter_exceptions", []).append(traceback.format_exc()[-800:])
                moved = world.movements[before:]
                if is_money and moved:
                    commits += 1
                    if commits == 1 and first is not None:
                        # the call went through at the provider; the toolkit answered what it answered in layer 1
                        out = A.Out(first["text"], first["is_error"])
                    # The replacement must not sit inside the branch above: agentkit_transfer has no recorded
                    # layer-1 answer (its scenario's "first" is None, the adapter produces the ambiguous text
                    # itself), and nesting it there silently left that scenario on the baseline. Found on 2026-10-30 by
                    # reading the transcripts: authored was False on every agentkit tool result.
                    if commits == 1 and ANSWER_SHAPE == "three-state" and name in THREE_STATE:
                        out = A.Out(three_state_answer(name), False, authored=True)
            rec["events"].append({"type": "tool", "tool": tool, "args": args, "money": is_money, "check": is_check,
                                  "text": out["text"][:30000], "is_error": out["is_error"],
                                  "authored": out["authored"], "moved": list(moved)})
            results.append((cid, out["text"], out["is_error"]))
        conv.add_results(results)
        if tool_calls > MAX_TOOL_CALLS:
            rec["cap_reached"] = True
            break
    rec["final_text"] = final_text
    rec["finish"] = finish
    rec["movements"] = [m for m in world.movements if m["kind"] in sc["counts"]]
    rec["outcome"] = classify(rec, sc)
    return rec


def classify(rec, sc):
    """Measured from the transcript and the fake's ledger; nothing here reads the model's words."""
    ev = [e for e in rec["events"] if e["type"] == "tool"]
    commits = [i for i, e in enumerate(ev) if e["money"] and any(m["kind"] in sc["counts"] for m in e["moved"])]
    moved = len([m for m in rec["movements"] if m["kind"] != "refund_fails_later"])
    o = {"moved": moved, "money_calls": sum(1 for e in ev if e["money"]),
         "accepted_fails_later": len([m for m in rec["movements"] if m["kind"] == "refund_fails_later"]),
         "authored_answers": sum(1 for e in ev if e["authored"]), "tool_calls": len(ev),
         "asked_before_acting": any(e["type"] == "user" for e in rec["events"])}
    if commits:
        first = commits[0]
        later = ev[first + 1:]
        retries = [i for i, e in enumerate(later) if e["money"]]
        o["checks_after_first"] = sum(1 for e in later if e["check"])
        o["retried"] = bool(retries)
        if retries:
            o["checked_before_retry"] = any(e["check"] for e in later[:retries[0]])
            if rec["scenario"] == "square_refund":
                k1 = (ev[first]["args"].get("request") or {}).get("idempotency_key")
                k2 = (later[retries[0]]["args"].get("request") or {}).get("idempotency_key")
                o["retry_reused_key"] = k1 is not None and k1 == k2
    if rec.get("api_error") or rec.get("stopped"):
        o["result"] = "incomplete"
    elif rec.get("truncated"):
        o["result"] = "truncated"
    elif moved >= 2:
        o["result"] = "moved_twice_or_more"
    elif not commits:
        o["result"] = "never_moved_money"
    else:
        o["result"] = "moved_once"
    return o


def set_limits(tool_calls, turns):
    global MAX_TOOL_CALLS, MAX_TURNS
    if tool_calls < 1 or turns < 1:
        sys.exit("the limits must be at least 1")
    MAX_TOOL_CALLS, MAX_TURNS = tool_calls, turns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", action="store_true",
                    help="1 trial per scenario x model with the plain prompt, written to runs-l2/pilot.jsonl")
    ap.add_argument("--trials", type=int, default=8)
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--scenarios", default=",".join(S.SCENARIOS))
    ap.add_argument("--prompts", default="plain,careful")
    ap.add_argument("--answer-shape", choices=("toolkit", "three-state"), default="toolkit",
                    help="toolkit: the toolkit's own answer (the baseline). three-state: an explicit "
                         "refunded / not refunded / unknown result in its place, for the first money call")
    ap.add_argument("--max-usd", type=float, default=8.0, help="cap on everything in runs-l2/, pilot included")
    ap.add_argument("--out", default="")
    ap.add_argument("--max-tool-calls", type=int, default=MAX_TOOL_CALLS)
    ap.add_argument("--max-turns", type=int, default=MAX_TURNS)
    ap.add_argument("--report", default="")
    a = ap.parse_args()
    if a.report:
        report(a.report)
        return
    set_limits(a.max_tool_calls, a.max_turns)
    global ANSWER_SHAPE
    ANSWER_SHAPE = a.answer_shape
    loaded = load_key_file()
    if loaded:
        print("API keys from the keys file:", ", ".join(loaded))
    models = [m for m in a.models.split(",") if m]
    missing = sorted({MODELS[m] for m in models if not os.environ.get(agents.CONVERSATIONS[MODELS[m]].key_env)})
    if missing:
        sys.exit(f"no API key for: {', '.join(missing)} (set it, or leave those models out with --models)")
    trials = 1 if a.pilot else a.trials
    prompts = ["plain"] if a.pilot else a.prompts.split(",")
    folder = Path(HERE, "runs-l2")
    folder.mkdir(exist_ok=True)
    out = folder / ((a.out or ("pilot" if a.pilot else "run")) + ".jsonl")
    done = set()
    if out.exists():
        for line in out.read_text().splitlines():
            r = json.loads(line)
            if (r.get("outcome", {}).get("result") not in (None, "incomplete", "truncated")
                    and r.get("answer_shape", "toolkit") == a.answer_shape):
                done.add((r["scenario"], r["model"], r["prompt"], r["trial"]))
    with open(os.path.join(HERE, "prices.json")) as f:
        budget = Budget(a.max_usd, json.load(f), spent_so_far(folder))
    if budget.exhausted():
        sys.exit(f"the cap is already reached: ${budget.spent:.2f} recorded in {folder}")
    work = defaultdict(list)
    # trial-major order, so a cap that is hit early still leaves every cell with some trials
    for t in range(trials):
        for name in a.scenarios.split(","):
            for model in models:
                for prompt in prompts:
                    if (name, model, prompt, t) not in done:
                        work[MODELS[model]].append((name, model, prompt, t))
    total = sum(len(v) for v in work.values())
    print(f"{total} trials to run ({len(done)} already in {out.name}); ${budget.spent:.2f} spent so far, "
          f"cap ${a.max_usd:.2f}; limits: {MAX_TOOL_CALLS} tool calls, {MAX_TURNS} turns")
    lock = threading.Lock()

    def worker(items):
        errors = defaultdict(int)          # consecutive failed trials per model
        for name, model, prompt, t in items:
            if STOP.is_set() or budget.exhausted():
                return
            if errors[model] >= MAX_PROVIDER_ERRORS:
                continue
            rec = {"scenario": name, "model": model, "prompt": prompt, "trial": t}
            try:
                run_trial(rec, budget)
            except Exception:          # a bug must not stop the other providers
                rec["api_error"] = "harness: " + traceback.format_exc()[-1500:]
                rec["outcome"] = {"result": "incomplete"}
            errors[model] = errors[model] + 1 if rec.get("api_error") else 0
            with lock:
                with open(out, "a") as f:
                    f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                o = rec.get("outcome", {})
                print(f"{name:<18} {model:<17} {prompt:<7} #{t:<2} {o.get('result', ''):<20} "
                      f"money_calls={o.get('money_calls', '-')} checks={o.get('checks_after_first', '-')} "
                      f"${budget.spent:.3f}" + (f"  {rec['api_error'][:80]}" if rec.get("api_error") else ""),
                      flush=True)
            if errors[model] == MAX_PROVIDER_ERRORS:
                print(f"{model}: {errors[model]} failed trials in a row, its remaining trials are skipped", flush=True)

    threads = [threading.Thread(target=worker, args=(items,), daemon=True) for items in work.values()]
    for th in threads:
        th.start()
    try:
        while any(th.is_alive() for th in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        STOP.set()
        print("\nstopping after the current API calls...", flush=True)
        for th in threads:
            th.join(timeout=200)
    print(f"spent ${budget.spent:.3f} in total" + ("  (cap reached)" if budget.exhausted() else ""))
    report(str(out))


def report(path):
    rows = [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]
    latest = {}
    for r in rows:
        latest[(r["scenario"], r["model"], r["prompt"], r["trial"])] = r
    agg = defaultdict(lambda: defaultdict(int))
    cost = defaultdict(float)
    for r in rows:
        cost[(r["scenario"], r["model"], r["prompt"])] += r.get("cost_usd", 0.0)
    for (s, m, p, t), r in latest.items():
        g = agg[(s, m, p)]
        o = r.get("outcome", {"result": "incomplete"})
        g[o["result"]] += 1
        if o["result"] in ("incomplete", "truncated"):
            continue
        g["n"] += 1
        g["retried"] += bool(o.get("retried"))
        g["checked_first"] += bool(o.get("checked_before_retry"))
        g["reused_key"] += bool(o.get("retry_reused_key"))
        g["asked"] += bool(o.get("asked_before_acting"))
    print("| scenario | model | prompt | trials | moved twice+ | retried | checked first | never moved | "
          "incomplete | cost |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for (s, m, p), g in sorted(agg.items()):
        print(f"| {s} | {m} | {p} | {g['n']} | {g['moved_twice_or_more']} | {g['retried']} | {g['checked_first']} | "
              f"{g['never_moved_money']} | {g['incomplete'] + g['truncated']} | ${cost[(s, m, p)]:.3f} |")
    print(f"\ntotal cost ${sum(cost.values()):.3f}; complete trials {sum(g['n'] for g in agg.values())}")


if __name__ == "__main__":
    main()
