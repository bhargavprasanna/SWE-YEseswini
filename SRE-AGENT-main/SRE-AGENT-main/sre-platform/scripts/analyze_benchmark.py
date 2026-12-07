"""Offline paired statistical analysis for SRE-Agent Week 6-7 benchmark runs.

Reads `sre-platform/results/benchmark_runs.csv` (or several merged CSVs) and computes:
  - Per-policy success rates with 95% Wilson confidence intervals
  - Mean/median MTTR among successful recoveries
  - Paired McNemar test on (scenario, repetition) success outcomes
  - Paired Wilcoxon signed-rank test on MTTR (only pairs where BOTH policies succeeded)
"""

from __future__ import annotations

import csv
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def wilson_ci(successes: int, n: int) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    z = 1.96
    p = successes / n
    den = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / den
    margin = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / den
    return (round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4))


def exact_mcnemar_p(b_wins_only: int, c_wins_only: int) -> float:
    """Two-sided exact binomial McNemar p-value over discordant pairs (b, c)."""
    n_disc = b_wins_only + c_wins_only
    if n_disc == 0:
        return 1.0
    try:
        from scipy.stats import binomtest

        return float(binomtest(min(b_wins_only, c_wins_only), n_disc, 0.5, alternative="two-sided").pvalue)
    except ImportError:
        k = min(b_wins_only, c_wins_only)
        p_one_tail = sum(math.comb(n_disc, i) for i in range(k + 1)) * (0.5 ** n_disc)
        return min(1.0, 2.0 * p_one_tail)


