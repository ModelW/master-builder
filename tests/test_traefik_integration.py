"""
Opt-in end-to-end test of the ingress, as it runs on a server.

Drives the real CLI (``init`` then ``deploy``) against a live Docker daemon, so
the Traefik container runs from the compose file that Master Builder generates
and has to discover a deployed project through the Docker provider. A Traefik
image whose Docker client is too old for the daemon (e.g. ``traefik:v3.1``
against Docker 29+) fails here.

It binds port 80 and uses the ``ingress`` compose project and ``traefik``
network, exactly like a server does, so it is skipped unless explicitly
enabled and must not run on a host that already runs a Master Builder ingress:

    MB_TRAEFIK_INTEGRATION=1 pytest -m integration
"""

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

import pytest
from click.testing import CliRunner

from master_builder import config as config_module
from master_builder import deploy as deploy_module
from master_builder.cli import cli
from master_builder.ingress import TRAEFIK_IMAGE

pytestmark = pytest.mark.integration

ENABLED = os.environ.get("MB_TRAEFIK_INTEGRATION") == "1"
PROJECT = "mb-integration-whoami"
WHOAMI_HOST = "whoami.localhost"
TRAEFIK_HOST = "traefik.localhost"

# What a project deploys: plain compose file, on the traefik network, routed
# through labels (same conventions as the README).
PROJECT_COMPOSE = f"""---
services:
  whoami:
    image: traefik/whoami:v1.12.0
    restart: always
    networks:
      - traefik
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.{PROJECT}.rule=Host(`{WHOAMI_HOST}`)"
      - "traefik.http.services.{PROJECT}.loadbalancer.server.port=80"

networks:
  traefik:
    external: true
"""


def _run(command, cwd=None):
    """Run a command for setup/teardown, capturing output and never raising."""

    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _docker_compose_available() -> bool:
    """Whether both the Docker CLI and the Compose plugin can be used."""

    if shutil.which("docker") is None:
        return False
    return _run(["docker", "compose", "version"]).returncode == 0


def _network_exists() -> bool:
    """
    Whether the shared ``traefik`` network exists, so that teardown only
    removes it when the test created it.
    """

    return _run(["docker", "network", "inspect", "traefik"]).returncode == 0


def _get(path: str, host: str) -> tuple[int, str]:
    """GET through the ingress on port 80, the way a browser would."""

    request = urllib.request.Request(
        f"http://127.0.0.1{path}",
        headers={"Host": host},
    )

    try:
        with urllib.request.urlopen(request, timeout=2) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""


@pytest.fixture
def mb_home(tmp_path, monkeypatch):
    """A throwaway MB_HOME, cleaned of every container the test started."""

    home = tmp_path / "mb-home"
    monkeypatch.setenv("MB_HOME", str(home))
    config_module._config = None  # noqa: SLF001 - reset the singleton

    # Deploy ends with `docker system prune -a -f`, which would wipe unrelated
    # images on a developer machine. Everything else runs for real.
    monkeypatch.setattr(deploy_module, "_prune_docker", lambda: None)

    network_existed = _network_exists()

    yield home

    for compose_file in sorted(home.glob("deployments/*/*/docker-compose.yml")):
        _run(["docker", "compose", "down", "-v"], cwd=compose_file.parent)

    if (home / "ingress" / "docker-compose.yml").exists():
        _run(["docker", "compose", "down", "-v"], cwd=home / "ingress")

    if not network_existed:
        _run(["docker", "network", "rm", "traefik"])

    config_module._config = None  # noqa: SLF001 - reset the singleton


@pytest.mark.skipif(not ENABLED, reason="set MB_TRAEFIK_INTEGRATION=1 to enable")
def test_deploy_is_routed_by_the_generated_ingress(mb_home):
    """
    A project deployed through the CLI must be reachable through the ingress
    that Master Builder generates and starts, with the pinned Traefik image.
    """

    # Explicitly enabled (e.g. in CI): a missing Docker must not pass silently.
    assert _docker_compose_available(), "docker compose is not available"

    runner = CliRunner()

    result = runner.invoke(cli, ["init"])
    assert result.exit_code == 0, result.output

    result = runner.invoke(cli, ["deploy", PROJECT], input=PROJECT_COMPOSE)
    assert result.exit_code == 0, result.output

    ingress_compose = (mb_home / "ingress" / "docker-compose.yml").read_text()
    assert f"image: {TRAEFIK_IMAGE}" in ingress_compose

    # Traefik only learns about the project through the Docker provider, so a
    # 200 here proves the provider can talk to this daemon.
    deadline = time.monotonic() + 60
    status, body = 0, ""
    while time.monotonic() < deadline:
        try:
            status, body = _get("/", WHOAMI_HOST)
        except OSError:  # ingress not listening yet
            status, body = 0, ""

        if status == 200:
            break

        time.sleep(1)

    logs = _run(
        ["docker", "compose", "logs", "--no-color", "traefik"],
        cwd=mb_home / "ingress",
    ).stdout

    assert status == 200, f"{WHOAMI_HOST} never got routed (last: {status})\n{logs}"
    assert "Hostname:" in body

    status, body = _get("/api/version", TRAEFIK_HOST)
    assert status == 200, logs
    assert json.loads(body)["Version"] == TRAEFIK_IMAGE.rsplit(":", 1)[-1].lstrip("v")

    lowered = logs.lower()
    assert "is too old" not in lowered, logs
    assert "provider error" not in lowered, logs
