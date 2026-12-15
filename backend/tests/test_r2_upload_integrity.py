"""R2 (15 Dec): what an upload accepts is what a run can use, and nothing in it is a server error.

Before: uploads accepted paths up to the database column (500 characters) while the run contract
allows 255, so every run of such a project crashed the worker and showed "worker stopped" minutes
later; a UTF-16 script (or any file with a NUL character) crashed the save with a database error; an
encrypted, damaged or oddly compressed ZIP entry was a 500; nothing capped the number of files.
"""

from __future__ import annotations

import io
import struct
import uuid
import zipfile

import pytest

from app.ingestion.upload import MAX_FILES, MAX_PATH_CHARS, MAX_ZIP_ENTRIES, UploadError, extract_files

SQL = b"CREATE TABLE t (x NUMBER);"
LIMIT = 50 * 1_048_576


def _zip(entries: dict[str, bytes], *, encrypted: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    if not encrypted:
        return buf.getvalue()
    data = bytearray(buf.getvalue())     # zipfile clears the "encrypted" bit when writing: set it by hand
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.index(signature)
        flags, = struct.unpack_from("<H", data, at + offset)
        struct.pack_into("<H", data, at + offset, flags | 0x1)
    return bytes(data)


# ------------------------------------------------------------------ paths

def test_a_path_of_the_contracts_length_is_accepted_and_one_longer_is_refused():
    from app.contracts import SourceFile

    ok = "d/" + "x" * (MAX_PATH_CHARS - 6) + ".sql"
    assert len(ok) == MAX_PATH_CHARS
    [file] = extract_files("a.zip", _zip({ok: SQL}), LIMIT)
    SourceFile.of(file.path, file.content)                                  # a run can use it
    with pytest.raises(UploadError, match="longer than 255"):
        extract_files("a.zip", _zip({"d/" + "x" * (MAX_PATH_CHARS - 5) + ".sql": SQL}), LIMIT)


@pytest.mark.parametrize("name", ["a\nb.sql", "a\tb.sql", "a\rb.sql", "dir/a\x1bb.sql", "a\x7fb.sql"])
def test_a_path_with_a_control_character_is_refused(name):
    with pytest.raises(UploadError, match="control character"):
        extract_files("a.zip", _zip({name: SQL}), LIMIT)
    with pytest.raises(UploadError, match="control character"):
        extract_files(name, SQL, LIMIT)


def test_every_accepted_path_is_one_the_run_contract_accepts():
    from app.contracts import SourceFile

    names = ["a.sql", "./b.sql", "dir//c.sql", "dir/sub/d.pkb", "spaces in name.sql", "ünïcode.sql"]
    for file in extract_files("a.zip", _zip({n: SQL for n in names}), LIMIT):
        SourceFile.of(file.path, file.content)


# ------------------------------------------------------------------ content

@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_a_script_saved_as_utf16_or_utf32_with_its_bom_is_read(encoding):
    text = "CREATE TABLE émployés (x NUMBER);"
    bom = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}.get(encoding, b"")
    [file] = extract_files("a.sql", bom + text.encode(encoding), LIMIT)
    assert file.content == text


@pytest.mark.parametrize("data", [b"CREATE TABLE t (x NUMBER);\x00\x00", b"\x00\x01\x02binary", "SELECT 1".encode("utf-16-le")])
def test_a_file_with_nul_characters_is_refused_as_binary(data):
    with pytest.raises(UploadError, match="binary"):
        extract_files("a.sql", data, LIMIT)
    with pytest.raises(UploadError, match="binary"):
        extract_files("a.zip", _zip({"a.sql": data}), LIMIT)


def test_utf8_and_windows_1252_scripts_still_read_as_before():
    assert extract_files("a.sql", "-- café\nSELECT 1".encode("utf-8-sig"), LIMIT)[0].content == "-- café\nSELECT 1"
    assert extract_files("a.sql", "-- café\nSELECT 1".encode("cp1252"), LIMIT)[0].content == "-- café\nSELECT 1"


# ------------------------------------------------------------------ ZIP entries that cannot be read

def test_an_encrypted_entry_is_refused_with_its_name():
    with pytest.raises(UploadError, match="secret.sql in the ZIP cannot be read"):
        extract_files("a.zip", _zip({"secret.sql": SQL}, encrypted=True), LIMIT)


def test_a_damaged_entry_is_refused_with_its_name():
    data = bytearray(_zip({"a.sql": SQL}))
    data[data.index(SQL)] ^= 0xFF                                           # the CRC no longer matches
    with pytest.raises(UploadError, match="a.sql in the ZIP cannot be read"):
        extract_files("a.zip", bytes(data), LIMIT)


def test_an_unsupported_compression_method_is_refused_with_its_name():
    data = bytearray(_zip({"a.sql": SQL}))
    local, central = data.index(b"PK\x03\x04"), data.index(b"PK\x01\x02")
    struct.pack_into("<H", data, local + 8, 99)                            # compression method 99
    struct.pack_into("<H", data, central + 10, 99)
    with pytest.raises(UploadError, match="a.sql in the ZIP cannot be read"):
        extract_files("a.zip", bytes(data), LIMIT)


# ------------------------------------------------------------------ counts

def test_a_zip_with_too_many_entries_is_refused_before_reading_any():
    with pytest.raises(UploadError, match="more than 10,000 entries"):
        extract_files("a.zip", _zip({f"n/{i}.txt": b"" for i in range(MAX_ZIP_ENTRIES + 1)}), LIMIT)


