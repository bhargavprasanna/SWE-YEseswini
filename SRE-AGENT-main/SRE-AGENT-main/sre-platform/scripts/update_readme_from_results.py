"""Refresh the generated blocks of README.md from the freshly produced results/*.json files.

Only text between `<!-- BEGIN:NAME -->` and `<!-- END:NAME -->` is replaced (blocks LEGACY_A, LEGACY_B, HARD).
Everything outside the markers is hand-written, result-independent text and is never touched. Every sentence inside
a block is derived from the numbers by a fixed rule, so the README cannot claim something the JSON does not show.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "sre-platform" / "results"
README = ROOT / "README.md"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def fmt_ci(ci):
    if not ci or len(ci) != 2:
        return "-"
    return f"{ci[0] * 100:.1f}-{ci[1] * 100:.1f}%"


def pct(x):
    return "-" if x is None else f"{x * 100:.1f}%"


def kn(k, n):
    return f"{k}/{n}"


# ------------------------------------------------------------------------------------------------ legacy A
def build_legacy_a(an_naive: dict, an_rb: dict, train_resp: dict) -> str:
    ps = an_naive["policy_summary"]
    order = ["oracle", "runbook", "ucb_bandit", "naive_cheapest", "ml_ranker", "random_safe"]
    n_runs = next(iter(ps.values()))["runs"]
    n_scen = len(next(iter(ps.values()))["per_scenario"])
    reps = n_runs // n_scen if n_scen and n_runs % n_scen == 0 else n_runs
    lines = [
        f"#### A. Original benchmark, deterministic arms: {reps} repetitions x {n_scen} scenarios x {len(ps)} policies = {n_runs * len(ps)} runs",
        "Files: `results/benchmark_runs.csv`, `results/analysis_vs_naive.json`, `results/analysis_vs_runbook.json`, `results/train_response.json`.",
        "",
        f"| Policy | Success ({n_runs} runs each) | 95% Wilson CI | Mean MTTR (s) |",
        "| :--- | :-: | :-: | :-: |",
    ]
    for pol in order:
        if pol in ps:
            row = ps[pol]
            mttr = f"{row['mean_mttr_seconds']:.2f}" if row.get("mean_mttr_seconds") is not None else "-"
            lines.append(f"| `{pol}` | {row['successes']} ({row['success_rate'] * 100:.1f}%) | {fmt_ci(row.get('wilson_95_ci'))} | {mttr} |")

    scenarios = sorted(next(iter(ps.values()))["per_scenario"])
    lines += ["", f"**Per scenario (successes / {reps}):**", "", "| Scenario | naive | ML | UCB | runbook |", "| :--- | :-: | :-: | :-: | :-: |"]
    for sc in scenarios:
        label = f"{sc} (held out of ML training)" if sc == "compound_db_latency" else sc
        vals = [str(ps[p]["per_scenario"].get(sc, {}).get("successes", "-")) if p in ps else "-" for p in ("naive_cheapest", "ml_ranker", "ucb_bandit", "runbook")]
        lines.append(f"| {label} | " + " | ".join(vals) + " |")

    mm = train_resp.get("model_metrics", {})
    loso = mm.get("strict_leave_one_scenario_out") or {}
    kf = mm.get("stratified_kfold_out_of_fold") or {}
    lines += ["", "Facts derived from these files:"]
    lines.append(
        f"- ML cross-validation (trained on N={mm.get('sample_count', '?')} labelled outcomes): stratified k-fold accuracy `{kf.get('accuracy')}` / ROC-AUC `{kf.get('roc_auc')}`; "
        f"strict leave-one-scenario-out accuracy `{loso.get('accuracy')}` / ROC-AUC `{loso.get('roc_auc')}`. "
        "k-fold folds contain the same scenarios as the training folds, so it measures fit on SEEN scenarios; leave-one-scenario-out is the transfer test."
    )
    zero = [sc for sc in scenarios if ps.get("naive_cheapest", {}).get("per_scenario", {}).get(sc, {}).get("successes") == 0]
    if zero:
        lines.append(f"- `naive_cheapest` never succeeded on: {', '.join(zero)}.")
    pt = an_rb.get("paired_tests", {})
    for pol in ("ucb_bandit", "ml_ranker"):
        t = pt.get(f"{pol}_vs_runbook")
        if t:
            ci = t["difference_95_ci_newcombe_paired"]
            lines.append(
                f"- `{pol}` minus `runbook` (paired, {t['paired_runs']} incidents): {t['success_rate_difference'] * 100:+.1f} points, 95% CI [{ci[0] * 100:+.1f}, {ci[1] * 100:+.1f}], Holm-adjusted McNemar p = {t.get('mcnemar_p_value_holm')}."
            )
    lines.append("- Pooled p-values overstate the evidence: each scenario is one causal situation repeated with noise, so the effective sample is closer to the number of scenarios than to the number of runs.")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ legacy B
def build_legacy_b(an_llm: dict) -> str:
    ps = an_llm["policy_summary"]
    n_runs = next(iter(ps.values()))["runs"]
    order = ["oracle", "runbook", "ucb_bandit", "llm_selector", "naive_cheapest", "ml_ranker", "random_safe"]
    lines = [
        f"#### B. Live Gemini arm ({n_runs} runs per policy)",
        "Files: `results/benchmark_llm.csv` (includes the exact `llm_model` that answered), `results/analysis_llm.json`.",
        "",
        f"| Policy | Success ({n_runs} runs) | 95% Wilson CI | Mean MTTR (s) |",
        "| :--- | :-: | :-: | :-: |",
    ]
    for pol in order:
        if pol in ps:
            row = ps[pol]
            mttr = f"{row['mean_mttr_seconds']:.2f}" if row.get("mean_mttr_seconds") is not None else "-"
            lines.append(f"| `{pol}` | {row['successes']} / {n_runs} ({row['success_rate'] * 100:.1f}%) | {fmt_ci(row.get('wilson_95_ci'))} | {mttr} |")
    llm, ml = ps.get("llm_selector"), ps.get("ml_ranker")
    lines += ["", "Facts derived from these files:"]
    if llm and ml and llm.get("mean_mttr_seconds") and ml.get("mean_mttr_seconds"):
        lines.append(f"- Mean MTTR of the Gemini policy is {llm['mean_mttr_seconds']:.2f} s against {ml['mean_mttr_seconds']:.2f} s for `ml_ranker`.")
    lines.append("- Gemini only chooses among a few pre-filtered safe tools, so this arm shows safe allow-list selection, not open-ended diagnosis. The sample is small; read the Wilson intervals.")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ hard benchmark
FAMILY_LABEL = {
    "clean": "clean single faults",
    "single_fix_compound": "two symptoms, one fix (original 'held-out')",
    "noisy": "noisy / misleading logs",
    "two_action": "two faults, two actions needed",
    "novel_fix": "novel fault, unseen fix",
}


def build_hard(an: dict, resp: dict | None) -> str:
    b = an["breadth"]
    pols = [p for p in ("oracle", "runbook", "ml_ranker", "ucb_bandit", "naive_cheapest", "random_safe") if p in b["overall"]]
    cfg = (resp or {}).get("config", {})
    lines = [
        "#### Hard benchmark (live drift, two attempts, noisy evidence, two-action faults, novel fix)",
        f"Files: `results/benchmark_hard.csv`, `results/analysis_hard.json`, `results/hard_response.json`. "
        f"Settings: {cfg.get('breadth_reps', '?')} repetitions per scenario in the breadth block; drift block {cfg.get('drift_pre_reps', '?')} repetitions before and "
        f"{cfg.get('drift_post_reps', '?')} after the drift; up to {cfg.get('max_attempts', '?')} attempts per incident; log-drop probability {cfg.get('noise_drop_prob', '?')}, "
        f"decoy probability {cfg.get('noise_decoy_prob', '?')}. Episodes that errored out are excluded: {an.get('excluded_error_episodes', 0)}.",
        "",
        "**Breadth block: all scenarios in one table (an episode is one incident with up to the allowed attempts).**",
        "",
        "| Policy | Success on first attempt (single-action scenarios) | Success within attempts (all scenarios) | Mean attempts | Mean risk cost | Mean MTTR (s) |",
        "| :--- | :-: | :-: | :-: | :-: | :-: |",
    ]
    for p in pols:
        s1 = b["overall"][p]["single_action_scenarios"]
        sa = b["overall"][p]["all_scenarios"]
        mttr = f"{sa['mean_mttr_seconds_successes']:.2f}" if sa.get("mean_mttr_seconds_successes") is not None else "-"
        lines.append(
            f"| `{p}` | {kn(s1['success_first_attempt'], s1['episodes'])} ({pct(s1['success_first_attempt_rate'])}, CI {fmt_ci(s1['success_first_attempt_wilson_95'])}) "
            f"| {kn(sa['success_final'], sa['episodes'])} ({pct(sa['success_final_rate'])}, CI {fmt_ci(sa['success_final_wilson_95'])}) "
            f"| {sa['mean_attempts']} | {sa['mean_risk_cost']} | {mttr} |"
        )

    fams = [f for f in FAMILY_LABEL if f in b["by_family"]]
    lines += ["", "**By scenario family (success within the allowed attempts, successes / episodes):**", "", "| Family | " + " | ".join(f"`{p}`" for p in pols) + " |", "| :--- | " + " | ".join(":-:" for _ in pols) + " |"]
    for fam in fams:
        cells = []
        for p in pols:
            s = b["by_family"][fam].get(p)
            cells.append(kn(s["success_final"], s["episodes"]) if s else "-")
        lines.append(f"| {FAMILY_LABEL[fam]} | " + " | ".join(cells) + " |")

    scs = sorted(b["by_scenario"])
    lines += ["", "**Per scenario: successes within attempts / first-attempt successes (out of the repetitions):**", "", "| Scenario | " + " | ".join(f"`{p}`" for p in pols) + " |", "| :--- | " + " | ".join(":-:" for _ in pols) + " |"]
    for sc in scs:
        cells = []
        for p in pols:
            s = b["by_scenario"][sc].get(p)
            cells.append(f"{s['success_final']} / {s['success_first_attempt']} of {s['episodes']}" if s else "-")
        lines.append(f"| {sc} | " + " | ".join(cells) + " |")

    diag = b.get("diagnosis_component_accuracy", {})
    if diag:
        lines += ["", "**Diagnosis: first diagnosis names a component that is really involved (clean vs noisy logs):**", "", "| Policy | clean | noisy |", "| :--- | :-: | :-: |"]
        for p in pols:
            if p in diag:
                c, n = diag[p].get("clean"), diag[p].get("noisy")
                lines.append(f"| `{p}` | {pct(c['rate']) if c else '-'} ({kn(c['diagnosis_component_ok'], c['episodes']) if c else '-'}) | {pct(n['rate']) if n else '-'} ({kn(n['diagnosis_component_ok'], n['episodes']) if n else '-'}) |")

    pv = b.get("paired_vs_reference", {})
    ref = an.get("reference_policy", "runbook")
    if pv:
        lines += ["", f"**Paired comparison against `{ref}` on identical incidents (challenger minus reference):**", "", "| Comparison | Incidents | Difference | 95% CI (paired Newcombe) | McNemar p (Holm) |", "| :--- | :-: | :-: | :-: | :-: |"]
        for key, t in sorted(pv.items()):
            ci = t["diff_95_ci_newcombe_paired"]
            lines.append(f"| `{key}` | {t['paired_incidents']} | {t['diff_challenger_minus_reference'] * 100:+.1f} pts | [{ci[0] * 100:+.1f}, {ci[1] * 100:+.1f}] | {t.get('mcnemar_p_holm')} |")

    d = an.get("drift")
    if d:
        lines += [
            "",
            f"**Live drift block (scenario `cache_unavailable`, {d['pre_drift_reps']} repetitions before and {d['post_drift_reps']} after `restore_cache_connection` stops working; only `restart_cache_service` still clears it):**",
            "",
            "| Policy | First attempt before drift | First attempt after drift | Success within attempts after drift | Reps until first first-attempt success after drift | First-attempt outcomes after drift (1 = ok) |",
            "| :--- | :-: | :-: | :-: | :-: | :-: |",
        ]
        for p in ("oracle", "runbook", "runbook_escalating", "ml_ranker", "ml_ranker_retrained", "ucb_bandit", "ucb_bandit_discounted", "naive_cheapest", "random_safe"):
            s = d["policies"].get(p)
            if not s:
                continue
            pre, post = s["pre_drift"], s["post_drift"]
            lag = s["post_drift_reps_until_first_first_attempt_success"]
            lines.append(
                f"| `{p}` | {kn(pre['success_first_attempt'], pre['episodes'])} | {kn(post['success_first_attempt'], post['episodes'])} "
                f"| {kn(post['success_final'], post['episodes'])} | {lag if lag is not None else 'never'} | `{s['post_drift_first_attempt_sequence']}` |"
            )
        dp = d.get("paired_vs_reference_post_drift", {})
        if dp:
            dref = d.get("reference_for_drift_tests", ref)
            lines += ["", f"Post-drift paired comparison against `{dref}`:", "", "| Comparison | Incidents | Difference | 95% CI | McNemar p (Holm) |", "| :--- | :-: | :-: | :-: | :-: |"]
            for key, t in sorted(dp.items()):
                ci = t["diff_95_ci_newcombe_paired"]
                lines.append(f"| `{key}` | {t['paired_incidents']} | {t['diff_challenger_minus_reference'] * 100:+.1f} pts | [{ci[0] * 100:+.1f}, {ci[1] * 100:+.1f}] | {t.get('mcnemar_p_holm')} |")
        if resp:
            ups = resp.get("runbook_updates_made") or []
            ev = resp.get("ml_retrain_events") or []
            lines += ["", f"- The escalating runbook rewrote its entry {len(ups)} time(s): {ups if ups else 'never'}.", f"- The periodically retrained ML model was refit {len(ev)} time(s)."]

    lines += [
        "",
        "How to read this block (fixed rules, independent of the numbers):",
        "- Intervals are wide: each scenario has only a handful of repetitions and repetitions of one scenario are not independent samples of the world.",
        "- `oracle` reads the injected fault and is an upper bound, never a deployable policy; a drop in `oracle` would mean the benchmark itself is broken.",
        "- Success on the first attempt is not defined for two-action scenarios (one action can never suffice), so those are excluded from first-attempt columns.",
        "- Credit assignment: UCB and the retrained ML learn from end-to-end verified outcomes, so a correct first fix in a two-fault incident is recorded as a failure.",
        "- Everything still runs on scripted, in-process faults; see Limitations.",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ plumbing
def replace_block(text: str, name: str, body: str) -> str:
    pattern = re.compile(rf"(<!-- BEGIN:{name} -->)(.*?)(<!-- END:{name} -->)", re.S)
    if not pattern.search(text):
        raise SystemExit(f"README.md has no <!-- BEGIN:{name} --> / <!-- END:{name} --> markers")
    return pattern.sub(lambda m: f"{m.group(1)}\n{body}\n{m.group(3)}", text, count=1)


def main():
    rm = README.read_text(encoding="utf-8-sig")
    done = []
    if (RES / "analysis_vs_naive.json").exists() and (RES / "analysis_vs_runbook.json").exists() and (RES / "train_response.json").exists():
        rm = replace_block(rm, "LEGACY_A", build_legacy_a(_load(RES / "analysis_vs_naive.json"), _load(RES / "analysis_vs_runbook.json"), _load(RES / "train_response.json")))
        done.append("LEGACY_A")
    if (RES / "analysis_llm.json").exists():
        rm = replace_block(rm, "LEGACY_B", build_legacy_b(_load(RES / "analysis_llm.json")))
        done.append("LEGACY_B")
    if (RES / "analysis_hard.json").exists():
        resp = _load(RES / "hard_response.json") if (RES / "hard_response.json").exists() else None
        rm = replace_block(rm, "HARD", build_hard(_load(RES / "analysis_hard.json"), resp))
        done.append("HARD")
    README.write_text(rm, encoding="utf-8")
    print(f"Updated README.md blocks: {', '.join(done) if done else 'none (no result files found)'}")


if __name__ == "__main__":
    main()
