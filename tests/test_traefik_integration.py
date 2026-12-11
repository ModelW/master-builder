"""
Opt-in integration test for the real Traefik image.

Proves the pinned image starts and that its Docker provider can see containers.
Talks to a live daemon and pulls images, so it is skipped unless explicitly
enabled:

    MB_TRAEFIK_INTEGRATION=1 pytest tests/test_traefik_integration.py
"""

import json
import os
import shutil
import subprocess
import time
import urllib.request

import pytest

from master_builder.ingress import TRAEFIK_IMAGE

pytestmark = pytest.mark.integration

WHOAMI_IMAGE = "traefik/whoami:v1.12.0"
ENABLED = os.environ.get("MB_TRAEFIK_INTEGRATION") == "1"


def _run(command, cwd=None):
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _docker_compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    return _run(["docker", "compose", "version"]).returncode == 0


@pytest.mark.skipif(not ENABLED, reason="set MB_TRAEFIK_INTEGRATION=1 to enable")
@pytest.mark.skipif(
    not _docker_compose_available(), reason="docker compose is not available"
)
def test_pinned_image_connects_to_docker_and_discovers_services(tmp_path):
    project = f"mb-traefik-it-{os.getpid()}"
    compose = f"""---
services:
  traefik:
    image: {TRAEFIK_IMAGE}
    command:
      - "--api.insecure=true"
      - "--providers.docker=true"
      - "--providers.docker.exposedbydefault=false"
      - "--entrypoints.web.address=:80"
    ports:
      - "127.0.0.1::8080"
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock:ro"

  whoami:
    image: {WHOAMI_IMAGE}
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.whoami.rule=Host(`whoami.localhost`)"
      - "traefik.http.services.whoami.loadbalancer.server.port=80"
"""

    compose_file = tmp_path / "docker-compose.yml"
    compose_file.write_text(compose)

    base = ["docker", "compose", "-p", project, "-f", str(compose_file)]

    try:
        up = _run([*base, "up", "-d"])
        assert up.returncode == 0, up.stderr

        port_output = _run([*base, "port", "traefik", "8080"]).stdout.strip()
        assert port_output, "could not determine the Traefik API port"
        port = int(port_output.rsplit(":", 1)[-1])
        api = f"http://127.0.0.1:{port}"

        # Wait for the Docker provider to discover the whoami container.
        deadline = time.monotonic() + 30
        last_error = ""
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"{api}/api/http/routers", timeout=2
                ) as resp:
                    routers = json.load(resp)
                if any("whoami" in router.get("name", "") for router in routers):
                    break
                last_error = f"routers not discovered yet: {routers!r}"
            except OSError as exc:  # API not up yet
                last_error = str(exc)

            time.sleep(1)
        else:
            pytest.fail(f"Traefik never discovered the whoami service: {last_error}")

        with urllib.request.urlopen(f"{api}/api/version", timeout=2) as resp:
            version = json.load(resp)["Version"]

        assert version == TRAEFIK_IMAGE.rsplit(":", 1)[-1].lstrip("v")

        logs = _run([*base, "logs", "--no-color"]).stdout
        assert "client version" not in logs.lower()
        assert "is too old" not in logs.lower()
        assert "provider error" not in logs.lower()
    finally:
        _run([*base, "down", "-v", "--remove-orphans"])
