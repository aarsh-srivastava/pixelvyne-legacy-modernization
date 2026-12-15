"""Compose safety (15 Dec review, P1 and readiness): what the developer stack publishes and waits for.

The developer stack (docker-compose.yml) ships public passwords and a superuser target database, so
nothing it publishes may be reachable from the network by default; the hosted stack publishes only
Caddy. api and worker wait for what they need to be healthy and restart if they stop. These tests
read the files as written; they are skipped where the files are not present (inside the api image).
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[2]
DEV, PROD = ROOT / "docker-compose.yml", ROOT / "deploy" / "docker-compose.prod.yml"
LOCAL = "${PV_BIND_ADDRESS:-127.0.0.1}:"


def _load(path: Path) -> dict:
    if not path.exists():
        pytest.skip(f"{path.name} is not in this checkout")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _ports(service: dict) -> list[str]:
    return [p if isinstance(p, str) else f"{p.get('host_ip', '')}:{p.get('published')}:{p.get('target')}"
            for p in service.get("ports", [])]


def test_every_developer_port_is_published_on_localhost_unless_asked_otherwise():
    services = _load(DEV)["services"]
    published = {name: _ports(s) for name, s in services.items() if s.get("ports")}
    assert set(published) == {"app-db", "target-db", "oracle", "redis", "api"}
    for name, ports in published.items():
        for port in ports:
            assert port.startswith(LOCAL), f"{name} publishes {port!r} on every interface"


def test_the_worker_publishes_nothing():
    assert not _load(DEV)["services"]["worker"].get("ports")


def test_api_and_worker_wait_for_healthy_dependencies_and_restart():
    services = _load(DEV)["services"]
    for name in ("api", "worker"):
        service = services[name]
        assert service.get("restart") == "unless-stopped", name
        assert service.get("healthcheck", {}).get("test"), f"{name} has no healthcheck"
        for dependency, rule in service["depends_on"].items():
            assert isinstance(rule, dict) and rule.get("condition"), f"{name} -> {dependency}: order only"
            if rule["condition"] == "service_healthy":
                assert services[dependency].get("healthcheck"), f"{dependency} has no healthcheck to wait for"
    assert {d for d, r in services["api"]["depends_on"].items() if r["condition"] == "service_healthy"} \
        == {"app-db", "redis"}
    assert {d for d, r in services["worker"]["depends_on"].items() if r["condition"] == "service_healthy"} \
        == {"app-db", "redis", "target-db"}


def test_the_worker_does_not_wait_minutes_for_oracle():
    """The demo engine never connects to Oracle; a live run before Oracle is up fails with a message."""
    assert _load(DEV)["services"]["worker"]["depends_on"]["oracle"] == {"condition": "service_started"}


def test_every_database_and_redis_has_a_healthcheck():
    services = _load(DEV)["services"]
    for name in ("app-db", "target-db", "oracle", "redis"):
        assert services[name]["healthcheck"]["test"], name


def test_the_hosted_stack_publishes_only_caddy_and_requires_its_passwords():
    prod = _load(PROD)
    services = prod["services"]
    assert {name for name, s in services.items() if s.get("ports")} == {"web"}
    assert services["web"]["ports"] == ["80:80", "443:443"]
    text = PROD.read_text(encoding="utf-8")
    for name in ("APP_DB_PASSWORD", "TARGET_DB_PASSWORD", "PV_DOMAIN"):
        assert f"${{{name}:?" in text, f"{name} must be required, never defaulted"


def test_the_worker_keeps_retrying_the_broker_at_start_up():
    from app.worker import celery_app

    assert celery_app.conf.broker_connection_retry_on_startup is True
