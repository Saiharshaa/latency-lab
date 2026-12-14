#!/usr/bin/env python3
"""results/raw/*.jsonl -> results/RESULTS.md + charts. Each config's repetitions are summarised by their median."""

import json
import statistics as st
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RAW, OUT = ROOT / "results" / "raw", ROOT / "results"
PCTS = [("p50", "p50"), ("p99", "p99"), ("p999", "p99.9"), ("p9999", "p99.99"), ("max", "max")]


def load(name):
    p = RAW / f"{name}.jsonl"
    return [json.loads(l) for l in p.open()] if p.exists() else []


def group(rows, key):
    g = defaultdict(list)
    for r in rows:
        g[key(r)].append(r)
    return {k: {p: st.median(x[p] for x in v) for p, _ in PCTS} | {"n": len(v)} for k, v in g.items()}


def fmt(ns):
    return f"{ns / 1000:.1f} µs" if ns >= 10_000 else f"{ns:,.0f} ns"


def table(rows, first):
    head = f"| {first} | " + " | ".join(lbl for _, lbl in PCTS) + " |"
    lines = [head, "|---|" + "---:|" * len(PCTS)]
    for k, v in rows:
        lines.append(f"| {k} | " + " | ".join(fmt(v[p]) for p, _ in PCTS) + " |")
    return lines


def main():
    md = ["# Results", ""]
    meta = (load("transports") or load("ladder") or load("heatmap") or [{}])[0]
    md += [f"Timer resolution in this environment: **{meta.get('resolution_ns', '?')} ns**. "
           "Each row is the median of 3 runs × 500k round trips.", ""]

    tr = load("transports")
    if tr:
        g = group(tr, lambda r: f"{r['transport']}/{r['wait']}")
        order = sorted(g.items(), key=lambda kv: kv[1]["p50"])
        md += ["## Transports (pinned, default scheduler, quiet host)", ""] + table(order, "transport / wait") + [""]
        fig, ax = plt.subplots(figsize=(8, 4.2))
        names = [k for k, _ in order]
        for (p, lbl), c in zip(PCTS[:4], ("#1f4e79", "#2e75b6", "#9dc3e6", "#c55a11"), strict=True):
            ax.plot(names, [v[p] for _, v in order], marker="o", label=lbl, color=c)
        ax.set_yscale("log")
        ax.set_ylabel("round-trip latency (ns, log)")
        ax.tick_params(axis="x", rotation=40)
        ax.legend(frameon=False, ncol=4)
        ax.grid(axis="y", alpha=0.3)
        ax.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        fig.savefig(OUT / "transports.png", dpi=150)
        plt.close(fig)
        md += ["![transports](transports.png)", ""]

    la = load("ladder")
    if la:
        g = group(la, lambda r: tuple(r["label"].rsplit(" rep", 1)[0].split(" ", 2)))  # (env, path, step)
        md += ["## Tuning ladder", "", "Each step adds to the previous one. *Noisy* = stress-ng CPU + cache "
               "thrash on every other CPU.", ""]
        paths = sorted({k[1] for k in g})
        fig, axes = plt.subplots(1, len(paths), figsize=(4.2 * len(paths), 3.8), sharey=False)
        for ax, path in zip(axes if len(paths) > 1 else [axes], paths, strict=True):
            md += [f"### {path}", ""]
            rows = []
            for env in ("quiet", "noisy"):
                steps = sorted(k[2] for k in g if k[0] == env and k[1] == path)
                rows += [(f"{env} · {s[2:]}", g[(env, path, s)]) for s in steps]
                ax.plot([s[2:].replace("+", "\n+") for s in steps], [g[(env, path, s)]["p9999"] for s in steps],
                        marker="o", label=f"{env} p99.99", ls="-" if env == "quiet" else "--")
                ax.plot([s[2:].replace("+", "\n+") for s in steps], [g[(env, path, s)]["p50"] for s in steps],
                        marker=".", label=f"{env} p50", ls="-" if env == "quiet" else "--", alpha=0.6)
            md += table(rows, "host · step") + [""]
            ax.set_title(path)
            ax.set_yscale("log")
            ax.tick_params(axis="x", labelsize=7)
            ax.grid(axis="y", alpha=0.3)
            ax.spines[["top", "right"]].set_visible(False)
        axes_list = axes if len(paths) > 1 else [axes]
        axes_list[0].set_ylabel("round trip (ns, log)")
        axes_list[-1].legend(frameon=False, fontsize=7)
        fig.tight_layout()
        fig.savefig(OUT / "ladder.png", dpi=150)
        plt.close(fig)
        md += ["![ladder](ladder.png)", ""]

    hm = load("heatmap")
    if hm:
        n = 1 + max(max(r["cpu_a"], r["cpu_b"]) for r in hm)
        M = [[float("nan")] * n for _ in range(n)]
        for r in hm:
            M[r["cpu_a"]][r["cpu_b"]] = r["p50"]
        fig, ax = plt.subplots(figsize=(5, 4.3))
        im = ax.imshow(M, cmap="viridis")
        ax.set_xlabel("responder CPU")
        ax.set_ylabel("initiator CPU")
        ax.set_xticks(range(n))
        ax.set_yticks(range(n))
        fig.colorbar(im, label="median round trip, ns (batched x100)")
        fig.tight_layout()
        fig.savefig(OUT / "heatmap.png", dpi=150)
        plt.close(fig)
        vals = [r["p50"] for r in hm]
        md += ["## Core-to-core round trip (SPSC, spin, batched ×100)", "",
               f"min {min(vals)} ns · median {st.median(vals):.0f} ns · max {max(vals)} ns across {len(vals)} ordered "
               "pairs.", "", "![heatmap](heatmap.png)", ""]
    (OUT / "RESULTS.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
