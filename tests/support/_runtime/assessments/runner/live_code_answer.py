"""Public outcome checks for the optional Week 1 live code-answer sample."""

import json

from assessments.harness_lib.code_answer import code_answer_passes
from assessments.harness_lib.result import result_status


def check(context):
    expected = json.loads((context.task_dir / "support/expected.json").read_text())
    return [
        result_status(context, "success", capability="W1.6"),
        code_answer_passes(context, expected, capability="W1.2"),
    ]
