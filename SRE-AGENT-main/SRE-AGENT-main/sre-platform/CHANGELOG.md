
## UI: operator incident desk (visual only)
- Operator role gets an "Incident desk": All-clear / needs-your-action banner with a live timer (driven by the existing `active_faults` stream), a 5-step progress tracker that follows the existing pipeline, a "Your shift" panel from `/api/incidents`, and press-and-hold (1 s) approval for R2 fixes.
- Fault injection and suite-run controls are removed (not shown locked) for operators; new login screen and "What users experience" panel documented above.
- No API, scoring, benchmark or evaluation changes.
