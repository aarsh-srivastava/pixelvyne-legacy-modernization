"""One upload may not hold two files with the same path (engineering audit, 10 Dec).

Before: inside one upload, a later file with an already-seen path was saved over the earlier one,
so the earlier file's objects silently disappeared from the project and from every migration run.
Typical causes: a ZIP holding both ``a.sql`` and ``./a.sql`` (or ``dir/a.sql`` and ``dir\\a.sql``),
or the same file chosen twice. Now the upload is refused with 422, naming the paths, and nothing is
saved. Needs PostgreSQL (a throwaway app database, as in test_migration_runs.py); skipped without it.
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
    name = f"pv_dupes_{uuid.uuid4().hex[:8]}"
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


# ------------------------------------------------------------------ refused, nothing saved


@pytest.mark.parametrize("entries, path", [
    ((("a.sql", FIRST), ("./a.sql", SECOND)), "a.sql"),
    ((("dir/a.sql", FIRST), ("dir\\a.sql", SECOND)), "dir/a.sql"),
], ids=["a.sql and ./a.sql", "forward and back slashes"])
def test_db_a_zip_with_two_entries_for_one_path_is_refused(api, project, entries, path):
    response = _upload(api, project, ("batch.zip", _zip(*entries)))
    assert response.status_code == 422
    assert response.json()["detail"] == f"These paths appear more than once in this upload: {path}. Nothing was saved."
    assert _stored(api, project) == {}


def test_db_the_same_file_chosen_twice_is_refused(api, project):
    response = _upload(api, project, ("01_schema.sql", FIRST), ("01_schema.sql", SECOND))
    assert response.status_code == 422
    assert "01_schema.sql" in response.json()["detail"]
    assert _stored(api, project) == {}


def test_db_a_file_and_a_zip_holding_the_same_path_are_refused(api, project):
    response = _upload(api, project, ("01_schema.sql", FIRST), ("more.zip", _zip(("01_schema.sql", SECOND))))
    assert response.status_code == 422
    assert _stored(api, project) == {}


def test_db_a_refused_upload_leaves_stored_files_unchanged(api, project):
    assert _upload(api, project, ("01_schema.sql", FIRST)).status_code == 201
    before = _stored(api, project)
    response = _upload(api, project, ("batch.zip", _zip(("01_schema.sql", SECOND), ("./01_schema.sql", SECOND),
                                                      ("02_new.sql", SECOND))))
    assert response.status_code == 422
    assert _stored(api, project) == before


def test_db_every_repeated_path_is_named_once_in_order(api, project):
    data = _zip(("b.sql", FIRST), ("./b.sql", SECOND), ("a.sql", FIRST), ("./a.sql", SECOND), ("c.sql", FIRST))
    response = _upload(api, project, ("batch.zip", data))
    assert response.json()["detail"] == "These paths appear more than once in this upload: a.sql, b.sql. Nothing was saved."


# ------------------------------------------------------------------ guards: still accepted


def test_db_the_same_name_in_different_folders_is_two_files(api, project):
    response = _upload(api, project, ("batch.zip", _zip(("hr/a.sql", FIRST), ("finance/a.sql", SECOND))))
    assert response.status_code == 201
    assert sorted(_stored(api, project)) == ["finance/a.sql", "hr/a.sql"]


def test_db_names_differing_only_in_case_stay_two_files(api, project):
    # Paths are case-sensitive today (as stored); this pins that behaviour rather than changing it.
    response = _upload(api, project, ("A.sql", FIRST), ("a.sql", SECOND))
    assert response.status_code == 201
    assert sorted(_stored(api, project)) == ["A.sql", "a.sql"]


def test_db_reuploading_a_path_in_a_later_request_still_replaces_it(api, project):
    assert _upload(api, project, ("01_schema.sql", FIRST)).status_code == 201
    response = _upload(api, project, ("01_schema.sql", SECOND))
    assert response.status_code == 201
    assert [f["path"] for f in response.json()] == ["01_schema.sql"]
    assert _stored(api, project) == {"01_schema.sql": (len(SECOND), response.json()[0]["sha256"])}
