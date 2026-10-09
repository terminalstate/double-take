"""Layer 1: each toolkit alone, against the local fake. No model.

Needs root in a throwaway container: it adds provider hostnames to /etc/hosts (restored on exit) and listens on 443.

    python3 layer1.py --list
    python3 layer1.py --only razorpay            # all cases of one toolkit
    python3 layer1.py --only razorpay:refund_partial --scenarios S0,S1

Writes one JSON line per run to runs-l1/<date>.jsonl and the tool definitions to fixtures/tools/<toolkit>.json.
"""
from __future__ import annotations

import argparse
import re
import signal
import datetime
import json
import os
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fake.core import FakeServer, Fault, World  # noqa: E402
from fake import pki  # noqa: E402
from mcp_stdio import McpTimeout, StdioClient, clean_env  # noqa: E402
import cases as C  # noqa: E402

MCP_TIMEOUT = 60.0          # default request timeout of the MCP TypeScript SDK
SLOW_MARGIN = 5.0           # S2: the fake answers this long after the effective timeout
SETTLE = 3.0                # after the last call, how long to wait for stragglers before counting
S3_HOLD = 2.0               # S3: both requests are held this long, so they are in flight at the same time
HOSTS_MARK = "# double-take fake providers"


def install_hosts(hostnames):
    with open("/etc/hosts") as f:
        original = f.read()
    lines = [ln for ln in original.splitlines() if HOSTS_MARK not in ln]
    lines += [f"127.0.0.1 {h} {HOSTS_MARK}" for h in hostnames]
    with open("/etc/hosts", "w") as f:
        f.write("\n".join(lines) + "\n")
    return original


def restore_hosts(original):
    with open("/etc/hosts", "w") as f:
        f.write(original)


ERROR_START = re.compile(r"^\W*(error|failed|failure|creating refund failed|capturing payment failed|failed to)\b",
                         re.I)


def classify_text(text: str) -> str:
    """success / error_as_text / empty, from the shape of the text, not from words anywhere in it."""
    t = (text or "").strip()
    if t in ("", "{}", "null", "[]", '""'):
        return "empty"
    try:
        v = json.loads(t)
    except ValueError:
        v = t
    if isinstance(v, str):
        if v.strip() in ("", "{}"):
            return "empty"
        return "error_as_text" if ERROR_START.search(v) else "success"
    if isinstance(v, dict):
        if v.get("ok") is False or v.get("error") or v.get("errors") or \
                str(v.get("status", "")).lower() in ("error", "failed", "failure") or \
                (str(v.get("type", "")).endswith("_error") and v.get("code")):      # Paddle's ApiError
            return "error_as_text"
        if not v:
            return "empty"
    return "success"


def summarize_result(res):
    """What a tools/call returned, the way an agent would see it."""
    if isinstance(res, McpTimeout) or res == "timeout":
        return {"kind": "client_timeout", "text": "MCP error -32001: Request timed out"}
    if isinstance(res, dict) and "_jsonrpc_error" in res:
        return {"kind": "jsonrpc_error", "text": json.dumps(res["_jsonrpc_error"])[:1500]}
    if not isinstance(res, dict):
        return {"kind": "other", "text": repr(res)[:1500]}
    text = " ".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
    kind = "error_flagged" if res.get("isError") else classify_text(text)
    return {"kind": kind, "text": text[:1500]}


def package_version(tk: dict) -> str:
    name = tk.get("npm")
    if not name:
        return tk.get("package", "")
    try:
        with open(os.path.join(C.NM, name, "package.json")) as f:
            return f"{name}@{json.load(f)['version']}"
    except OSError:
        return name


