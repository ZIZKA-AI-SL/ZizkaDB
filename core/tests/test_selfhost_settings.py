"""Settings documented in .env.example must reach the containers."""

import re
from pathlib import Path

import pytest
import yaml

from services import embedding_config
from services.ai import config as ai_config

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra"

# Documented, but not passed to the containers on purpose.
NOT_PASSED = {
    "EMBEDDING_ENCRYPTION_KEY",  # existing BYOK keys are encrypted with JWT_SECRET
    "API_REWRITE_TARGET",  # dashboard build setting, not used in Docker
    # ZizkaDB Cloud plan limits; self-hosted is always one agent with one key.
    "API_KEY_LIMITS_ENFORCED", "API_KEY_LIMIT_PRO", "API_KEY_LIMIT_TEAM",
    "MAX_AGENTS_PRO", "MAX_AGENTS_TEAM",
}
LOCAL_EMBEDDINGS = {
    "EMBEDDINGS_PROVIDER", "LOCAL_EMBEDDINGS_URL", "LOCAL_EMBEDDINGS_MODEL", "LOCAL_EMBEDDINGS_API_KEY",
}


def _services(name: str) -> dict:
    return yaml.safe_load((INFRA / name).read_text())["services"]


def test_every_documented_setting_is_passed_through():
    documented = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(), re.M))
    compose = "\n".join(p.read_text() for p in INFRA.glob("docker-compose*.yml") if "staging" not in p.name)
    missing = {v for v in documented - NOT_PASSED if not re.search(rf"\b{v}\b", compose)}
    assert not missing


@pytest.mark.parametrize("service", ["api", "embed-worker"])
def test_local_embeddings_reach_the_api_and_the_worker(service):
    svc = _services("docker-compose.yml")[service]
    assert LOCAL_EMBEDDINGS <= set(svc["environment"])
    assert "host.docker.internal:host-gateway" in svc["extra_hosts"]  # needed on Linux


def test_quickstart_compose_passes_privacy_settings():
    env = _services("docker-compose.quickstart.yml")["api"]["environment"]
    assert {"REDACT_KEYS", "REDACT_PATTERNS", "EVENT_RETENTION_DAYS"} <= set(env)


def test_example_env_has_no_fake_ai_keys():
    text = (ROOT / ".env.example").read_text()
    assert re.search(r"^ANTHROPIC_API_KEY=$", text, re.M)
    assert re.search(r"^OPENAI_API_KEY=$", text, re.M)


def test_old_placeholder_keys_count_as_unset(monkeypatch):
    """An infra/.env made from an older .env.example still has them."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-...")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-...")
    assert not ai_config.ai_configured()
    assert embedding_config._resolve_api_key(True, None) is None

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real")
    assert ai_config.anthropic_api_key() == "sk-ant-real"
    assert embedding_config._resolve_api_key(True, None) == "sk-real"
