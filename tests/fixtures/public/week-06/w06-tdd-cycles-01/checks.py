"""Run the shared public capability probes for this principal task."""

from assessments.harness_lib.layout import weekly_file
import runpy

check = runpy.run_path(str(weekly_file(__file__, "probes.py")))["check"]
