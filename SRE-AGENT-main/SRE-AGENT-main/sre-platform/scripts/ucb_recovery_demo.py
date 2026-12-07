"""Offline demos (no Docker, no DB):
1. Stale/wrong ML prior recovery (static ML vs UCB1)
2. Non-stationary regime drift (Discounted UCB vs adaptive Runbook & periodically retrained ML)
3. Parameter sensitivity sweep over discount_gamma and baseline update intervals
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from bandit import simulate_regime_drift, simulate_ucb_recovery  # noqa: E402

truth = {"wrong_fix": False, "right_fix": True}
cases = [
    ("correct prior (ML right)", {"wrong_fix": 0.1, "right_fix": 0.9}),
    ("misleading prior (ML wrong)", {"wrong_fix": 0.9, "right_fix": 0.1}),
    ("uninformative prior", {"wrong_fix": 0.5, "right_fix": 0.5}),
]

print("=== 1. Stale/Wrong ML Prior Recovery (30 runs) ===")
print(f"{'case':30s}  {'static ML ok/30':>15s}  {'UCB ok/30':>10s}  {'UCB fails before 1st success':>28s}")
for name, prior in cases:
    r = simulate_ucb_recovery(prior, truth, runs=30)
    print(f"{name:30s}  {r['static_ml_successes']:15d}  {r['ucb_successes']:10d}  {r['ucb_failures_before_first_success']:28d}")

print("\n=== 2. Non-Stationary Regime Drift (Phase 1: 15 runs, Phase 2 Drift: 20 runs) ===")
d = simulate_regime_drift()
print(f"Static Runbook (unmaintained):          {d['static_runbook_successes']:2d}/{d['total_runs']} overall  ( 0/{d['phase2_runs']} after drift)")
print(f"Runbook w/ Escalation (after 5 fails):  {d['runbook_with_escalation_successes']:2d}/{d['total_runs']} overall  ({d['runbook_with_escalation_phase2_successes']:2d}/{d['phase2_runs']} after drift)")
print(f"ML w/ Periodic Retrain (every 8 runs):  {d['ml_periodic_retrain_successes']:2d}/{d['total_runs']} overall  ({d['ml_periodic_retrain_phase2_successes']:2d}/{d['phase2_runs']} after drift)")
print(f"Discounted UCB1 (gamma=0.78):           {d['discounted_ucb_successes']:2d}/{d['total_runs']} overall  ({d['discounted_ucb_phase2_successes']:2d}/{d['phase2_runs']} after drift, switched after {d['ucb_phase2_failures_before_switch']} failure)")
print(f"McNemar p (UCB vs Adaptive Runbook):    {d['mcnemar_ucb_vs_adaptive_runbook_p']}")
print(f"McNemar p (UCB vs Periodic ML):         {d['mcnemar_ucb_vs_periodic_ml_p']}")

print("\n=== 3. Parameter Sensitivity Sweep (Phase 2 Post-Drift Successes / 20) ===")
print(f"{'gamma':>6s}  {'RB(M=3)':>8s}  {'RB(M=5)':>8s}  {'ML(K=6)':>8s}  {'ML(K=8)':>8s}  {'UCB p2/20':>10s}  {'UCB lag':>8s}")
for gamma in (0.70, 0.78, 0.85, 0.92):
    r3 = simulate_regime_drift(discount_gamma=gamma, runbook_update_after_failures=3, ml_retrain_interval=6)
    r5 = simulate_regime_drift(discount_gamma=gamma, runbook_update_after_failures=5, ml_retrain_interval=8)
    print(
        f"{gamma:6.2f}  {r3['runbook_with_escalation_phase2_successes']:8d}  "
        f"{r5['runbook_with_escalation_phase2_successes']:8d}  "
        f"{r3['ml_periodic_retrain_phase2_successes']:8d}  "
        f"{r5['ml_periodic_retrain_phase2_successes']:8d}  "
        f"{r5['discounted_ucb_phase2_successes']:10d}  "
        f"{r5['ucb_phase2_failures_before_switch']:8d}"
    )
print("Note: simulation of selection rules only (not a live Docker benchmark).")
