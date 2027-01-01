"""The report for a whole migration run (plan, Phase 2): the evidence per converted object, then
every object's outcome, the readiness report and the repair tickets.

Aarsh's decision of 30 Nov: migration_report.py stays his and unchanged. This module only *calls*
its ``render_report()`` for the evidence page and adds its own sections after the evidence,
just before the page's footer. That is safe to find: render_report escapes every text it shows,
so the page has exactly one literal ``<footer>`` (checked; anything else is an error, never a
silently wrong page). The page's stylesheet (migration_report._CSS) is reused read-only.

The evidence coverage block (M1, 10 Dec) goes right after the page's header, before the tiles, at
the page's one literal ``</header>`` (the same exactly-once check as the footer).

Every text from the run goes through ``html.escape`` (tests/test_report_xss.py).
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape

from app.contracts.pipeline import COMMIT_UNKNOWN, TRIGGER_NOTE
from app.contracts.statuses import SIGN_OFF
from app.reporting.migration_report import _CSS, NOT_TESTED_REASON, render_report, untested_reason

_SEVERITY_PILL = {"blocker": "bad", "requires_decision": "warn", "review_required": "warn", "warning": "ok"}
_STATUS_PILL = {"passed": "ok", "passed_needs_review": "warn", "needs_human": "warn", "not_converted": "", "error": "bad"}
_STATUS_WORD = {"passed": "passed", "passed_needs_review": "passed, needs sign-off", "needs_human": "needs human",
                "not_converted": "not converted", "error": "error"}


def _short(object_id: str) -> str:
    return object_id.split(".")[-1].split(":")[-1]


def readiness_html(readiness) -> str:
    """The readiness report (G9): what can proceed, and every finding with its file line."""
    rows = "".join(
        f"<tr><td><span class='pill {_SEVERITY_PILL.get(f.severity.value, '')}'>{escape(f.severity.value.replace('_', ' '))}"
        f"</span><div class='muted'>{escape(f.code.value)}</div></td>"
        f"<td><code>{escape(f.source_file or '-')}{':' + str(f.line) if f.line else ''}</code>"
        f"<div>{escape(_short(f.object_id))}</div></td>"
        f"<td>{'<code>' + escape(f.text) + '</code><br>' if f.text else ''}{escape(f.detail)}</td></tr>"
        for f in readiness.findings)
    stops = ", ".join(escape(_short(i)) for i in readiness.cannot_proceed) or "none"
    table = (f"<div class='scroll'><table><tr><th>Severity</th><th>Where</th><th>Finding</th></tr>{rows}</table></div>"
             if rows else "<p class='muted'>No findings: nothing in the code needs a decision before converting.</p>")
    return (f"<section><h2>Readiness</h2><p class='muted'>{len(readiness.can_proceed)} object(s) can proceed to "
            f"conversion (nothing in the code stops them); cannot proceed: {stops}. {_open_gates(readiness)}</p>"
            f"{table}</section>")


#: Findings a person must act on before a result is relied on (every severity that is not a blocker:
#: blockers already stop the object). Validator, 11 Dec: "can proceed" must not read as accepted.
_GATES = {"requires_decision": "decision required", "review_required": "review required", "warning": "warning"}


def _open_gates(readiness) -> str:
    seen: dict[str, str] = {}
    for f in readiness.findings:
        if f.severity.value in _GATES and f.object_id in readiness.can_proceed:
            seen.setdefault(f.object_id, _GATES[f.severity.value])
    if not seen:
        return "No finding needs a person's decision or review."
    named = ", ".join(f"{escape(_short(i))} ({why})" for i, why in seen.items())
    return (f"Proceeding is not acceptance: {len(seen)} of them have findings a person must review or accept "
            f"before their result is relied on: {named}.")


def tickets_html(tickets, sign_offs: int = 0) -> str:
    """One card per repair ticket (G6): where, why, how to reproduce, what it affects."""
    if not tickets:
        said = (f"No tickets, but {sign_offs} object(s) still need a person's sign-off (see every object above)."
                if sign_offs else "No tickets: nothing needs a person.")
        return f"<section><h2>Repair tickets</h2><p class='muted'>{said}</p></section>"
    cards = []
    for t in tickets:
        loc = t.location
        hints = "".join(f"<li>{escape(h.text)}</li>" for h in t.hints)
        repro = "\n".join(t.reproduce.oracle_sql)
        affects = ", ".join(escape(_short(b)) for b in t.blocks) or "nothing else in this run"
        incomplete = ("" if t.impact.impact_complete else
                      f"<div class='banner'>Impact analysis incomplete: {escape('; '.join(t.impact.incomplete_reasons))}</div>")
        cards.append(
            f"<article class='obj'><div class='obj-h'><h3>{escape(_short(t.object_id))}</h3>"
            f"<span class='pill warn'>{escape(t.status.value)}</span></div>"
            f"<p class='muted'><code>{escape(loc.source_file or '-')}{' line ' + str(loc.file_line) if loc.file_line else ''}</code>"
            f"{' · <code>' + escape(loc.text) + '</code>' if loc.text else ''}</p>"
            f"<p>{escape(t.route_reason.reason)}</p>"
            f"<p><b>Blocks:</b> {affects}</p>{incomplete}"
            f"{'<h4>Hints</h4><ul class=review>' + hints + '</ul>' if hints else ''}"
            f"{'<h4>Reproduce on Oracle</h4><pre>' + escape(repro) + '</pre>' if repro else ''}</article>")
    return f"<section><h2>Repair tickets</h2><div style='display:grid;gap:14px'>{''.join(cards)}</div></section>"


def coverage_html(run) -> str:
    """How many deployed objects were tested (M1): run.metrics is the one source of the numbers.
    Objects that were not deployed are not counted; every deployed object without a test is named."""
    deployed, validated = run.metrics.deployed, run.metrics.validated
    untested = [o.object_id for o in run.objects if o.deployed and not o.validated]
    if deployed == 0:
        line = "No converted object was deployed, so no behaviour was compared with Oracle."
    else:
        line = f"{validated} of {deployed} deployed objects were tested (at least one test, final version)."
    names = "".join(f"<li><code>{escape(i)}</code></li>" for i in untested)
    warning = (
        f"<div class='banner'><b>{len(untested)} deployed object(s) were not tested:</b><ul>{names}</ul>"
        "They compiled and were deployed to PostgreSQL, but no test compared their behaviour with Oracle. "
        "Compilation and deployment alone do not establish behavioural equivalence.</div>" if untested else "")
    return f"<section class='coverage'><h2>Evidence coverage</h2><p>{escape(line)}</p>{warning}</section>"


def _commit_unknown(run) -> bool:
    return any(p.startswith(COMMIT_UNKNOWN) for p in run.schema_result.problems)


def evidence_lines(run) -> list[tuple[str, str]]:
    """What this run shows, one line for each kind of evidence, so that none stands in for another (0.11)."""
    schema = run.schema_result
    kinds = {"table": [], "sequence": []}
    for o in schema.objects:
        kinds[o.object_id.split(":")[0]].append(o)
    ready = sum(o.ready for o in schema.objects)
    code = [o for o in run.objects if o.route.value != "schema" and o.type.value != "package"]
    converted = sum(1 for o in code if o.repair and o.repair.final_conversion and o.repair.final_conversion.target_code.strip())
    if schema.mode == "prepared":
        lines = [("Tables and sequences", f"{ready} of {len(schema.objects)} were in the target before the run, as the uploaded DDL "
                                          "defines them. They were not compared with Oracle itself."),
                 ("Rows", "Not compared. The target was prepared before the run, and this run copied nothing. Statements in the "
                          "files that insert or change rows were not converted or run."),
                 ("Next sequence numbers", "Not compared with Oracle.")]
    elif ready < len(schema.objects):
        said = (f"Not known: {COMMIT_UNKNOWN}, so look into the target." if _commit_unknown(run) else
                "Nothing from this run is in the target.")
        lines = [(name, said) for name in ("Tables and sequences", "Rows", "Next sequence numbers")]
    else:
        rows = sum(o.rows_copied or 0 for o in kinds["table"])
        same = {"verified": "The number of rows and the checksum are the same on both databases for every table.",
                "rows_only": "Only the number of rows was compared, not the content."}.get(schema.parity, "They were not compared.")
        known = sum(bool(o.known_differences) for o in schema.objects)
        note = f" {known} have a known difference that needs a sign-off." if known else ""
        lines = [("Tables and sequences", f"{ready} of {len(schema.objects)} created, and equal to Oracle's own dictionary and "
                                          f"the uploaded DDL.{note}"),
                 ("Rows", f"{rows} copied into {len(kinds['table'])} table(s), as the Oracle user of the run sees them. {same} "
                         "Statements in the files that insert or change rows were not converted or run."),
                 ("Next sequence numbers", f"{len(kinds['sequence'])} sequence(s) go on after Oracle's last number. Some numbers "
                                           "may be skipped.")]
    return lines + [
        ("Conversion", f"{converted} of {len(code)} views, routines and triggers have converted code."),
        ("Deployment", f"{run.metrics.deployed} of {len(code)} were accepted by PostgreSQL."),
        ("Tests", f"{run.metrics.validated} of {run.metrics.deployed} deployed objects were tested against Oracle's "
                  f"{'recorded' if run.oracle_answers == 'recorded' else 'live'} answers. The status of each one is below."
         if run.metrics.deployed else "None ran.")]


def evidence_html(run) -> str:
    rows = "".join(f"<tr><th>{escape(name)}</th><td>{escape(text)}</td></tr>" for name, text in evidence_lines(run))
    return (f"<section><h2>What this run shows</h2><p>Each line stands for itself: copied rows do not show that the code works. "
            f"All of it holds for this upload only.</p><div class='scroll'><table>{rows}</table></div></section>")


def _untested(o) -> bool:
    """Deployed, and its final version ran no test (M1): never shown as passed."""
    return o.deployed and not o.validated and o.status.value in ("passed", "passed_needs_review")


def _why(o) -> str:
    if not _untested(o):
        return o.reason or ""
    if (o.reason or "").startswith(SIGN_OFF):      # kept whole, so the trigger is in it
        return untested_reason(o.reason)
    trigger = (o.reason or "").partition(TRIGGER_NOTE)[2]
    return NOT_TESTED_REASON + (f" Without what its trigger does: {trigger}." if trigger else "")


def _status_word(o) -> str:
    if _untested(o):
        return "deployed, not tested"
    if o.status.value == "not_converted" and o.blocked_by:
        return "blocked"
    return _STATUS_WORD.get(o.status.value, o.status.value)


def outcomes_html(run) -> str:
    rows = "".join(
        f"<tr><td class='id'><code>{escape(o.object_id)}</code></td><td>{escape(o.type.value)}</td>"
        f"<td><span class='pill {'warn' if _untested(o) else _STATUS_PILL.get(o.status.value, '')}'>"
        f"{escape(_status_word(o))}</span></td>"
        f"<td>{escape(_why(o))}</td></tr>" for o in run.objects)
    waiting = run.metrics.objects.passed_needs_review
    note = (f"<p>{waiting} of {len(run.objects)} objects passed what could be checked but still need a person's sign-off: for "
            "these, equivalence with Oracle is not established.</p>" if waiting else "")
    return (f"<section><h2>Every object</h2>{note}<div class='scroll'><table><tr><th>Object</th><th>Type</th><th>Status</th>"
            f"<th>Why</th></tr>{rows}</table></div></section>")


def render_run_report(run, *, descriptions: dict[str, str] | None = None, generated_at: datetime | None = None) -> str:
    """The downloadable report for a whole MigrationRun: the evidence per converted object (as
    render_report), then every object's outcome, the readiness report and the repair tickets.
    A run in which nothing was converted still gets a report (its readiness and tickets)."""
    extra = outcomes_html(run) + readiness_html(run.readiness) + tickets_html(run.tickets, run.metrics.objects.passed_needs_review)
    repairs = [o.repair for o in run.objects if o.repair]
    if repairs:
        page = render_report(repairs, descriptions=descriptions, generated_at=generated_at,
                             contract_version=run.contract_version)
        return _insert_before_footer(_insert_after_header(page, evidence_html(run) + coverage_html(run)), extra)
    when = (generated_at or datetime.now(timezone.utc)).strftime("%d %b %Y, %H:%M UTC")
    problems = "".join(f"<li>{escape(p)}</li>" for p in run.problems)
    stopped = ("It is not known whether the tables were migrated. The target may already hold them: look into it before "
               "another run. Nothing was converted:" if _commit_unknown(run) else
               "The tables could not be migrated, so nothing was converted:" if run.status.value == "failed"
               else "The run did not start:")
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>PixelVyne migration report</title><style>{_CSS}</style></head><body><main>"
        f'<header><span class="eyebrow">generated {escape(when)}</span><h1>PixelVyne migration report</h1>'
        f"<p class='muted'>No object was converted in this run.</p></header>"
        f"{f'<div class=banner><b>{stopped}</b><ul>' + problems + '</ul></div>' if problems else ''}"
        f"{evidence_html(run)}{extra}<footer>Contract {escape(run.contract_version)}.</footer></main></body></html>")


def unknown_outcome_html(error: str) -> str:
    """The report of a run whose worker stopped: no result, so nothing is said to have failed or passed."""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>PixelVyne migration report</title><style>{_CSS}</style></head><body><main>"
            f"<header><h1>PixelVyne migration report</h1><p class='muted'>This run has no result.</p></header>"
            f"<div class=banner><b>{escape(error)}</b></div></main></body></html>")


def _insert_after_header(page: str, section: str) -> str:
    """``section`` placed right after a render_report page's header, before its tiles."""
    if page.count("</header>") != 1:
        raise ValueError("render_report's page no longer has exactly one </header>; run_report must be updated")
    at = page.index("</header>") + len("</header>")
    return page[:at] + section + page[at:]


def _insert_before_footer(page: str, sections: str) -> str:
    """``sections`` placed after the evidence, before the footer of a render_report page."""
    if page.count("<footer>") != 1:
        raise ValueError("render_report's page no longer has exactly one <footer>; run_report must be updated")
    at = page.index("<footer>")
    return page[:at] + sections + page[at:]
