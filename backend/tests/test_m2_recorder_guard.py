"""M2 acceptance (26 Nov): the recorder runs only on a throwaway Oracle copy (decision 7, the
marker table), and its stability check leaves out the same noise columns the run masks (F12).

No Oracle needed: the connection is a stand-in that answers the marker query.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _oracle_is_a_non_production_copy(monkeypatch):
    """The Oracle scripts refuse without this confirmation (P1); these tests are not about it."""
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")


ROOT = Path(__file__).resolve().parents[2]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"m2guard_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return module


class _Cursor:
    def __init__(self, has_marker: bool, log: list):
        self.has_marker, self.log = has_marker, log

    def execute(self, sql, **binds):
        self.log.append((sql, binds))

    def fetchone(self):
        return (1 if self.has_marker else 0,)


class _Conn:
    def __init__(self, has_marker: bool):
        self.has_marker, self.log, self.closed = has_marker, [], False
        self.call_timeout = 0

    def cursor(self):
        return _Cursor(self.has_marker, self.log)

    def rollback(self):
        pass

    def close(self):
        self.closed = True


class _Stop(Exception):
    pass


def _run(monkeypatch, capsys, has_marker: bool, dsn: str = "localhost:1521/FREEPDB1"):
    import oracledb

    m = _script("record_generic")
    conn = _Conn(has_marker)
    monkeypatch.setattr(oracledb, "connect", lambda **_kw: conn)
    monkeypatch.setenv("ORACLE_DSN", dsn)

    def sampled(*_a, **_kw):
        raise _Stop   # the first step that reads data: reaching it means the guard let the run go on

    monkeypatch.setattr(m.generic, "sample_data", sampled)
    try:
        code = m.main([])
    except _Stop:
        code = "sampling"
    return code, capsys.readouterr().out, conn


def test_the_recorder_refuses_a_schema_without_the_marker_table_and_reads_nothing(monkeypatch, capsys):
    code, out, conn = _run(monkeypatch, capsys, has_marker=False)
    assert code == 2
    assert "REFUSED" in out and "PV_DISPOSABLE_COPY" in out and "Nothing was run" in out
    [(sql, _)] = conn.log                 # one query, on the list of the schema's tables only
    assert sql.startswith("SELECT COUNT(*) FROM user_tables WHERE table_name = :t ")
    assert conn.log[0][1] == {"t": "PV_DISPOSABLE_COPY"}
    assert conn.closed


def test_the_recorder_goes_on_only_when_the_marker_table_is_there(monkeypatch, capsys):
    code, out, _ = _run(monkeypatch, capsys, has_marker=True)
    assert code == "sampling" and "REFUSED" not in out


def test_the_recorder_says_where_it_connected_without_the_user_or_password(monkeypatch, capsys):
    _code, out, _ = _run(monkeypatch, capsys, has_marker=False, dsn="legacy/s3cret@ora.example:1521/PILOT")
    assert "Connected to ora.example:1521/PILOT." in out
    assert "s3cret" not in out and "legacy/" not in out


def test_help_says_never_a_production_database():
    m = _script("record_generic")
    assert "NEVER A PRODUCTION SOURCE DATABASE" in m.__doc__


def test_only_the_seed_script_creates_the_marker_and_its_reset_drops_it():
    seed = _script("seed_oracle")
    rec = _script("record_generic")
    assert seed.MARKER_TABLE.upper() == rec.MARKER_TABLE
    assert seed.MARKER_DDL.startswith(f"CREATE TABLE {seed.MARKER_TABLE} ")
    assert f"DROP TABLE {seed.MARKER_TABLE} PURGE" in seed.DROPS
    scripts = [p for p in (ROOT / "scripts").glob("*.py") if p.name != "seed_oracle.py"]
    assert not [p.name for p in scripts if "create table pv_disposable_copy" in p.read_text(encoding="utf-8").lower()]
    samples = (ROOT / "samples").rglob("*.sql")
    assert not [p.name for p in samples if "pv_disposable_copy" in p.read_text(encoding="utf-8").lower()]


def test_the_stability_check_masks_the_noise_columns_the_run_masks(monkeypatch):
    m = _script("record_generic")
    seen = {}

    def unstable_cases(cases, first, second, masked_columns=None):
        seen["masked"] = masked_columns
        return []

    import app.validation.triage as triage

    monkeypatch.setattr(triage, "unstable_cases", unstable_cases)
    from app.parsers.oracle_parser import parse_sources
    from tests.test_pipeline_engine import SAMPLE

    objects = parse_sources(SAMPLE)
    assert m.refused_cases([], {}, {}, objects) == []
    assert seen["masked"] == m.generic.noise_columns(objects)
    assert seen["masked"], "the sample has sequence- and clock-fed columns"


if __name__ == "__main__":   # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))
