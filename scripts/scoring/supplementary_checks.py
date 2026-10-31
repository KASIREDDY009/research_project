#!/usr/bin/env python3
"""Supplementary checks of the nine runs, read from results/runs and notebooks/tables; nothing is written.

coldstart: alarm rates on windows with and without a cold start. blocks: the F1 forfeitures re-bootstrapped
by fault-episode blocks and by whole runs. prevalence: F1 estimated from each arm's recall and false-alarm
rate at other fault-window shares. openstack: the OpenStack source labelled from anomaly_labels.txt only,
and the OpenStack-trained baseline re-scored on it.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from sflad.data.event_io import events_from_jsonl  # noqa: E402
from sflad.data.loghub import load_openstack  # noqa: E402
from sflad.pipeline.train_eval import load_config, transfer_detector  # noqa: E402

RUNS = ROOT / "results" / "runs"
APPS = ("orders", "bookings")
SF = ("source_free", "source_free_deeplog")
BL = ("transfer", "transfer_openstack", "transfer_similar")
PRIMARY = SF + BL + ("threshold",)


def load(run: str, app: str):
    d = RUNS / run / app
    held = [json.loads(line) for line in (d / "raw" / "events.jsonl").open()]
    held = [e for e in held if e["split"] != "train"]
    wp = json.loads((d / "processed" / "window_predictions.json").read_text())
    episodes = [json.loads(line) for line in (d / "raw" / "episodes.jsonl").open()]
    return held, wp, episodes


def coldstart(_: argparse.Namespace) -> None:
    groups = {
        "latency fault windows, cold start": lambda y, c, k, cs: y and c == "latency" and cs,
        "latency fault windows, no cold start": lambda y, c, k, cs: y and c == "latency" and not cs,
        "other fault windows, cold start": lambda y, c, k, cs: y and c != "latency" and cs,
        "other fault windows, no cold start": lambda y, c, k, cs: y and c != "latency" and not cs,
        "normal (not elasticity), cold start": lambda y, c, k, cs: not y and not k and cs,
        "normal (not elasticity), no cold start": lambda y, c, k, cs: not y and not k and not cs,
        "elasticity windows, cold start": lambda y, c, k, cs: k and cs,
        "elasticity windows, no cold start": lambda y, c, k, cs: k and not cs,
    }
    for app in APPS:
        rows = []
        for n in range(1, 10):
            _, wp, _ = load(f"run{n}", app)
            for i, y in enumerate(wp["y_true"]):
                rows.append((y, wp["window_categories"][i], wp["control_windows"][i], wp["cold_start_windows"][i],
                             {a: wp["y_pred"][a][i] for a in PRIMARY}))
        print(f"\n{app}: share of windows alarmed (recall for fault rows, false-alarm rate for normal rows)")
        print(f"{'group':40s} {'windows':>7s} " + " ".join(f"{a[:12]:>12s}" for a in PRIMARY))
        for name, keep in groups.items():
            sel = [r for r in rows if keep(*r[:4])]
            print(f"{name:40s} {len(sel):7d} " + " ".join(
                f"{sum(r[4][a] for r in sel) / len(sel):12.3f}" if sel else f"{'N/A':>12s}" for a in PRIMARY))


def f1(tp: float, fp: float, fn: float) -> float:
    return 2 * tp / (2 * tp + fp + fn) if tp else 0.0


def blocks(a: argparse.Namespace) -> None:
    rng = np.random.default_rng(a.seed)
    for app in APPS:
        runs = []
        for n in range(1, 10):
            held, wp, episodes = load(f"run{n}", app)
            injected = sorted(e["inject_ms"] for e in episodes)
            y = np.array(wp["y_true"])
            control = np.array(wp["control_windows"])
            control_idx = np.where(control)[0]
            keys = [("elasticity", int(np.searchsorted(control_idx, i) * 8 // max(len(control_idx), 1)))
                    if control[i] else
                    ("episode", bisect.bisect_right(injected, held[20 * i + 19]["timestamp_ms"]) - 1)
                    for i in range(len(y))]
            index = {k: j for j, k in enumerate(dict.fromkeys(keys))}
            counts = np.zeros((len(index), len(SF + BL), 3))
            for i, k in enumerate(keys):
                for m, arm in enumerate(SF + BL):
                    p = wp["y_pred"][arm][i]
                    counts[index[k], m] += (p & y[i], p & (1 - y[i]), (1 - p) & y[i])
            runs.append(counts)

        def forfeitures(total):
            return {(b, s): f1(*total[(SF + BL).index(b)]) - f1(*total[(SF + BL).index(s)]) for b in BL for s in SF}

        point = forfeitures(sum(c.sum(0) for c in runs))
        by_block, by_run = [], []
        for _ in range(a.resamples):
            by_block.append(forfeitures(sum(c[rng.integers(0, len(c), len(c))].sum(0) for c in runs)))
            by_run.append(forfeitures(sum(runs[i].sum(0) for i in rng.integers(0, 9, 9))))
        print(f"\n{app}: {sum(len(c) for c in runs)} blocks (a fault episode with its following calls; "
              f"the elasticity window in 8) in 9 runs, {a.resamples} resamples, seed {a.seed}")
        print(f"{'baseline - source-free':44s} {'F1 forfeiture':>13s}   block 95% CI     upper   run 95% CI       upper")
        for k, v in point.items():
            e = np.array([r[k] for r in by_block])
            r = np.array([r[k] for r in by_run])
            print(f"{k[0] + ' - ' + k[1]:44s} {v:+13.3f}   [{np.percentile(e, 2.5):+.3f}, {np.percentile(e, 97.5):+.3f}]"
                  f"  {np.percentile(e, 95):+.3f}   [{np.percentile(r, 2.5):+.3f}, {np.percentile(r, 97.5):+.3f}]"
                  f"  {np.percentile(r, 95):+.3f}")


def prevalence(_: argparse.Namespace) -> None:
    tables = ROOT / "notebooks" / "tables"
    pooled = {(r["application"], r["detector"]): r for r in csv.DictReader((tables / "pooled_metrics.csv").open())}
    alarms = {(r["application"], r["detector"]): r for r in csv.DictReader((tables / "false_alarms.csv").open())}
    arms = ["Isolation Forest (source-free)", "DeepLog-style (source-free)", "BGL-trained baseline",
            "OpenStack-trained baseline", "Similar-application baseline", "Threshold alarms"]
    shares = (0.10, 0.05, 0.01)

    def estimate(recall: float, far: float, p: float) -> float:
        tp, fp = recall * p, far * (1 - p)
        precision = tp / (tp + fp) if tp + fp else 0.0
        return 2 * precision * recall / (precision + recall) if precision + recall else 0.0

    for app in APPS:
        first = pooled[(app, arms[0])]
        observed = float(first["fault_windows"]) / float(first["windows"])
        ps = (observed,) + shares
        print(f"\n{app}: F1 estimated at fault-window share p (observed share {observed:.3f})")
        print(f"{'arm':32s} recall  false-alarm rate  " + "  ".join(f"p={p:.3f}" for p in ps))
        f = {}
        for arm in arms:
            recall, far = float(pooled[(app, arm)]["recall"]), float(alarms[(app, arm)]["rate_heldout"])
            f[arm] = [estimate(recall, far, p) for p in ps]
            print(f"{arm:32s} {recall:.3f}   {far:.4f}            " + "  ".join(f"{v:.3f}  " for v in f[arm]))
        print("F1 forfeiture (baseline minus source-free) at the same shares:")
        for s in arms[:2]:
            for b in arms[2:5]:
                print(f"  {b + ' - ' + s:62s} " + "  ".join(f"{f[b][i] - f[s][i]:+.3f}" for i in range(len(ps))))


def openstack(_: argparse.Namespace) -> None:
    full = ROOT / "data" / "public_corpus" / "full"
    source = load_openstack([full / "openstack_normal1.log", full / "openstack_abnormal.log"],
                            full / "anomaly_labels.txt", split="source")
    cfg = load_config(ROOT / "configs" / "default.yaml")
    window, step = int(cfg["features"]["window_size"]), int(cfg["features"]["step_size"])
    labels = [e.is_anomaly for e in source]
    n_windows = len(labels) // window
    anomalous = sum(any(labels[w * window:(w + 1) * window]) for w in range(n_windows))
    print(f"OpenStack source labelled from anomaly_labels.txt only: {len(source)} lines, {sum(labels)} anomalous; "
          f"{n_windows} windows of {window} lines, {anomalous} anomalous")
    print(f"{'run/app':16s} {'alarms (shipped source)':>24s} {'alarms (relabelled)':>20s} {'F1 (relabelled)':>16s}")
    for n in range(1, 10):
        for app in APPS:
            d = RUNS / f"run{n}" / app
            events = events_from_jsonl(d / "raw" / "events.jsonl")
            shipped = json.loads((d / "processed" / "window_predictions.json").read_text())["y_pred"]
            det = transfer_detector(cfg, window, step)
            det.fit(events, source_events=source)
            res = det.predict(events)
            y, p = np.asarray(res.y_true), np.asarray(res.y_pred)
            score = f1(int((p & y).sum()), int((p & (1 - y)).sum()), int(((1 - p) & y).sum()))
            print(f"run{n}/{app:10s} {sum(shipped['transfer_openstack']):24d} {int(p.sum()):20d} {score:16.3f}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="check", required=True)
    sub.add_parser("coldstart").set_defaults(run=coldstart)
    b = sub.add_parser("blocks")
    b.add_argument("--resamples", type=int, default=2000)
    b.add_argument("--seed", type=int, default=42)
    b.set_defaults(run=blocks)
    sub.add_parser("prevalence").set_defaults(run=prevalence)
    sub.add_parser("openstack").set_defaults(run=openstack)
    a = p.parse_args(argv)
    a.run(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
