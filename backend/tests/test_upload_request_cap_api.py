"""MAX_UPLOAD_MB bounds a whole upload request, not just each file (audit of 10 Dec, M2).

Before: the limit applied per file, and every extracted file of the request was kept in memory,
so one request with many large files had no overall cap. Now what is read is capped by what is
left of the budget, and the unpacked total of all files is capped too. A single oversized file
keeps its old message. The tests set the limit to 1 MB. Needs PostgreSQL; skipped without it.
"""

from __future__ import annotations

import io
import os
import uuid
import zipfile

import pytest

psycopg = pytest.importorskip("psycopg")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base  # noqa: E402
from app.database.session import get_db  # noqa: E402

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
FIRST = b"CREATE TABLE departments (id NUMBER PRIMARY KEY);\n"
SECOND = b"CREATE TABLE employees (id NUMBER PRIMARY KEY);\n"


def _with_db(url: str, name: str) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(url, name)


@pytest.fixture(scope="module")
def session():
    try:
        server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for app-db tests not reachable ({type(exc).__name__})")
    name = f"pv_cap_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    engine = create_engine(_with_db(ADMIN_URL, name).replace("postgresql://", "postgresql+psycopg://", 1))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


@pytest.fixture
def api(session):
    from app.main import app

    def get_test_db():
        db = session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = get_test_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def project(api) -> str:
    return api.post("/api/v1/projects", json={"name": f"dupes {uuid.uuid4().hex[:6]}"}).json()["id"]


def _zip(*entries: tuple[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _upload(api, project: str, *files: tuple[str, bytes]):
    return api.post(f"/api/v1/projects/{project}/files",
                    files=[("files", (name, data, "application/octet-stream")) for name, data in files])


def _stored(api, project: str) -> dict[str, tuple[int, str]]:
    return {f["path"]: (f["size_bytes"], f["sha256"]) for f in api.get(f"/api/v1/projects/{project}/files").json()}



MB = 1_048_576


@pytest.fixture(autouse=True)
def one_mb_limit(monkeypatch):
    from app.api import projects

    monkeypatch.setattr(projects.settings, "MAX_UPLOAD_MB", 1)


def _sql(size: int) -> bytes:
    line = b"INSERT INTO t VALUES (1);\n"
    return (line * (size // len(line) + 1))[:size]


def test_db_files_that_together_pass_the_limit_are_refused_and_nothing_is_saved(api, project):
    response = _upload(api, project, ("a.sql", _sql(600_000)), ("b.sql", _sql(600_000)))
    assert response.status_code == 413
    assert response.json()["detail"] == ("This upload is larger than 1 MB in total. "
                                         "Upload the files in smaller batches. Nothing was saved.")
    assert _stored(api, project) == {}


def test_db_zips_that_together_unpack_past_the_limit_are_refused(api, project):
    small_zip_big_content = _zip(("a.sql", _sql(600_000)))
    assert len(small_zip_big_content) < 100_000            # well under the limit as received
    response = _upload(api, project, ("one.zip", small_zip_big_content),
                       ("two.zip", _zip(("b.sql", _sql(600_000)))))
    assert response.status_code == 413
    assert "add up to more than 1 MB once unpacked" in response.json()["detail"]
    assert _stored(api, project) == {}


def test_db_a_refused_request_leaves_stored_files_unchanged(api, project):
    assert _upload(api, project, ("a.sql", FIRST)).status_code == 201
    before = _stored(api, project)
    response = _upload(api, project, ("a.sql", _sql(600_000)), ("b.sql", _sql(600_000)))
    assert response.status_code == 413
    assert _stored(api, project) == before


def test_db_a_single_oversized_file_keeps_its_message(api, project):
    response = _upload(api, project, ("big.sql", _sql(MB + 1)))
    assert response.status_code == 413
    assert response.json()["detail"] == "big.sql is larger than 1 MB"


def test_db_files_under_the_limit_together_are_saved(api, project):
    response = _upload(api, project, ("a.sql", _sql(400_000)), ("b.sql", _sql(400_000)))
    assert response.status_code == 201
    assert sorted(_stored(api, project)) == ["a.sql", "b.sql"]


def test_db_exactly_the_limit_in_total_is_accepted(api, project):
    response = _upload(api, project, ("a.sql", _sql(MB // 2)), ("b.sql", _sql(MB - MB // 2)))
    assert response.status_code == 201
