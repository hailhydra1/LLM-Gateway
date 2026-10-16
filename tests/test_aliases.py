import pytest

from app.config import Settings
from app.main import create_app
from app.routing.aliases import Target, parse_aliases


def test_parse_basic_and_whitespace():
    out = parse_aliases(" fast = groq:openai/gpt-oss-20b , smart=gemini:gemini-3.5-flash ,")
    assert out["fast"] == [Target("groq", "openai/gpt-oss-20b")]
    assert out["smart"] == [Target("gemini", "gemini-3.5-flash")]


def test_blank_uses_defaults_and_mock_always_present():
    out = parse_aliases("   ")
    assert {"fast", "smart", "mock"} <= out.keys()
    assert "mock" in parse_aliases("x=groq:m")


def test_custom_alias_replaces_defaults():
    out = parse_aliases("cheap=groq:small")
    assert "fast" not in out and out["cheap"] == [Target("groq", "small")]


def test_fallback_chain_preserves_order():
    out = parse_aliases("fast=groq:a|gemini:b|mock:c")
    assert out["fast"] == [Target("groq", "a"), Target("gemini", "b"), Target("mock", "c")]


def test_defaults_have_cross_provider_fallback():
    out = parse_aliases("")
    assert [t.provider for t in out["fast"]] == ["groq", "gemini"]
    assert [t.provider for t in out["smart"]] == ["gemini", "groq"]


@pytest.mark.parametrize(
    "bad",
    ["fast", "fast=groq", "fast=:model", "=groq:m", "fast=groq:", "fast=groq:a|", "fast=groq:a|b"],
)
def test_malformed_spec_raises(bad):
    with pytest.raises(ValueError, match="MODEL_ALIASES"):
        parse_aliases(bad)


def test_env_var_drives_app_aliases(monkeypatch):
    monkeypatch.setenv("MODEL_ALIASES", "tiny=groq:some/model")
    app = create_app(Settings(), providers={})
    assert app.state.aliases["tiny"] == [Target("groq", "some/model")]


def test_bad_env_fails_app_startup(monkeypatch):
    monkeypatch.setenv("MODEL_ALIASES", "oops")
    with pytest.raises(ValueError):
        create_app(Settings(), providers={})
