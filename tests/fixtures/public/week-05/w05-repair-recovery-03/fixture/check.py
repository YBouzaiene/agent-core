"""Run the project's test suite; any failing or erroring test fails the check."""

import importlib.util
import subprocess
import sys

if importlib.util.find_spec("pytest") is not None:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
else:
    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."]
raise SystemExit(subprocess.run(command, check=False).returncode)
