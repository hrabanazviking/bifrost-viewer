#!/usr/bin/env python3
"""H3 — Golden-set regression gate for the Bifrost second brain.

Compares a bench_accuracy run against the banked accepted baseline
(scripts/hardening/golden_baseline.json) and fails when any BOUND
metric regresses beyond tolerance.

What the gate binds (decided in docs/hardening/H3_RECORD.md):
  - Paths: hybrid (the viewer's own composition — the product path)
    and fts (deterministic SQL; reproduced Phase A exactly in both
    the H1 runs and the H3 re-baseline run).
  - The semantic path is REPORTED but NOT bound: its numbers wobble
    run-to-run from vector-order variance on code nobody touched
    (Phase A 0.408 R@60 -> H1/H3 0.383), so binding it would make
    the gate cry wolf. It is printed as WARN-only rows.
  - Metrics per path x kind (ALL, title, phrase, keywords):
    recall@5, recall@10, recall@60, mrr. A regression is
    fresh < baseline - tolerance (default tolerance 0.02).
    Improvements never fail the gate.

Usage:
  uv run --frozen python scripts/hardening/check_regression.py [--results RUN.json]
      [--baseline golden_baseline.json] [--tolerance 0.02] [--paths hybrid,fts]
  With no --results, bench_accuracy.py --phase measure is run first
  (needs DB + Ollama, like the harness itself).

Exit codes: 0 = pass, 1 = regression (or a bound metric missing),
2 = harness error (unreadable/malformed input, bench run failed).
Secrets are never read by this script except through bench_accuracy
(which loads the main checkout .env in-process and never prints it).
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BASELINE = HERE / "golden_baseline.json"
METRICS = ("recall@5", "recall@10", "recall@60", "mrr")
LABELS = {"recall@5": "R@5", "recall@10": "R@10", "recall@60": "R@60", "mrr": "MRR"}
DEFAULT_PATHS = ("hybrid", "fts")


def extract_aggregates(doc, source: str) -> dict:
    """Accept a bench_accuracy results file ({retrieval:{aggregates}})
    or a baseline file ({aggregates}) and return the aggregates dict."""
    if not isinstance(doc, dict):
        raise ValueError(f"{source}: top level is not an object")
    agg = None
    if isinstance(doc.get("aggregates"), dict):
        agg = doc["aggregates"]
    elif isinstance(doc.get("retrieval"), dict):
        agg = doc["retrieval"].get("aggregates")
    if not isinstance(agg, dict) or not agg:
        raise ValueError(f"{source}: no aggregates found")
    return agg


def load_aggregates(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
    except Exception as e:
        raise ValueError(f"{path}: cannot read/parse ({type(e).__name__})") from e
    return extract_aggregates(doc, str(path))


def compare(baseline: dict, fresh: dict, tolerance: float,
            bound_paths=DEFAULT_PATHS) -> dict:
    """Pure comparison. Returns {rows, failures, warnings} where each row is
    {key, metric, baseline, fresh, delta, bound, status} and status is one of
    ok / REGRESSION / MISSING / warn-regression (unbound path only)."""
    rows, failures, warnings = [], [], []
    for key in sorted(set(baseline) | set(fresh)):
        path = key.split("|", 1)[0]
        bound = path in bound_paths
        for metric in METRICS:
            b = (baseline.get(key) or {}).get(metric)
            f = (fresh.get(key) or {}).get(metric)
            if b is None and f is None:
                continue
            if b is None or f is None:
                if bound:
                    row = {"key": key, "metric": metric, "baseline": b, "fresh": f,
                           "delta": None, "bound": bound, "status": "MISSING"}
                    rows.append(row); failures.append(row)
                continue
            delta = f - b
            regressed = delta < -tolerance - 1e-9  # epsilon: 0.78-0.80 is -0.020000000000000018 in binary float
            status = "ok"
            if regressed:
                status = "REGRESSION" if bound else "warn-regression"
            row = {"key": key, "metric": metric, "baseline": b, "fresh": f,
                   "delta": delta, "bound": bound, "status": status}
            rows.append(row)
            if status == "REGRESSION":
                failures.append(row)
            elif status == "warn-regression":
                warnings.append(row)
    return {"rows": rows, "failures": failures, "warnings": warnings}


def format_report(result: dict, tolerance: float) -> str:
    lines = [f"{'cell':22s} {'metric':6s} {'baseline':>9s} {'fresh':>9s} {'delta':>8s}  status",
             "-" * 78]
    for r in result["rows"]:
        b = f"{r['baseline']:.3f}" if r["baseline"] is not None else "-"
        f = f"{r['fresh']:.3f}" if r["fresh"] is not None else "-"
        d = f"{r['delta']:+.3f}" if r["delta"] is not None else "-"
        tag = r["status"] + ("" if r["bound"] else " (unbound)")
        lines.append(f"{r['key']:22s} {LABELS[r['metric']]:6s} {b:>9s} {f:>9s} {d:>8s}  {tag}")
    lines.append("-" * 78)
    if result["failures"]:
        lines.append(f"FAIL: {len(result['failures'])} bound cell(s) regressed beyond "
                     f"tolerance {tolerance} or are missing:")
        for r in result["failures"]:
            lines.append(f"  REGRESSION {r['key']} {LABELS[r['metric']]} "
                         f"baseline={r['baseline']} fresh={r['fresh']}")
    else:
        lines.append(f"PASS: no bound metric regressed beyond tolerance {tolerance}.")
    for r in result["warnings"]:
        lines.append(f"  warn (unbound): {r['key']} {LABELS[r['metric']]} "
                     f"delta={r['delta']:+.3f}")
    return "\n".join(lines)


def run_bench(out_path: Path) -> int:
    cmd = [sys.executable, str(HERE / "bench_accuracy.py"), "--phase", "measure",
           "--out", str(out_path)]
    print("running:", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(HERE.parents[1])).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="Golden-set regression gate (H3)")
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    ap.add_argument("--results", default=None,
                    help="bench_accuracy results JSON; if omitted, the bench is run")
    ap.add_argument("--tolerance", type=float, default=0.02)
    ap.add_argument("--paths", default=",".join(DEFAULT_PATHS),
                    help="comma-separated bound paths (default hybrid,fts)")
    args = ap.parse_args()
    bound_paths = tuple(p.strip() for p in args.paths.split(",") if p.strip())
    try:
        baseline = load_aggregates(Path(args.baseline))
    except ValueError as e:
        print(f"HARNESS ERROR: {e}", file=sys.stderr)
        return 2
    results_path = args.results
    tmp = None
    if results_path is None:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        tmp.close()
        if run_bench(Path(tmp.name)) != 0:
            print("HARNESS ERROR: bench_accuracy run failed", file=sys.stderr)
            return 2
        results_path = tmp.name
    try:
        fresh = load_aggregates(Path(results_path))
    except ValueError as e:
        print(f"HARNESS ERROR: {e}", file=sys.stderr)
        return 2
    result = compare(baseline, fresh, args.tolerance, bound_paths)
    print(format_report(result, args.tolerance))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
