"""The README result blocks are generated, never typed: check the generator against a synthetic result set."""
import csv
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from analyze_hard_benchmark import analyze  # noqa: E402
from remediation.hard_suite import csv_fieldnames  # noqa: E402

spec = importlib.util.spec_from_file_location("update_readme", SCRIPTS / "update_readme_from_results.py")
upd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upd)


def _row(block, rep, scenario, policy, ok, first, regime=1, family="clean", two=0, noise=0, attempts=None):
    return {"suite_id": "s", "block": block, "repetition": rep, "scenario": scenario, "scenario_family": family, "regime": regime, "noise": noise,
            "needs_two_actions": two, "policy_mode": policy, "run_id": "r", "attempts": attempts or (1 if first else 2), "success_at_1": int(first),
            "outcome_status": "success" if ok else "failure", "first_action": "a", "diag_ok_first": 1,
            "actual_mttr_seconds": 4.0 if ok else "", "risk_cost": 2.0, "error": ""}


@pytest.fixture()
def analysis(tmp_path):
    rows = []
    for rep in range(1, 7):
        for pol, ok in (("runbook", True), ("oracle", True), ("naive_cheapest", rep % 2 == 0)):
            rows.append(_row("breadth", rep, "cache_unavailable", pol, ok, ok))
        rows.append(_row("breadth", rep, "compound_db_and_cache", "runbook", True, False, family="two_action", two=1, attempts=2))
    for rep in range(1, 9):
        regime = 1 if rep <= 3 else 2
        for pol in ("runbook", "ucb_bandit_discounted", "oracle"):
            ok = pol != "runbook" or regime == 1
            rows.append(_row("drift", rep, "cache_unavailable", pol, ok, ok, regime=regime))
    path = tmp_path / "h.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=csv_fieldnames())
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in csv_fieldnames()})
    return analyze(path, "runbook")


def test_hard_block_contains_every_table_and_only_measured_numbers(analysis):
    text = upd.build_hard(analysis, {"config": {"breadth_reps": 6, "drift_pre_reps": 3, "drift_post_reps": 5, "max_attempts": 2}, "runbook_updates_made": [], "ml_retrain_events": []})
    for needle in ("Breadth block", "By scenario family", "Per scenario", "Live drift block", "Post-drift paired comparison", "`runbook`", "`ucb_bandit_discounted`"):
        assert needle in text, needle
    # post-drift the static runbook never succeeded on the first attempt in this synthetic set: the table must say 0/5
    drift_line = next(line for line in text.splitlines() if line.startswith("| `runbook` | 3/3"))
    assert "0/5" in drift_line and "never" in drift_line


def test_replace_block_only_touches_the_marked_region():
    original = "intro\n<!-- BEGIN:HARD -->\nold\n<!-- END:HARD -->\noutro\n"
    new = upd.replace_block(original, "HARD", "NEW BODY")
    assert new.startswith("intro\n") and new.endswith("\noutro\n") and "old" not in new and "NEW BODY" in new


def test_missing_markers_fail_loudly():
    with pytest.raises(SystemExit):
        upd.replace_block("no markers here", "HARD", "x")


def test_readme_in_the_repository_has_all_three_generated_blocks():
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    for name in ("LEGACY_A", "LEGACY_B", "HARD"):
        assert f"<!-- BEGIN:{name} -->" in readme and f"<!-- END:{name} -->" in readme
