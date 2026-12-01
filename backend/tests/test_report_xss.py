"""XSS regression test of the downloadable run report (Aarsh's review, 30 Nov).

Every text in a run comes from the customer's code or is derived from it (object names, readiness
findings, ticket hints, the Oracle reproduction SQL, compiler messages, test values). Here a
hostile payload is planted in all of them at once, in the committed sample run, and the whole page
(the evidence from migration_report.render_report and the sections from run_report) is parsed:

* no element other than the page's own fixed set, so no <script>, <img>, <svg> or <iframe>;
* no attribute that runs code (on*=, javascript: or data: URLs) and no attribute that was broken
  out of (an unexpected attribute name);
* the payload is present, escaped, so the test really reached each place.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app.contracts import MigrationRun
from app.reporting.run_report import render_run_report

FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"
PAYLOAD = "<script>alert(1)</script>\"'><img src=x onerror=alert(2)><svg onload=alert(3)>"
ESCAPED = "&lt;script&gt;alert(1)&lt;/script&gt;"
#: Every element and attribute the report itself writes.
ALLOWED_TAGS = {"html", "head", "meta", "title", "style", "body", "main", "header", "span", "h1", "h2", "h3", "h4",
                "p", "div", "section", "table", "tr", "th", "td", "a", "code", "pre", "ul", "li", "details",
                "summary", "footer", "article", "b", "br", "ol", "strong", "em", "small", "thead", "tbody"}
ALLOWED_ATTRS = {"lang", "charset", "name", "content", "class", "id", "href", "style", "open"}
FREE_TEXT = {"reason", "detail", "text", "compile_error", "feedback_summary", "rationale", "message", "hint"}


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: set[str] = set()
        self.attrs: list[tuple[str, str, str | None]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.attrs += [(tag, k, v) for k, v in attrs]

    def handle_data(self, data):
        self.text.append(data)


def _plant(value, key=None):
    if isinstance(value, dict):
        return {k: _plant(v, k) for k, v in value.items()}
    if isinstance(value, list):
        if key in ("oracle_sql", "postgres_sql", "incomplete_reasons", "problems", "review_items"):
            return [*(_plant(v) for v in value), PAYLOAD] if key != "incomplete_reasons" else value
        return [_plant(v) for v in value]
    if isinstance(value, str) and key in FREE_TEXT:
        return value + PAYLOAD
    return value


def hostile_run(*, ids: bool = True) -> MigrationRun:
    """The sample run with the payload in every free text (validated as the contract stores it) and,
    with ``ids``, in every object id too. The contract refuses such ids (canonical object_id), so
    they are planted after validation: the report must not rely on that check to stay safe."""
    data = _plant(json.loads(FIXTURE.read_text(encoding="utf-8")))
    data["problems"] = [f"employees is missing {PAYLOAD}"]
    ticket = data["tickets"][0]
    ticket["impact"]["impact_complete"] = False
    ticket["impact"]["incomplete_reasons"] = [f"dynamic SQL {PAYLOAD}"]
    run = MigrationRun.model_validate(data)
    if not ids:
        return run

    def hostile(object_id: str) -> str:
        return object_id + PAYLOAD

    objects = [o.model_copy(update={
        "object_id": hostile(o.object_id), "blocked_by": [hostile(b) for b in o.blocked_by],
        "repair": o.repair.model_copy(update={"object_id": hostile(o.repair.object_id)}) if o.repair else None})
        for o in run.objects]
    tickets = [t.model_copy(update={"object_id": hostile(t.object_id), "blocks": [hostile(b) for b in t.blocks]})
               for t in run.tickets]
    readiness = run.readiness.model_copy(update={
        "findings": [f.model_copy(update={"object_id": hostile(f.object_id), "source_file": f"{f.source_file}{PAYLOAD}"})
                     for f in run.readiness.findings],
        "cannot_proceed": [hostile(i) for i in run.readiness.cannot_proceed]})
    return run.model_copy(update={"objects": objects, "tickets": tickets, "readiness": readiness})


def _check(html: str) -> Page:
    page = Page()
    page.feed(html)
    assert page.tags <= ALLOWED_TAGS, page.tags - ALLOWED_TAGS
    assert "script" not in page.tags and "img" not in page.tags and "svg" not in page.tags
    for tag, name, value in page.attrs:
        assert name in ALLOWED_ATTRS, (tag, name, value)
        assert not name.startswith("on"), (tag, name)
        if name == "href":
            assert value is not None and value.startswith("#"), value
    assert "<script" not in html.lower() and "onerror=" not in html.replace("onerror=alert(2)&gt;", "")
    return page


def test_the_hostile_run_really_carries_the_payload_everywhere():
    run = hostile_run()
    assert all(PAYLOAD in o.object_id for o in run.objects if "." in o.object_id)
    assert any(PAYLOAD in (f.text or "") + f.detail for f in run.readiness.findings)
    assert all(PAYLOAD in h.text for t in run.tickets for h in t.hints)
    assert all(PAYLOAD in t.reproduce.oracle_sql[-1] for t in run.tickets if t.reproduce.oracle_sql)


def test_no_planted_markup_survives_in_the_full_report():
    run = hostile_run()
    descriptions = {t.test_id: f"case {PAYLOAD}" for o in run.objects if o.repair and o.repair.final_validation
                    for t in o.repair.final_validation.tests}
    html = render_run_report(run, descriptions=descriptions)
    page = _check(html)
    shown = "".join(page.text)
    for heading in ("Evidence per object", "Every object", "Readiness", "Repair tickets"):
        assert f"<h2>{heading}</h2>" in html
    assert html.count(ESCAPED) >= 20, html.count(ESCAPED)          # the payload reached the page, escaped
    assert PAYLOAD in shown                                         # and reads as plain text
    for t in run.tickets:                                           # ticket hints and reproduction SQL
        assert all(h.text in shown for h in t.hints)
        if t.reproduce.oracle_sql:
            assert "\n".join(t.reproduce.oracle_sql) in shown
    for f in run.readiness.findings:                                # readiness findings
        assert f.detail in shown
    assert f"dynamic SQL {PAYLOAD}" in shown


def test_no_planted_markup_survives_when_nothing_was_converted():
    run = hostile_run()
    bare = run.model_copy(update={"objects": [o.model_copy(update={"repair": None}) for o in run.objects]})
    html = render_run_report(bare)
    page = _check(html)
    assert "No object was converted" in html and f"employees is missing {PAYLOAD}" in "".join(page.text)


@pytest.mark.parametrize("fmt", ["html", "json"])
def test_the_report_endpoint_serves_the_hostile_run_safely(fmt, api, app_db):
    """Through the API: the stored run (masking applied) as the HTML download, and as JSON with a
    JSON content type (a browser never renders it as a page)."""
    import uuid

    from app.database.models import MigrationRunRecord
    from tests.test_migration_runs import new_project

    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    run = hostile_run(ids=False)      # what can be stored: the contract refuses hostile object ids
    with session() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        row.status, row.result, row.contract_version = "completed", run.model_dump(mode="json"), run.contract_version
        db.commit()
    got = api.get(f"/api/v1/runs/{run_id}/report", params={"format": fmt})
    assert got.status_code == 200
    if fmt == "html":
        assert got.headers["content-type"].startswith("text/html")
        _check(got.text)
        assert ESCAPED in got.text
    else:
        assert got.headers["content-type"].startswith("application/json")     # data: never rendered as a page


from tests.test_migration_runs import api, app_db  # noqa: E402,F401 - fixtures
