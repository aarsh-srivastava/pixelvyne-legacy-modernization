"""Compose safety (15 Dec review, P1 and readiness): what the developer stack publishes and waits for.

The developer stack (docker-compose.yml) ships public passwords and a superuser target database, so
nothing it publishes may be reachable from the network by default; the hosted stack publishes only
Caddy. api and worker wait for what they need to be healthy and restart if they stop. These tests
read the files as written; they are skipped where the files are not present (inside the api image).
"""

from __future__ import annotations

import re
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


def test_every_developer_host_port_can_be_moved_and_defaults_to_the_usual_one():
    services = _load(DEV)["services"]
    expected = {"app-db": ("PV_APP_DB_PORT", 5432, 5432), "target-db": ("PV_TARGET_DB_PORT", 5433, 5432),
                "oracle": ("PV_ORACLE_PORT", 1521, 1521), "redis": ("PV_REDIS_PORT", 6379, 6379),
                "api": ("PV_API_PORT", 8000, 8000)}
    for name, (variable, default, inside) in expected.items():
        assert _ports(services[name]) == [f"{LOCAL}${{{variable}:-{default}}}:{inside}"], name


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
    """The demo engine never connects to Oracle; live runs are started once Oracle is healthy (README)."""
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


# ------------------------------------------------------------------ explicit migrations

def test_nothing_that_starts_with_either_stack_migrates_the_database():
    """Migrations are an explicit command: a start, a restart or a branch switch never runs one."""
    for path in (DEV, PROD):
        for name, service in _load(path)["services"].items():
            started = f"{service.get('command', '')} {service.get('entrypoint', '')}"
            assert "alembic" not in started, f"{path.name}: {name} migrates on start"
    for dockerfile in (ROOT / "deploy" / "api.Dockerfile", ROOT / "backend" / "Dockerfile"):
        lines = dockerfile.read_text(encoding="utf-8").splitlines()
        assert not [li for li in lines if li.startswith(("CMD", "ENTRYPOINT", "RUN")) and "alembic" in li], dockerfile.name


def test_upgrade_migrates_while_the_api_and_worker_are_stopped():
    """restore.sh migrates a copy while the site runs on: test_restore_scripts.py runs it."""
    for name in ("upgrade.sh",):
        script = ROOT / "deploy" / name
        assert script.exists(), name
        lines = [li for li in script.read_text(encoding="utf-8").splitlines() if not li.lstrip().startswith("#")]
        text = "\n".join(lines)
        stop, migrate = [text.rindex(li) for li in lines if "compose stop" in li][-1], text.index("alembic upgrade head")
        start = max(text.rfind("$compose start api worker"), text.rfind("$compose up -d"))
        assert stop < migrate < start, name


def test_upgrade_waits_for_every_container_so_an_unhealthy_start_is_reported():
    script = (ROOT / "deploy" / "upgrade.sh")
    if not script.exists():
        pytest.skip("upgrade.sh is not in this checkout")
    last = [li for li in script.read_text(encoding="utf-8").splitlines() if li.startswith("$compose up -d")][-1]
    assert "--wait" in last and "||" in last
    services = _load(PROD)["services"]              # without a health check, "up --wait" takes a crashing worker for a good one
    assert "inspect ping" in " ".join(services["worker"].get("healthcheck", {}).get("test", []))


# ------------------------------------------------------------------ stopping a busy worker

def test_a_stopped_worker_gets_the_time_to_finish_its_longest_task():
    """Docker kills a container 10 s after the stop by default. That fails the running run, and leaves
    a task the worker held (put back for a retry) with the dead worker."""
    from app.worker import celery_app

    for path in (DEV, PROD):
        grace = str(_load(path)["services"]["worker"].get("stop_grace_period", "10s"))
        assert grace.endswith("m"), f"{path.name}: {grace}"
        assert int(grace[:-1]) * 60 >= celery_app.conf.task_time_limit + 60, path.name


def test_the_stop_before_a_migration_gives_the_worker_its_time_and_only_the_worker():
    """Docker takes the stop time from the existing container, not from the Compose file: a worker created
    before stop_grace_period was set would still be killed after 10 s. An API container from before
    explicit migrations ignores the stop signal: with the worker's time it would hold everything up."""
    from app.worker import celery_app

    for name in ("deploy/upgrade.sh", "deploy/README.md", "README.md"):
        path = ROOT / name
        if not path.exists():
            pytest.skip(f"{name} is not in this checkout")
        text = path.read_text(encoding="utf-8")
        api = re.search(r"compose\b[^\n`]* stop api\b(?! worker)", text)
        worker = re.search(r"compose\b[^\n`]* stop -t (\d{2,}) worker\b", text)
        assert api and worker and api.start() < worker.start(), name       # the API first: no new runs
        assert int(worker[1]) >= celery_app.conf.task_time_limit + 60, name


def test_a_killed_workers_task_is_delivered_again_before_its_run_is_failed_as_stale():
    """Later than the longest task, so work in progress is not delivered twice as a matter of course (it
    would be harmless: only one delivery claims a run). Redis is swept for such tasks every 100 s."""
    from app.orchestration import fix_runs, migration_runs
    from app.worker import celery_app

    timeout = celery_app.conf.broker_transport_options.get("visibility_timeout", 3600)      # Redis's default
    stale = min(migration_runs.STALE_AFTER, fix_runs.STALE_AFTER).total_seconds()
    assert celery_app.conf.task_time_limit < timeout < stale - 100


# ------------------------------------------------------------------ readiness (audit, 15 Dec)

def test_both_stacks_check_the_api_for_readiness_not_just_liveness():
    for path in (DEV, PROD):
        test = " ".join(_load(path)["services"]["api"]["healthcheck"]["test"])
        assert "/api/v1/health/ready" in test, path.name


def test_health_stays_200_and_ready_is_503_while_a_dependency_is_down(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    class Down:
        tries = 0

        def connect(self):
            self.tries += 1
            raise ConnectionError("app-db went away")

    class Up:
        def ping(self):
            return True

    monkeypatch.setattr(main.redis.Redis, "from_url", staticmethod(lambda *a, **k: Up()))
    client = TestClient(main.app)
    down = Down()
    monkeypatch.setattr(main, "engine", down)
    health, ready = client.get("/api/v1/health"), client.get("/api/v1/health/ready")
    assert health.status_code == 200 and health.json()["status"] == "degraded"
    assert ready.status_code == 503 and ready.json()["checks"]["app_db"] == "error: ConnectionError"
    # one try per answer: during an outage a try can take seconds (Docker Desktop's name lookup)
    assert down.tries == 2

    class Fine:
        def connect(self):
            class Conn:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def execute(self, statement):
                    return None
            return Conn()
    monkeypatch.setattr(main, "engine", Fine())
    monkeypatch.setattr(main.revision, "check", lambda engine: main.revision.Revision("current", "ok"))
    assert client.get("/api/v1/health/ready").status_code == 200
    assert client.get("/api/v1/health").json()["status"] == "ok"
