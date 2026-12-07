"""Analysis of the hard benchmark CSV (results/benchmark_hard.csv).

Reports, per policy and per scenario family: success on the FIRST attempt, success within the allowed attempts,
mean attempts, mean risk-weighted cost and mean MTTR (successful episodes only), with Wilson 95% CIs. The drift block
is split into pre/post drift. Paired exact McNemar tests (Holm-adjusted) compare policies on identical incidents.

Usage: python3 scripts/analyze_hard_benchmark.py results/benchmark_hard.csv [reference_policy]
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_benchmark import exact_mcnemar_p, holm_adjust, paired_newcombe_diff_ci, wilson_ci  # noqa: E402


def load_rows(path: Path) -> list[dict[str, Any]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["repetition"] = int(r["repetition"])
        r["regime"] = int(r["regime"])
        r["attempts"] = int(r["attempts"] or 0)
        r["success_at_1"] = int(r["success_at_1"] or 0)
        r["needs_two_actions"] = int(r["needs_two_actions"] or 0)
        r["ok"] = int(r["outcome_status"] == "success")
        r["risk_cost"] = float(r["risk_cost"] or 0.0)
        r["mttr"] = float(r["actual_mttr_seconds"]) if r["actual_mttr_seconds"] not in ("", None) else None
    return rows


def _summ(items: list[dict[str, Any]], first_attempt_meaningful: bool = True) -> dict[str, Any]:
    n = len(items)
    ok = sum(r["ok"] for r in items)
    first = sum(r["success_at_1"] for r in items)
    mttrs = [r["mttr"] for r in items if r["ok"] and r["mttr"] is not None]
    out = {
        "episodes": n,
        "success_final": ok,
        "success_final_rate": round(ok / n, 4) if n else None,
        "success_final_wilson_95": list(wilson_ci(ok, n)),
        "mean_attempts": round(sum(r["attempts"] for r in items) / n, 3) if n else None,
        "mean_risk_cost": round(sum(r["risk_cost"] for r in items) / n, 3) if n else None,
        "mean_mttr_seconds_successes": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
    }
    if first_attempt_meaningful:
        out["success_first_attempt"] = first
        out["success_first_attempt_rate"] = round(first / n, 4) if n else None
        out["success_first_attempt_wilson_95"] = list(wilson_ci(first, n))
    return out


def _paired(rows: list[dict[str, Any]], a: str, b: str, key: str) -> dict[str, Any] | None:
    by: dict[tuple, dict[str, int]] = defaultdict(dict)
    for r in rows:
        if r["policy_mode"] in (a, b) and r["outcome_status"] != "error":
            by[(r["block"], r["scenario"], r["repetition"])][r["policy_mode"]] = int(r[key])
    pairs = [v for v in by.values() if a in v and b in v]
    if not pairs:
        return None
    both = sum(1 for v in pairs if v[a] and v[b])
    only_a = sum(1 for v in pairs if v[a] and not v[b])
    only_b = sum(1 for v in pairs if v[b] and not v[a])
    neither = sum(1 for v in pairs if not v[a] and not v[b])
    lo, hi = paired_newcombe_diff_ci(both, only_a, only_b, neither)
    return {
        "paired_incidents": len(pairs),
        "reference_only": only_a,
        "challenger_only": only_b,
        "diff_challenger_minus_reference": round((only_b - only_a) / len(pairs), 4),
        "diff_95_ci_newcombe_paired": [lo, hi],
        "mcnemar_p_raw": round(exact_mcnemar_p(only_a, only_b), 6),
    }


def analyze(path: Path, reference: str = "runbook") -> dict[str, Any]:
    rows = [r for r in load_rows(path)]
    errors = sum(1 for r in rows if r["outcome_status"] == "error")
    rows = [r for r in rows if r["outcome_status"] != "error"]
    breadth = [r for r in rows if r["block"] == "breadth"]
    drift = [r for r in rows if r["block"] == "drift"]
    policies_b = sorted({r["policy_mode"] for r in breadth})
    policies_d = sorted({r["policy_mode"] for r in drift})
    report: dict[str, Any] = {
        "csv_path": str(path),
        "reference_policy": reference,
        "excluded_error_episodes": errors,
        "note_first_attempt": "success_first_attempt is not meaningful for two-action scenarios (one action can never suffice); those are excluded from first-attempt rates.",
    }

    # ---- breadth block -----------------------------------------------------------------------------------
    overall: dict[str, Any] = {}
    by_family: dict[str, dict[str, Any]] = defaultdict(dict)
    by_scenario: dict[str, dict[str, Any]] = defaultdict(dict)
    for p in policies_b:
        items = [r for r in breadth if r["policy_mode"] == p]
        single = [r for r in items if not r["needs_two_actions"]]
        overall[p] = {
            "all_scenarios": _summ(items, first_attempt_meaningful=False),
            "single_action_scenarios": _summ(single),
        }
        for fam in sorted({r["scenario_family"] for r in items}):
            fam_items = [r for r in items if r["scenario_family"] == fam]
            by_family[fam][p] = _summ(fam_items, first_attempt_meaningful=fam != "two_action")
        for sc in sorted({r["scenario"] for r in items}):
            sc_items = [r for r in items if r["scenario"] == sc]
            by_scenario[sc][p] = {
                "episodes": len(sc_items),
                "success_first_attempt": sum(r["success_at_1"] for r in sc_items),
                "success_final": sum(r["ok"] for r in sc_items),
            }
    report["breadth"] = {"overall": overall, "by_family": by_family, "by_scenario": by_scenario}

    # diagnosis accuracy under noise (first diagnosis names a component involved in the fault)
    diag: dict[str, dict[str, Any]] = {}
    for p in policies_b:
        for cond, flag in (("clean", 0), ("noisy", 1)):
            items = [r for r in breadth if r["policy_mode"] == p and r["noise"] == flag and r["diag_ok_first"] != ""]
            if items:
                k = sum(int(r["diag_ok_first"]) for r in items)
                diag.setdefault(p, {})[cond] = {"episodes": len(items), "diagnosis_component_ok": k, "rate": round(k / len(items), 4), "wilson_95": list(wilson_ci(k, len(items)))}
    report["breadth"]["diagnosis_component_accuracy"] = diag

    # paired comparisons vs reference (final success, and first attempt on single-action scenarios)
    paired: dict[str, Any] = {}
    raw_p: dict[str, float] = {}
    for p in policies_b:
        if p == reference:
            continue
        res = _paired(breadth, reference, p, "ok")
        if res:
            paired[f"{p}_vs_{reference}_final"] = res
            raw_p[f"{p}_vs_{reference}_final"] = res["mcnemar_p_raw"]
        single_rows = [r for r in breadth if not r["needs_two_actions"]]
        res1 = _paired(single_rows, reference, p, "success_at_1")
        if res1:
            paired[f"{p}_vs_{reference}_first_attempt"] = res1
            raw_p[f"{p}_vs_{reference}_first_attempt"] = res1["mcnemar_p_raw"]
    for k, v in holm_adjust(raw_p).items():
        paired[k]["mcnemar_p_holm"] = v
    report["breadth"]["paired_vs_reference"] = paired

    # ---- drift block ------------------------------------------------------------------------------------------
    if drift:
        pre_n = max((r["repetition"] for r in drift if r["regime"] == 1), default=0)
        d_report: dict[str, Any] = {"pre_drift_reps": pre_n, "post_drift_reps": max((r["repetition"] for r in drift), default=0) - pre_n, "policies": {}}
        for p in policies_d:
            items = sorted([r for r in drift if r["policy_mode"] == p], key=lambda r: r["repetition"])
            pre = [r for r in items if r["regime"] == 1]
            post = [r for r in items if r["regime"] == 2]
            first_ok_post = [r["repetition"] - pre_n for r in post if r["success_at_1"]]
            d_report["policies"][p] = {
                "pre_drift": _summ(pre),
                "post_drift": _summ(post),
                "post_drift_reps_until_first_first_attempt_success": (min(first_ok_post) if first_ok_post else None),
                "post_drift_first_attempt_successes_in_last_10": sum(r["success_at_1"] for r in post[-10:]),
                "post_drift_first_attempt_sequence": "".join(str(r["success_at_1"]) for r in post),
            }
        dp: dict[str, Any] = {}
        raw_d: dict[str, float] = {}
        post_rows = [r for r in drift if r["regime"] == 2]
        d_ref = reference if reference in policies_d else (policies_d[0] if policies_d else reference)
        for p in policies_d:
            if p == d_ref:
                continue
            for key, label in (("success_at_1", "first_attempt"), ("ok", "final")):
                res = _paired(post_rows, d_ref, p, key)
                if res:
                    dp[f"post_drift_{p}_vs_{d_ref}_{label}"] = res
                    raw_d[f"post_drift_{p}_vs_{d_ref}_{label}"] = res["mcnemar_p_raw"]
        for k, v in holm_adjust(raw_d).items():
            dp[k]["mcnemar_p_holm"] = v
        d_report["paired_vs_reference_post_drift"] = dp
        d_report["reference_for_drift_tests"] = d_ref
        report["drift"] = d_report
    return report


if __name__ == "__main__":
    csv_arg = Path(sys.argv[1] if len(sys.argv) > 1 else "results/benchmark_hard.csv")
    ref = sys.argv[2] if len(sys.argv) > 2 else "runbook"
    print(json.dumps(analyze(csv_arg, ref), indent=2))