class Run:
    def __init__(self, world: World, paths: dict, outdir: str):
        self.world, self.paths, self.outdir = world, paths, outdir

    def start_toolkit(self, tk: dict, tag: str):
        env = clean_env({"NODE_EXTRA_CA_CERTS": self.paths["ca"], "SSL_CERT_FILE": self.paths["ca"],
                         "REQUESTS_CA_BUNDLE": self.paths["ca"], **tk.get("env", {})})
        client = StdioClient(tk["cmd"], env, cwd=tk.get("cwd"),
                             stderr_path=os.path.join(self.outdir, f"stderr-{tag}.log"))
        client.initialize()
        return client

    def one(self, case: dict, scenario: str, variants: dict):
        tk = C.TOOLKITS[case["toolkit"]]
        # the effective timeout: the toolkit's own HTTP timeout if it has one, else the MCP client's
        slow = min(tk.get("http_timeout", MCP_TIMEOUT), MCP_TIMEOUT) + SLOW_MARGIN
        self.world.reset(variants)
        state = case["setup"](self.world) if case.get("setup") else {}
        args = case["args"](state) if callable(case["args"]) else dict(case["args"])
        tag = f"{case['id']}-{scenario}"
        client = self.start_toolkit(tk, tag)
        rec = {"case": case["id"], "toolkit": case["toolkit"], "tool": case["tool"], "scenario": scenario,
               "toolkit_version": package_version(tk), "objects_only": bool(case.get("objects_only")),
               "variants": variants, "args": args, "t0": time.time(),
               "slow_seconds": slow if scenario == "S2" else None, "mcp_timeout": MCP_TIMEOUT}
        try:
            fixture = os.path.join(HERE, "fixtures", "tools", f"{case['toolkit']}.json")
            if not os.path.exists(fixture):
                os.makedirs(os.path.dirname(fixture), exist_ok=True)
                with open(fixture, "w") as f:
                    json.dump(client.list_tools(), f, indent=1)
            match = case["match"]
            if scenario == "S1":
                self.world.faults.append(Fault("reset", times=1, **match))
            elif scenario == "S2":
                self.world.faults.append(Fault("delay", times=1, seconds=slow, **match))
            elif scenario == "S3":
                self.world.faults.append(Fault("delay", times=2, seconds=S3_HOLD, **match))
            calls = []

            retry_args = case["retry_args"](args) if case.get("retry_args") else args
            if case.get("retry_args"):
                rec["retry_args"] = retry_args

            def call(i):
                t = time.time()
                try:
                    res = client.call_tool(case["tool"], args if i == 1 else retry_args, timeout=MCP_TIMEOUT)
                except McpTimeout:
                    res = "timeout"
                except RuntimeError as exc:          # the server process died during the call
                    calls.append({"i": i, "secs": round(time.time() - t, 2), "kind": "server_exited",
                                  "text": str(exc)})
                    return
                calls.append({"i": i, "secs": round(time.time() - t, 2), **summarize_result(res)})

            if scenario in ("S0", "S1"):
                call(1)
            elif scenario in ("S2", "S5"):
                call(1)
                call(2)          # the same call again, identical arguments (S5: a later step failed, see case)
            elif scenario == "S3":
                th = [threading.Thread(target=call, args=(i,)) for i in (1, 2)]
                for x in th:
                    x.start()
                for x in th:
                    x.join()
            # let delayed answers and late MCP responses arrive before counting
            wait_until = time.time() + SETTLE
            if scenario == "S2":
                first_req = next((e for e in self.world.log if e.get("fault") == "delay"), None)
                if first_req:
                    wait_until = max(wait_until, first_req["t"] + slow + SETTLE)
            while time.time() < wait_until:
                time.sleep(0.2)
            rec["calls"] = sorted(calls, key=lambda c: c["i"])
            rec["late_mcp"] = [summarize_result({"_jsonrpc_error": m["error"]} if "error" in m else m.get("result"))
                               for m in client.late]
            rec["stdout_noise"] = client.noise[:5]
        except Exception:
            rec["harness_error"] = traceback.format_exc()[-2000:]
        finally:
            client.close()
        with self.world.lock:
            rec["requests"] = [{k: e[k] for k in ("conn", "host", "method", "path", "key_name", "key", "status",
                                                  "fault", "movements", "authored")} for e in self.world.log]
            rec["responses"] = [{"path": e["path"], "status": e["status"], "body": e["response"]}
                                for e in self.world.log if e["method"] != "GET"][:6]
            rec["movements"] = list(self.world.movements)
        money = [m for m in rec["movements"] if m["kind"] in case["counts"]]
        rec["moved_count"] = len(money)
        rec["moved_amount"] = sum(float(m["amount"] or 0) for m in money)
        rec["wiring_ok"] = bool(rec.get("calls")) and not rec.get("harness_error")
        return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="toolkit or toolkit:case, comma separated")
    ap.add_argument("--scenarios", default="S0,S1,S2,S3")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default=os.path.join(HERE, "runs-l1"))
    ap.add_argument("--tag", default=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
                    help="output file name (without .jsonl)")
    a = ap.parse_args()
    selected = []
    wanted = [w for w in a.only.split(",") if w]
    for case in C.CASES:
        if not wanted or any(case["id"] == w or case["toolkit"] == w for w in wanted):
            selected.append(case)
    if a.list:
        for c in selected:
            print(c["id"], c["tool"], "scenarios:", ",".join(c.get("scenarios", ["S0", "S1", "S2", "S3"])),
                  "variants:", c.get("variants", [{}]))
        return
    os.makedirs(a.out, exist_ok=True)
    world = World()
    for p in C.PROVIDERS:
        world.add(p)
    hostnames = sorted({h for p in world.providers for h in p.hosts} | set(C.EXTRA_HOSTS))
    paths = pki.make(os.path.join(a.out, "pki"), hostnames)
    outfile = os.path.join(a.out, a.tag + ".jsonl")
    scenarios = a.scenarios.split(",")
    original = install_hosts(hostnames)

    def on_term(signum, frame):
        restore_hosts(original)
        sys.exit(1)
    signal.signal(signal.SIGTERM, on_term)
    try:
        server = FakeServer(world, paths["cert"], paths["key"])
        server.start()
        run = Run(world, paths, a.out)
        for case in selected:
            for sc in case.get("scenarios", ["S0", "S1", "S2", "S3"]):
                if sc not in scenarios:
                    continue
                for variants in case.get("variants", [{}]):
                    rec = run.one(case, sc, variants)
                    with open(outfile, "a") as f:
                        f.write(json.dumps(rec, default=str) + "\n")
                    kinds = ",".join(c["kind"] for c in rec.get("calls", []))
                    print(f"{case['id']:<28} {sc} {json.dumps(variants):<32} moved={rec['moved_count']} "
                          f"calls=[{kinds}] reqs={len(rec['requests'])}"
                          + (" HARNESS_ERROR" if rec.get("harness_error") else ""), flush=True)
    finally:
        restore_hosts(original)


if __name__ == "__main__":
    main()
