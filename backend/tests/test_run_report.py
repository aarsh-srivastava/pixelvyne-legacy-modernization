"""The downloadable report for a whole run: evidence, every object, readiness, tickets."""

from __future__ import annotations

from app.reporting.migration_report import render_run_report
from tests.test_migration_runs import api, app_db  # noqa: F401 - fixtures
from tests.test_migration_runs import sample_run


def test_the_report_has_every_section_and_every_object_ticket_and_finding():
    run = sample_run()
    html = render_run_report(run)
    for heading in ("Evidence per object", "Every object", "Readiness", "Repair tickets"):
        assert f"<h2>{heading}</h2>" in html
    for o in run.objects:
        assert o.object_id in html
    for f in run.readiness.findings:
        assert f.code.value in html
    for t in run.tickets:
        assert t.route_reason.reason.split(":")[0] in html
    assert "passed, needs sign-off" in html


def test_a_run_with_nothing_converted_still_gets_a_report_with_its_problems():
    run = sample_run()
    bare = run.model_copy(update={"objects": [o.model_copy(update={"repair": None}) for o in run.objects],
                                  "problems": ["employees is missing: create it before the run"]})
    html = render_run_report(bare)
    assert "No object was converted" in html and "employees is missing" in html and "<h2>Readiness</h2>" in html


def test_every_text_from_the_run_is_escaped():
    run = sample_run()
    hostile = "<script>alert(1)</script>"
    o = run.objects[0].model_copy(update={"reason": hostile})
    html = render_run_report(run.model_copy(update={"objects": [o, *run.objects[1:]]}))
    assert hostile not in html and "&lt;script&gt;" in html


def test_the_html_download_works_for_a_run_without_conversions(api):
    from app.orchestration import migration_runs
    from tests.test_migration_runs import fake_engine, new_project

    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    got = api.get(f"/api/v1/runs/{run_id}/report", params={"format": "html"})
    assert got.status_code == 200 and "<h2>Repair tickets</h2>" in got.text
