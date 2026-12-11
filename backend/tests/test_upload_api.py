"""Uploads through the API: a refused upload saves nothing (QA 7 Dec, #7).

Re-uploading a path replaces that file's content, so an empty script, or a ZIP or batch holding
one, must leave every stored file exactly as it was: no file added, replaced or changed. Needs
PostgreSQL (a throwaway app database, as in test_migration_runs.py); skipped without it.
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
SCHEMA = b"CREATE TABLE departments (id NUMBER PRIMARY KEY);\n"
VIEWS = b"CREATE OR REPLACE VIEW v AS SELECT id FROM departments;\n"


def _with_db(url: str, name: str) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(url, name)


@pytest.fixture(scope="module")
def session():
    try:
        server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for app-db tests not reachable ({type(exc).__name__})")
    name = f"pv_upload_{uuid.uuid4().hex[:8]}"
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
        app.dependency_overrides.clear()


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _upload(api, project: str, *files: tuple[str, bytes]):
    return api.post(f"/api/v1/projects/{project}/files",
                    files=[("files", (name, data, "application/octet-stream")) for name, data in files])


def _stored(api, project: str) -> list[tuple]:
    """Every stored file as (path, size, sha256, uploaded_at): any add, replace or change shows."""
    response = api.get(f"/api/v1/projects/{project}/files")
    assert response.status_code == 200
    return sorted((f["path"], f["size_bytes"], f["sha256"], f["uploaded_at"]) for f in response.json())


@pytest.fixture
def project(api) -> str:
    """A project holding two real scripts."""
    project = api.post("/api/v1/projects", json={"name": f"upload {uuid.uuid4().hex[:6]}"}).json()["id"]
    assert _upload(api, project, ("01_schema.sql", SCHEMA), ("02_views.sql", VIEWS)).status_code == 201
    return project


def test_db_an_empty_reupload_of_a_stored_file_is_refused_and_changes_nothing(api, project):
    before = _stored(api, project)
    response = _upload(api, project, ("01_schema.sql", b""))
    assert response.status_code == 422
    assert response.json()["detail"] == "01_schema.sql is empty: there is nothing to migrate."
    assert _stored(api, project) == before


@pytest.mark.parametrize("data", [b"   \n", b"\xef\xbb\xbf"], ids=["whitespace", "byte-order mark alone"])
def test_db_a_blank_reupload_of_a_stored_file_changes_nothing(api, project, data):
    before = _stored(api, project)
    assert _upload(api, project, ("02_views.sql", data)).status_code == 422
    assert _stored(api, project) == before


def test_db_a_zip_mixing_a_real_replacement_a_new_file_and_an_empty_one_changes_nothing(api, project):
    before = _stored(api, project)
    data = _zip({
        "01_schema.sql": b"CREATE TABLE departments (id NUMBER PRIMARY KEY, name VARCHAR2(30));\n",  # replace
        "03_new.sql": b"CREATE SEQUENCE s;\n",                                                         # add
        "02_views.sql": b"",                                                                           # empty
    })
    response = _upload(api, project, ("batch.zip", data))
    assert response.status_code == 422
    assert "02_views.sql" in response.json()["detail"]
    assert _stored(api, project) == before


def test_db_a_batch_with_a_real_file_and_an_empty_one_changes_nothing(api, project):
    before = _stored(api, project)
    response = _upload(api, project, ("01_schema.sql", b"CREATE TABLE other (id NUMBER);\n"),
                       ("04_empty.sql", b"\n"))
    assert response.status_code == 422
    assert _stored(api, project) == before


def test_db_a_real_reupload_still_replaces_the_content(api, project):
    new = b"CREATE TABLE departments (id NUMBER PRIMARY KEY, name VARCHAR2(30));\n"
    assert _upload(api, project, ("01_schema.sql", new)).status_code == 201
    stored = {path: size for path, size, _, _ in _stored(api, project)}
    assert stored == {"01_schema.sql": len(new), "02_views.sql": len(VIEWS)}
