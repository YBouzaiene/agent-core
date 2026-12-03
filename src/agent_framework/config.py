"""Environment configuration for both command-line interfaces."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ConfigurationError(ValueError):
    """Raised when configuration is incomplete or invalid."""


class AgentConfig(BaseModel):
    """Validated settings shared by chat and run."""

    model_config = ConfigDict(frozen=True)

    provider: Literal["fake", "openai-compatible"] = "fake"
    trace_path: Path = Path("agent_trace.jsonl")
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    fake_script: Path | None = None
    max_retries: int = Field(default=2, ge=0, le=10)
    permission_mode: Literal["prompt", "allow", "deny"] = "prompt"
    max_iterations: int = Field(default=20, ge=1)
    context_budget: int = Field(default=200000, ge=1)
    response_reserve: int = Field(default=1024, ge=0)
    token_budget: int = Field(default=300000, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)


def load_config() -> AgentConfig:
    """Read the environment variables and return a validated configuration."""

    values = {
        "provider": os.getenv("AGENT_LLM_PROVIDER", "fake"),
        "trace_path": os.getenv("AGENT_TRACE_PATH", "agent_trace.jsonl"),
        "model": os.getenv("OPENAI_MODEL"),
        "base_url": os.getenv("OPENAI_BASE_URL"),
        "api_key": os.getenv("OPENAI_API_KEY"),
        "fake_script": os.getenv("AGENT_FAKE_SCRIPT"),
        "max_retries": os.getenv("AGENT_MAX_RETRIES", "2"),
        "permission_mode": os.getenv("AGENT_PERMISSION_MODE", "prompt"),
        "max_iterations": os.getenv("AGENT_MAX_ITERATIONS", "20"),
        "context_budget": os.getenv("AGENT_CONTEXT_BUDGET", "200000"),
        "response_reserve": os.getenv("AGENT_RESPONSE_RESERVE", "1024"),
        "token_budget": os.getenv("AGENT_TOKEN_BUDGET", "300000"),
        "max_output_tokens": os.getenv("AGENT_MAX_OUTPUT_TOKENS") or None,
    }
    try:
        config = AgentConfig.model_validate(values)
    except ValidationError as error:
        fields = ", ".join(str(problem["loc"][0]) for problem in error.errors())
        raise ConfigurationError(f"invalid configuration: {fields}") from error
    _validate_provider(config)
    return config


def _validate_provider(config: AgentConfig) -> None:
    if config.provider == "fake":
        if config.fake_script is None:
            raise ConfigurationError("AGENT_FAKE_SCRIPT is required for the fake provider")
        if not config.fake_script.is_file():
            raise ConfigurationError(f"fake script does not exist: {config.fake_script}")
        return
    missing = [
        name
        for name, value in (
            ("OPENAI_MODEL", config.model),
            ("OPENAI_API_KEY", config.api_key),
        )
        if not value
    ]
    if missing:
        raise ConfigurationError(
            "missing configuration for openai-compatible provider: " + ", ".join(missing)
        )