def test_a_zip_with_too_many_scripts_is_refused():
    files = extract_files("a.zip", _zip({f"s/{i}.sql": SQL for i in range(MAX_FILES)}), LIMIT)
    assert len(files) == MAX_FILES
    with pytest.raises(UploadError, match="more than 1,000 SQL files"):
        extract_files("a.zip", _zip({f"s/{i}.sql": SQL for i in range(MAX_FILES + 1)}), LIMIT)


# ------------------------------------------------------------------ through the API and the worker (PostgreSQL)

psycopg = pytest.importorskip("psycopg")

from app.database.models import MigrationRunRecord  # noqa: E402
from app.orchestration import migration_runs  # noqa: E402
from tests.test_migration_runs import api, app_db, fake_engine, new_project  # noqa: E402,F401 - fixtures


def _upload(api, project, *files):
    return api.post(f"/api/v1/projects/{project}/files", files=[("files", f) for f in files])


def test_the_api_answers_422_and_saves_nothing(api):
    project = new_project(api)
    cases = [("u.sql", "SELECT 1".encode("utf-16-le"), "text/plain"),                      # NUL, no BOM
             ("e.zip", _zip({"x.sql": SQL}, encrypted=True), "application/zip"),
             ("l.zip", _zip({"d/" + "x" * 300 + ".sql": SQL}), "application/zip")]
    for case in cases:
        response = _upload(api, project, case)
        assert response.status_code == 422, (case[0], response.status_code, response.text)
    assert api.get(f"/api/v1/projects/{project}/files").json() == []


def test_a_utf16_script_is_saved_as_text(api):
    project = new_project(api)
    response = _upload(api, project, ("w.sql", "CREATE TABLE t (x NUMBER);".encode("utf-16"), "text/plain"))
    assert response.status_code == 201, response.text
    file_id = response.json()[0]["id"]
    assert api.get(f"/api/v1/projects/{project}/files/{file_id}").json()["content"] == "CREATE TABLE t (x NUMBER);"


def test_more_scripts_than_allowed_across_one_upload_are_refused(api):
    project = new_project(api)
    half = MAX_FILES // 2 + 1
    response = _upload(api, project, ("a.zip", _zip({f"a/{i}.sql": SQL for i in range(half)}), "application/zip"),
                       ("b.zip", _zip({f"b/{i}.sql": SQL for i in range(half)}), "application/zip"))
    assert response.status_code == 413 and "more than 1,000" in response.text
    assert api.get(f"/api/v1/projects/{project}/files").json() == []


def test_a_run_whose_stored_input_a_run_cannot_use_fails_at_once_with_the_reason(api, app_db):
    """A path stored before uploads checked it: the run fails now, naming it; the engine never runs."""
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    long_path = "d/" + "x" * 300 + ".sql"
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        run.inputs = [{**run.inputs[0], "path": long_path}]
        db.commit()
    called = []
    status = migration_runs.execute_run(run_id, fake_engine(called), admin_url="postgresql://unused@localhost/x",
                                        pv_env="development")
    assert status == "failed" and called == []
    error = api.get(f"/api/v1/runs/{run_id}").json()["error"]
    assert error.startswith("The input cannot be migrated: 1 file(s) have a name a run cannot use") and "d/xxx" in error


def test_frozen_sources_names_every_unusable_file_without_quoting_its_text():
    sources, why = migration_runs.frozen_sources([{"path": "ok.sql", "content": "SELECT 1"},
                                                  {"path": "a\\b.sql", "content": "password=hunter2abc"},
                                                  {"path": "../up.sql", "content": "x"},
                                                  {"path": "x" * 300 + ".sql", "content": "x"}])
    assert sources == [] and "3 file(s)" in why and "'a\\\\b.sql'" in why and "'../up.sql'" in why
    assert "hunter2abc" not in why
    sources, why = migration_runs.frozen_sources([{"path": "ok.sql", "content": "SELECT 1"}])
    assert why is None and [s.name for s in sources] == ["ok.sql"]


def test_the_entry_count_is_read_before_the_zip_is_opened(monkeypatch):
    """A ZIP declaring too many entries is refused without zipfile parsing its directory."""
    big = _zip({f"{i}": b"" for i in range(MAX_ZIP_ENTRIES + 1)})

    def never(*args, **kwargs):
        raise AssertionError("zipfile.ZipFile was asked to parse the directory")
    monkeypatch.setattr(zipfile, "ZipFile", never)
    with pytest.raises(UploadError, match="more than 10,000 entries"):
        extract_files("a.zip", big, LIMIT)


def test_a_zip64_count_is_refused_and_a_zip_comment_does_not_hide_the_count():
    from app.ingestion.upload import _declared_entries

    small = _zip({"a.sql": SQL})
    assert _declared_entries(small) == 1
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.sql", SQL)
        z.comment = b"PK\x05\x06 looks like a record but is only a comment" + b"x" * 1000
    assert _declared_entries(buf.getvalue()) == 1                            # the real record, not the comment's
    with pytest.raises(UploadError, match="corrupt"):    # Python's zipfile itself is fooled by such a comment:
        extract_files("c.zip", buf.getvalue(), LIMIT)    # refused as corrupt (422), never a server error
    plain = io.BytesIO()
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("a.sql", SQL)
        z.comment = b"an ordinary comment"
    assert _declared_entries(plain.getvalue()) == 1 and len(extract_files("p.zip", plain.getvalue(), LIMIT)) == 1
    forged = bytearray(small)
    at = forged.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", forged, at + 8, 0xFFFF, 0xFFFF)                 # claims ZIP64-many entries
    with pytest.raises(UploadError, match="more than 10,000 entries"):
        extract_files("f.zip", bytes(forged), LIMIT)
    assert _declared_entries(b"not a zip") is None
