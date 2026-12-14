#!/usr/bin/env python3
"""Run the latency experiment matrix and write results/raw/<experiment>.jsonl. Re-runnable: finished cells are skipped.

    sudo python3 scripts/matrix.py heatmap ladder transports     # SCHED_FIFO and mlockall need root/CAP_SYS_NICE
"""

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "build" / "pingpong"
RAW = ROOT / "results" / "raw"
NCPU = os.cpu_count() or 2


def run(label: str, **kw) -> dict:
    args = [str(BIN), "--label", label]
    for k, v in kw.items():
        if v is True:
            args.append(f"--{k}")
        elif v not in (None, False):
            args += [f"--{k}", str(v)]
    out = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if out.returncode not in (0, 1):
        raise RuntimeError(f"{args}: {out.stderr.strip()}")
    return json.loads(out.stdout)


@contextlib.contextmanager
def noise(cpus: list[int]):
    """Background load on the given CPUs: busy loops plus cache thrashing, like a noisy co-tenant process."""
    if not cpus:
        yield
        return
    p = subprocess.Popen(["stress-ng", "--cpu", str(len(cpus)), "--cache", "1", "--taskset", ",".join(map(str, cpus)),
                          "--timeout", "0", "--quiet"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import time
        time.sleep(1.0)
        yield
    finally:
        p.terminate()
        p.wait()


class Sink:
    def __init__(self, name: str):
        RAW.mkdir(parents=True, exist_ok=True)
        self.path = RAW / f"{name}.jsonl"
        self.done = {json.loads(l)["label"] for l in self.path.open()} if self.path.exists() else set()

    def __call__(self, label: str, **kw):
        if label in self.done:
            return
        d = run(label, **kw)
        with self.path.open("a") as f:
            f.write(json.dumps(d) + "\n")
        self.done.add(label)
        print(f"{label:55} p50={d['p50']:>7} p99={d['p99']:>8} p99.99={d['p9999']:>9} max={d['max']:>9}", flush=True)


def heatmap(iters: int):
    """SPSC spin round trip for every ordered pair of CPUs: shows the core topology."""
    s = Sink("heatmap")
    for a in range(NCPU):
        for b in range(NCPU):
            if a != b:
                s(f"heat {a}-{b}", transport="spsc", wait="spin", cpus=f"{a},{b}", iters=iters, warmup=iters // 10,
                  batch=100)


def best_pair() -> tuple[int, int]:
    path = RAW / "heatmap.jsonl"
    if not path.exists():
        return 0, 1
    rows = [json.loads(l) for l in path.open()]
    r = min(rows, key=lambda d: d["p50"] * 1000 + d["p99"])
    return r["cpu_a"], r["cpu_b"]


def transports(iters: int, reps: int):
    """Every transport x wait mode on the best pair, pinned, default scheduler, quiet host."""
    s = Sink("transports")
    a, b = best_pair()
    for t in ("spsc", "futex", "eventfd", "pipe", "unix", "udp", "condvar"):
        for w in ("spin", "block"):
            if t == "condvar" and w == "spin":
                continue
            for r in range(reps):
                s(f"{t}/{w} rep{r}", transport=t, wait=w, cpus=f"{a},{b}", iters=iters, warmup=iters // 10)


LADDER = [  # cumulative tuning steps
    ("1 default", {}),
    ("2 pinned", {"pin": True}),
    ("3 pinned+fifo", {"pin": True, "sched": "fifo"}),
    ("4 pinned+fifo+mlock", {"pin": True, "sched": "fifo", "mlock": True}),
]


def ladder(iters: int, reps: int):
    """Tuning steps x {quiet, noisy host} for three representative paths."""
    s = Sink("ladder")
    a, b = best_pair()
    others = [c for c in range(NCPU) if c not in (a, b)]
    for env, noisy in (("quiet", []), ("noisy", others)):
        with noise(noisy):
            for t, w in (("spsc", "spin"), ("futex", "block"), ("udp", "block")):
                for step, kw in LADDER:
                    for r in range(reps):
                        s(f"{env} {t}/{w} {step} rep{r}", transport=t, wait=w,
                          cpus=f"{a},{b}" if kw.get("pin") else None, sched=kw.get("sched"), mlock=kw.get("mlock"),
                          iters=iters, warmup=iters // 10)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("experiments", nargs="+", choices=["heatmap", "transports", "ladder"])
    ap.add_argument("--iters", type=int, default=500_000)
    ap.add_argument("--reps", type=int, default=3)
    a = ap.parse_args()
    if not BIN.exists():
        sys.exit(f"build first: cmake -S . -B build && cmake --build build ({BIN} missing)")
    for e in a.experiments:
        {"heatmap": lambda: heatmap(min(a.iters, 200_000)), "transports": lambda: transports(a.iters, a.reps),
         "ladder": lambda: ladder(a.iters, a.reps)}[e]()
