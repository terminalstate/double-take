"""Time and randomness for the fake providers.

Layer 1 runs on the real clock. Layer 2 and the adapter tests switch to deterministic mode, so the same sequence of
calls produces byte-identical provider answers (ids, timestamps) in the cloud probe and on another machine.

State belongs to a World (World.reset creates it). The fake server (one thread) uses the state of the last reset;
layer 2 runs several trials at once in threads, so each thread binds its own World's state with `use()`.
"""
from __future__ import annotations

import datetime
import random
import threading
import time
import uuid

DEFAULT_T0 = 1791230000.0          # 2026-10-05T19:53:20Z: the clock of the probe recordings


class State:
    def __init__(self, fixed: bool = False, seed: int = 0, t0: float = DEFAULT_T0):
        self.fixed, self.t0, self.step = fixed, t0, 0
        self.rng = random.Random(seed) if fixed else random.Random()


_global = State()
_local = threading.local()


def reset(fixed: bool = False, seed: int = 0, t0: float = DEFAULT_T0) -> State:
    global _global
    _global = State(fixed, seed, t0)
    use(_global)
    return _global


def use(state: State) -> None:
    _local.state = state


def _s() -> State:
    return getattr(_local, "state", None) or _global


def now() -> float:
    s = _s()
    if s.fixed:
        s.step += 1
        return s.t0 + s.step
    return time.time()


def utcnow() -> datetime.datetime:
    return datetime.datetime.fromtimestamp(now(), datetime.timezone.utc)


def choice(seq):
    return _s().rng.choice(seq)


def uuid4() -> str:
    return str(uuid.UUID(int=_s().rng.getrandbits(128), version=4))


def hexbytes(n: int) -> str:
    rng = _s().rng
    return "".join(rng.choice("0123456789abcdef") for _ in range(2 * n))
