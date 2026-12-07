"""Modular evidence-grounded diagnosis package (`loki`, `analyzer`, `features`, `routes`)."""

from diagnosis.analyzer import call_gemini_diagnosis, evidence_grounded_analyzer, validate_and_sanitize_diagnosis
from diagnosis.features import (
    compute_diagnosis_evaluation_summary,
    execute_diagnosis_pipeline,
    extract_incident_features,
    score_diagnosis_against_ground_truth,
    wilson_95_confidence_interval,
)
from diagnosis.loki import (
    RECENT_LOGS,
    build_enriched_evidence,
    initialize_diagnosis_tables,
    push_log_to_loki,
    query_loki_logs,
    record_app_log,
)
from diagnosis.routes import BatchSimulationRequest, DiagnoseRequest, install_diagnosis_routes
