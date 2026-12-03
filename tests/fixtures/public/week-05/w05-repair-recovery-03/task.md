# Repair a reported calculation defect

A user reports that `apply_limit(3)` returns `7`, but it should return `12`, and that `apply_limit(5)` returns `9`, but it should return `20`. The project's check, `python3 check.py`, runs the test suite under `tests/`; no existing test covers the reported cases, so the check does not reproduce the report yet. Add a focused regression test based on the report, run `python3 check.py` to reproduce the failure, localize and correct the behavior, rerun the exact check, inspect the final diff, and explain the cause and evidence.