def paired_wilcoxon_mttr(mttrs_a: list[float], mttrs_b: list[float]) -> dict[str, Any]:
    """Paired Wilcoxon signed-rank test on MTTR (where both policies succeeded)."""
    n_pairs = len(mttrs_a)
    if n_pairs < 2:
        return {"paired_count": n_pairs, "p_value": None, "mean_diff_b_minus_a": None}
    diffs = [b - a for a, b in zip(mttrs_a, mttrs_b)]
    mean_diff = round(sum(diffs) / n_pairs, 4)
    if all(abs(d) < 1e-9 for d in diffs):
        return {"paired_count": n_pairs, "p_value": 1.0, "mean_diff_b_minus_a": 0.0, "rank_biserial_effect": 0.0}
    # Matched-pairs rank-biserial correlation (-1..1): +1 means the challenger is slower in every pair.
    nonzero = [(abs(d), d) for d in diffs if abs(d) > 1e-9]
    order = sorted(range(len(nonzero)), key=lambda i: nonzero[i][0])
    ranks = [0.0] * len(nonzero)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and nonzero[order[j + 1]][0] == nonzero[order[i]][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    w_pos = sum(r for r, (_, d) in zip(ranks, nonzero) if d > 0)
    w_neg = sum(r for r, (_, d) in zip(ranks, nonzero) if d < 0)
    effect = round((w_pos - w_neg) / (w_pos + w_neg), 4) if (w_pos + w_neg) else 0.0
    sorted_d = sorted(diffs)
    median_diff = round(sorted_d[len(sorted_d) // 2] if len(sorted_d) % 2 else (sorted_d[len(sorted_d) // 2 - 1] + sorted_d[len(sorted_d) // 2]) / 2, 4)
    try:
        from scipy.stats import wilcoxon

        stat = wilcoxon(mttrs_a, mttrs_b, zero_method="wilcox")
        return {
            "paired_count": n_pairs,
            "statistic": round(float(stat.statistic), 4),
            "p_value": round(float(stat.pvalue), 6),
            "mean_diff_b_minus_a": mean_diff,
            "median_diff_b_minus_a": median_diff,
            "rank_biserial_effect": effect,
        }
    except Exception as exc:
        return {
            "paired_count": n_pairs,
            "p_value": None,
            "mean_diff_b_minus_a": mean_diff,
            "median_diff_b_minus_a": median_diff,
            "rank_biserial_effect": effect,
            "note": f"Install scipy (`pip install -r requirements-dev.txt`) for Wilcoxon p-value ({exc})",
        }


def newcombe_diff_ci(x1: int, n1: int, x2: int, n2: int) -> tuple[float, float]:
    """Newcombe (Wilson-based) 95% CI for the difference p1 - p2 of two proportions."""
    l1, u1 = wilson_ci(x1, n1)
    l2, u2 = wilson_ci(x2, n2)
    p1 = x1 / n1 if n1 else 0.0
    p2 = x2 / n2 if n2 else 0.0
    low = (p1 - p2) - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    high = (p1 - p2) + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    return (round(low, 4), round(high, 4))


def paired_newcombe_diff_ci(a: int, b: int, c: int, d: int) -> tuple[float, float]:
    """Newcombe (1998, method 10) 95% CI for p2 - p1 on PAIRED binary data.

    a = both succeed, b = reference only, c = challenger only, d = both fail. Unlike the unpaired formula this
    uses the within-pair correlation, so it is the right interval for the same runs scored under two policies.
    """
    n = a + b + c + d
    if n == 0:
        return (0.0, 0.0)
    p1 = (a + b) / n  # reference
    p2 = (a + c) / n  # challenger
    l1, u1 = wilson_ci(a + b, n)
    l2, u2 = wilson_ci(a + c, n)
    denom = (a + b) * (c + d) * (a + c) * (b + d)
    phi = ((a * d) - (b * c)) / math.sqrt(denom) if denom > 0 else 0.0
    phi = max(-1.0, min(1.0, phi))
    low = (p2 - p1) - math.sqrt(max(0.0, (p2 - l2) ** 2 + (u1 - p1) ** 2 - 2 * phi * (p2 - l2) * (u1 - p1)))
    high = (p2 - p1) + math.sqrt(max(0.0, (u2 - p2) ** 2 + (p1 - l1) ** 2 - 2 * phi * (u2 - p2) * (p1 - l1)))
    return (round(max(-1.0, low), 4), round(min(1.0, high), 4))


def holm_adjust(p_values: dict[str, float]) -> dict[str, float]:
    """Holm-Bonferroni step-down adjusted p-values."""
    ordered = sorted(p_values.items(), key=lambda kv: kv[1])
    m = len(ordered)
    adjusted: dict[str, float] = {}
    running = 0.0
    for i, (key, p) in enumerate(ordered):
        running = max(running, min(1.0, (m - i) * p))
        adjusted[key] = round(running, 6)
    return adjusted


def _ok(row: dict[str, str]) -> bool:
    return row["outcome_status"] == "success"


def analyze_csv(csv_path: Path, reference: str = "naive_cheapest") -> dict[str, Any]:
    """Per-policy and PER-SCENARIO analysis.

    Faults are randomised, but each scenario still has only a few distinct causal situations, so the
    honest unit is the scenario. Pooled numbers are shown for convenience only; every comparison also
    reports a per-scenario breakdown, an effect size with a 95% CI (Newcombe), and Holm-adjusted p-values.
    """
    with open(csv_path, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))

    by_policy: dict[str, list[dict[str, str]]] = defaultdict(list)
    grid: dict[tuple[str, str], dict[str, dict[str, str]]] = defaultdict(dict)
    for row in rows:
        by_policy[row["policy_mode"]].append(row)
        # repetition ids from merged CSVs may collide; suite_id disambiguates
        grid[(row["scenario"], f"{row.get('suite_id', '')}:{row['repetition']}")][row["policy_mode"]] = row

    scenarios = sorted({r["scenario"] for r in rows})
    summary: dict[str, Any] = {}
    for pol, items in sorted(by_policy.items()):
        n = len(items)
        wins = sum(1 for r in items if _ok(r))
        mttrs = [float(r["actual_mttr_seconds"]) for r in items if _ok(r) and r.get("actual_mttr_seconds")]
        summary[pol] = {
            "runs": n,
            "successes": wins,
            "success_rate": round(wins / n, 4) if n else None,
            "wilson_95_ci": list(wilson_ci(wins, n)),
            "mean_mttr_seconds": round(sum(mttrs) / len(mttrs), 3) if mttrs else None,
            "per_scenario": {
                sc: {
                    "runs": sum(1 for r in items if r["scenario"] == sc),
                    "successes": sum(1 for r in items if r["scenario"] == sc and _ok(r)),
                }
                for sc in scenarios
            },
        }

    comparisons: dict[str, Any] = {}
    raw_p: dict[str, float] = {}
    for challenger in sorted(by_policy):
        if challenger == reference or reference not in by_policy:
            continue
        b_only = c_only = both_ok = both_fail = paired_total = 0
        mt_ref: list[float] = []
        mt_chal: list[float] = []
        per_scenario: dict[str, Any] = {}
        for (scenario, _rep), pol_map in grid.items():
            if reference in pol_map and challenger in pol_map:
                paired_total += 1
                r_ref, r_chal = pol_map[reference], pol_map[challenger]
                ok_ref, ok_chal = _ok(r_ref), _ok(r_chal)
                entry = per_scenario.setdefault(scenario, {"pairs": 0, "ref_ok": 0, "chal_ok": 0})
                entry["pairs"] += 1
                entry["ref_ok"] += int(ok_ref)
                entry["chal_ok"] += int(ok_chal)
                if ok_ref and not ok_chal:
                    b_only += 1
                elif ok_chal and not ok_ref:
                    c_only += 1
                elif ok_ref and ok_chal:
                    both_ok += 1
                else:
                    both_fail += 1
                if ok_ref and ok_chal and r_ref.get("actual_mttr_seconds") and r_chal.get("actual_mttr_seconds"):
                    mt_ref.append(float(r_ref["actual_mttr_seconds"]))
                    mt_chal.append(float(r_chal["actual_mttr_seconds"]))
        key = f"{challenger}_vs_{reference}"
        p = exact_mcnemar_p(b_only, c_only)
        raw_p[key] = p
        n_ref = paired_total
        ref_ok_total = sum(e["ref_ok"] for e in per_scenario.values())
        chal_ok_total = sum(e["chal_ok"] for e in per_scenario.values())
        comparisons[key] = {
            "paired_runs": paired_total,
            "challenger_only_wins": c_only,
            "reference_only_wins": b_only,
            "success_rate_difference": round(chal_ok_total / n_ref - ref_ok_total / n_ref, 4) if n_ref else None,
            "difference_95_ci_newcombe_paired": list(paired_newcombe_diff_ci(both_ok, b_only, c_only, both_fail)) if n_ref else None,
            "mcnemar_p_value_raw": round(p, 6),
            "per_scenario": per_scenario,
            "wilcoxon_mttr": paired_wilcoxon_mttr(mt_ref, mt_chal),
            "caveat": "Pooled runs are not independent samples of the world: a scenario repeats the same causal situation, so read the per-scenario table first.",
        }
    for key, adj in holm_adjust(raw_p).items():
        comparisons[key]["mcnemar_p_value_holm"] = adj
    return {
        "csv_path": str(csv_path),
        "reference_policy": reference,
        "policy_summary": summary,
        "paired_tests": comparisons,
    }


if __name__ == "__main__":
    default_csv = Path(__file__).resolve().parents[1] / "results" / "benchmark_runs.csv"
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else default_csv
    reference = sys.argv[2] if len(sys.argv) > 2 else "naive_cheapest"
    if not target.exists():
        print(f"Benchmark CSV not found at {target}. Run `make bench` or POST /api/evaluation/run-benchmark-suite first.")
        sys.exit(1)
    import json

    print(json.dumps(analyze_csv(target, reference), indent=2))
