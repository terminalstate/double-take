"""The adapters must answer exactly what the real toolkits answered (fixtures/probe/*.json, made by probe.py).

    python3 -m unittest test_adapters -v
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import adapters as A  # noqa: E402
import cases as C  # noqa: E402
from extract_static import normalize  # noqa: E402
from fake.core import World  # noqa: E402

SETUPS = {"razorpay_captured": C.razorpay_captured, "square_payment": C.square_payment,
          "adyen_payment": C.adyen_payment}


def paypal_capture_order(world):
    world.get("paypal").add_capture("2GG279541U471931P", 5000, order_id="5O190127TN364715T")


SETUPS["paypal_capture_order"] = paypal_capture_order


def norm(toolkit, text):
    return normalize(text)


def replay(toolkit, rec):
    world = World()
    for p in C.PROVIDERS:
        world.add(p)
    world.reset(rec["variants"], deterministic=True, seed=rec["seed"])
    if rec["setup"]:
        SETUPS[rec["setup"]](world)
    adapter = A.ADAPTERS[toolkit](world)
    if toolkit == "paypal":   # the probe ran this toolkit against its sandbox environment
        adapter.HOST = "api.sandbox.paypal.com"
    for c in rec["calls"]:
        yield c, adapter.call(c["tool"], c["args"])


class AdapterExactness(unittest.TestCase):
    pass


def _make(toolkit):
    def test(self):
        recs = A.load_json(os.path.join(HERE, "fixtures", "probe", f"{toolkit}.json"))
        checked = authored = 0
        for rec in recs:
            for c, out in replay(toolkit, rec):
                if out["authored"]:
                    authored += 1
                    continue
                checked += 1
                with self.subTest(tool=c["tool"], args=c["args"]):
                    self.assertEqual(norm(toolkit, out["text"]), norm(toolkit, c["text"]))
                    self.assertEqual(out["is_error"], c["is_error"])
        print(f"\n{toolkit}: {checked} answers compared, {authored} answers written by the adapter (not compared)")
    return test


for _tk in A.ADAPTERS:
    if os.path.exists(os.path.join(HERE, "fixtures", "probe", f"{_tk}.json")):
        setattr(AdapterExactness, f"test_{_tk}", _make(_tk))

if __name__ == "__main__":
    unittest.main()
