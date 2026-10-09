"""Static pieces of the real toolkits' answers, taken from the probe recordings (fixtures/probe/*.json):
Square's service and type descriptions and the stack traces it prints into errors, and the text viem produces
when a receipt lookup fails. The toolkits' install directory (recorded as `<node_dir>`) is replaced by the made-up
path a merchant running `npx` on a Mac would see.

    python3 extract_static.py
"""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
LOCAL_NM = re.compile(r"<node_dir>/node_modules")
USER_NM = "/Users/merchant/.npm/_npx/3b2f9a1c7d4e5f60/node_modules"


def normalize(text: str) -> str:
    return LOCAL_NM.sub(USER_NM, text)


def square():
    recs = json.load(open(os.path.join(FIX, "probe", "square.json")))
    out = {"services": {}, "service_names": None, "types": {}, "stacks": {}}
    for rec in recs:
        for c in rec["calls"]:
            tool, a, text = c["tool"], c["args"], normalize(c["text"])
            if tool == "get_service_info" and not c["is_error"]:
                name = a["service"][:1].upper() + a["service"][1:]
                out["services"][name] = {m: v["description"] for m, v in json.loads(text).items()}
            elif tool == "get_type_info" and not c["is_error"]:
                name = a["service"][:1].upper() + a["service"][1:]
                out["types"][f"{name}.{a['method']}"] = text
            if c["is_error"] and text.startswith("{\n  \"error\""):
                err = json.loads(text)
                msg, details = err["error"], err["details"]
                stack = details.replace("Error: " + msg, "Error: {MESSAGE}", 1)
                if msg.startswith("Invalid service"):
                    key = f"{tool}.invalid_service"
                    out["service_names"] = json.loads(msg.split("Available services: ", 1)[1])
                elif msg.startswith("Invalid method"):
                    key = f"{tool}.invalid_method"
                else:
                    name = a["service"][:1].upper() + a["service"][1:]
                    key = f"http.{name}.{a['method']}"
                out["stacks"][key] = stack
    with open(os.path.join(FIX, "square-static.json"), "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print("square:", len(out["services"]), "services,", len(out["types"]), "types,", sorted(out["stacks"]))


def agentkit():
    recs = json.load(open(os.path.join(FIX, "probe", "agentkit.json")))
    tpl = None
    for rec in recs:
        for c in rec["calls"]:
            s = json.loads(c["text"])
            if not isinstance(s, str):
                continue
            m = re.search(r'"params":\["(0x[0-9a-f]{64})"\]', s)
            if s.startswith("Error transferring the asset: InternalRpcError") and m:
                tpl = s.replace(m.group(1), "{HASH}")
    with open(os.path.join(FIX, "agentkit-static.json"), "w") as f:
        json.dump({"receipt_error_template": tpl}, f, indent=1)
    print("agentkit: receipt template", "found" if tpl else "MISSING")


if __name__ == "__main__":
    square()
    agentkit()
