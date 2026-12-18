"""Tests for the generated Traefik ingress configuration."""

import shutil
import subprocess

import pytest

from master_builder import config as config_module
from master_builder.config import Config, PersistedConfig
from master_builder.errors import ErrorForUser
from master_builder.ingress import (
    TRAEFIK_IMAGE,
    ensure_traefik_compose,
    generate_compose,
)

SCENARIOS = {
    "http": {},
    "https-letsencrypt": {
        "enable_https": True,
        "ssl_contact": "ops@example.com",
    },
    "https-static": {
        "enable_https": True,
        "ssl_key": "/etc/ssl/default.key",
        "ssl_cert": "/etc/ssl/default.crt",
    },
}


@pytest.fixture
def configure(tmp_path):
    """Point the singleton Config at a throwaway MB_HOME."""

    def _configure(**kwargs):
        config = Config(home=tmp_path)
        config.persisted = PersistedConfig(init_done=True, **kwargs)
        config_module._config = config  # noqa: SLF001 - singleton injection
        return config

    yield _configure
    config_module._config = None  # noqa: SLF001 - reset the singleton


@pytest.fixture(params=SCENARIOS, ids=list(SCENARIOS))
def scenario(request, configure):
    name = request.param
    configure(**SCENARIOS[name])
    return name


def test_generated_compose_has_no_unresolved_placeholders(scenario):
    """Every template substitution must have been rendered."""

    unresolved = [line for line in generate_compose().splitlines() if "{" in line]

    assert not unresolved, f"Unresolved placeholders in {scenario}: {unresolved}"


def test_invalid_https_configuration_is_rejected(configure):
    """HTTPS with neither a contact address nor a certificate must not render."""
    configure(enable_https=True)

    with pytest.raises(ErrorForUser, match="Invalid configuration"):
        generate_compose()


def test_ensure_compose_rewrites_an_old_pin(configure):
    """
    Existing installs have the compose file written with the old tag, and any
    ingress command must rewrite it to the current pin. This only covers the
    file: a running container is not replaced by the rewrite.
    """

    config = configure()
    ingress_dir = config.ingress_dir
    ingress_dir.mkdir(parents=True, exist_ok=True)
    compose_file = ingress_dir / "docker-compose.yml"

    compose_file.write_text(generate_compose().replace(TRAEFIK_IMAGE, "traefik:v3.1"))

    ensure_traefik_compose()

    assert compose_file.read_text() == generate_compose()
    assert "traefik:v3.1" not in compose_file.read_text()


def _docker_compose_available() -> bool:
    if shutil.which("docker") is None:
        return False

    result = subprocess.run(
        ["docker", "compose", "version"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


@pytest.mark.parametrize("name", SCENARIOS)
def test_docker_compose_accepts_generated_file(configure, tmp_path, name):
    """Docker Compose must accept every generated variant."""
    if not _docker_compose_available():
        pytest.skip("docker compose is not available")

    configure(**SCENARIOS[name])
    compose_file = tmp_path / f"docker-compose-{name}.yml"
    compose_file.write_text(generate_compose())

    result = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "config", "--quiet"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
