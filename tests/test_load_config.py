import pytest

from agent_framework.config import ConfigurationError, load_config

VARIABLES = [
    "AGENT_LLM_PROVIDER",
    "AGENT_FAKE_SCRIPT",
    "AGENT_TRACE_PATH",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENAI_API_KEY",
    "AGENT_MAX_RETRIES",
]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "script.json"
    path.write_text('[{"content": "hi"}]', encoding="utf-8")
    return path


def test_fake_provider_is_the_default_and_uses_defaults(monkeypatch, script):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    config = load_config()
    assert config.provider == "fake"
    assert config.fake_script == script
    assert str(config.trace_path) == "agent_trace.jsonl"
    assert config.max_retries == 2


def test_trace_path_is_configurable(monkeypatch, script, tmp_path):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_TRACE_PATH", str(tmp_path / "t.jsonl"))
    assert load_config().trace_path == tmp_path / "t.jsonl"


def test_fake_provider_requires_a_script():
    with pytest.raises(ConfigurationError, match="AGENT_FAKE_SCRIPT"):
        load_config()


def test_fake_script_must_exist(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(tmp_path / "missing.json"))
    with pytest.raises(ConfigurationError, match="does not exist"):
        load_config()


def test_unknown_provider_is_rejected_and_names_the_field(monkeypatch, script):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "mystery")
    with pytest.raises(ConfigurationError, match="provider"):
        load_config()


@pytest.mark.parametrize("value", ["one", "-1", "11", "", "2.5"])
def test_bad_retry_values_are_rejected(monkeypatch, script, value):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_MAX_RETRIES", value)
    with pytest.raises(ConfigurationError, match="max_retries"):
        load_config()


@pytest.mark.parametrize("value, expected", [("0", 0), ("10", 10), ("5", 5)])
def test_valid_retry_values(monkeypatch, script, value, expected):
    monkeypatch.setenv("AGENT_FAKE_SCRIPT", str(script))
    monkeypatch.setenv("AGENT_MAX_RETRIES", value)
    assert load_config().max_retries == expected


def test_http_provider_needs_model_and_key(monkeypatch):
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "openai-compatible")
    with pytest.raises(ConfigurationError, match="OPENAI_MODEL, OPENAI_API_KEY"):
        load_config()


def test_http_provider_loads_when_complete(monkeypatch):
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("OPENAI_MODEL", "m")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:1/v1")
    config = load_config()
    assert (config.model, config.api_key, config.base_url) == (
        "m",
        "secret-key",
        "http://localhost:1/v1",
    )


def test_error_message_never_contains_the_api_key(monkeypatch):
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("OPENAI_MODEL", "m")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key")
    monkeypatch.setenv("AGENT_MAX_RETRIES", "99")
    with pytest.raises(ConfigurationError) as caught:
        load_config()
    assert "secret-key" not in str(caught.value)
