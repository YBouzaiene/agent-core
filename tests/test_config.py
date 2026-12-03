from pathlib import Path

from agent_framework.config import AgentConfig


def test_config_type_can_be_constructed() -> None:
    config = AgentConfig(provider="fake", trace_path=Path("trace.jsonl"))
    assert config.provider == "fake"
