"""C1 (15 Dec): a value stored under a sensitive key name is masked whatever it looks like.

redact() (contracts/readiness.py, unchanged) and the known secret values find credentials by their
shape or their value. A value under a key such as "password" or "api_key" is a credential even when
it has neither, so mask_deep() now hides it by its key, at any depth, keeping the value's shape.
Run and job responses are also masked again on the way out, so a row stored before a rule existed
is never shown as stored.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app.contracts.readiness import REDACTED
from app.security.masking import is_sensitive_key, mask_deep

FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"
PLAIN = "plainvalue123"     # looks like nothing: no shape, not a configured secret


# ------------------------------------------------------------------ which keys

@pytest.mark.parametrize("key", [
    "password", "PASSWORD", "Password", "passwd", "pwd", "passphrase", "db_password", "DB_PASSWORD",
    "oracle_password", "userPassword", "secret", "client_secret", "clientSecret", "secrets",
    "token", "access_token", "accessToken", "refresh_token", "id_token", "auth_token", "api_key", "apiKey",
    "API_KEY", "apikey", "x-api-key", "X-Api-Key", "Authorization", "authorization", "auth", "auth_header",
    "credentials", "credential", "private_key", "privateKey", "access_key", "aws_secret_access_key",
    "secret_key", "signing_key", "encryption_key", "session_key", "cookie", "set-cookie", "bearer",
    "oracle_dsn", "gemini.api_key",
])
def test_a_sensitive_key_is_recognised(key):
    assert is_sensitive_key(key)


@pytest.mark.parametrize("key", [
    # the contract's own names (tests/fixtures/migration_run_sample.json)
    "key", "primary_key", "foreign_keys", "passed", "passed_needs_review", "object_id", "status", "reason",
    # describing a credential, not holding one
    "prompt_tokens", "output_tokens", "max_tokens", "tokens", "token_count", "token_type", "password_policy",
    "secret_name", "api_key_name", "password_expires", "token_ttl", "password_required", "auth_enabled",
    # words that merely contain a sensitive word
    "author", "authority", "keyboard", "tokenizer", "passage", "compass", "secretary", "monkey", "",
])
def test_an_ordinary_key_is_not(key):
    assert not is_sensitive_key(key)


# ------------------------------------------------------------------ what is masked

@pytest.mark.parametrize("key", ["password", "api_key", "token", "secret", "client_secret", "Authorization",
                                 "access_token", "db_password"])
def test_a_plain_value_under_a_sensitive_key_is_masked(key):
    assert mask_deep({key: PLAIN}) == {key: REDACTED}


def test_nested_dicts_lists_and_tuples():
    value = {"run": {"settings": [{"name": "a", "api_key": PLAIN}, {"name": "b", "Token": PLAIN}],
                     "pair": ("x", {"secret": PLAIN})},
             "rows": [[1, {"password": PLAIN}]]}
    assert mask_deep(value) == {
        "run": {"settings": [{"name": "a", "api_key": REDACTED}, {"name": "b", "Token": REDACTED}],
                "pair": ("x", {"secret": REDACTED})},
        "rows": [[1, {"password": REDACTED}]]}


def test_everything_under_a_sensitive_key_is_hidden_with_its_shape_kept():
    """Fail closed: a dict or list under a sensitive key keeps its keys and length; every string goes."""
    value = {"credentials": {"user": "admin", "pass": PLAIN, "hosts": ["a", "b"], "port": 1521, "tls": True}}
    assert mask_deep(value) == {"credentials": {"user": REDACTED, "pass": REDACTED, "hosts": [REDACTED, REDACTED],
                                                "port": 1521, "tls": True}}
    assert mask_deep({"tokens": [PLAIN]}) == {"tokens": [mask_deep(PLAIN)]}           # plural: not sensitive
    assert mask_deep({"token": [PLAIN, PLAIN]}) == {"token": [REDACTED, REDACTED]}


def test_numbers_booleans_none_and_empty_strings_are_kept():
    assert mask_deep({"password": None, "token": 5, "secret": False, "api_key": ""}) == \
        {"password": None, "token": 5, "secret": False, "api_key": ""}


def test_an_already_masked_value_stays_masked():
    once = mask_deep({"password": PLAIN, "note": "password=hunter2abc"})
    assert mask_deep(once) == once == {"password": REDACTED, "note": f"password={REDACTED}"}


def test_ordinary_keys_keep_their_values():
    value = {"prompt_tokens": 120, "token_count": "12", "token_type": "bearer", "primary_key": ["id"],
             "key": "emp_id", "passed": 3, "author": "Tarun", "reason": "All tests pass"}
    assert mask_deep(value) == value


def test_the_committed_sample_run_is_unchanged():
    """No false positive on a real result: the whole sample run (contract 0.8) comes back as it was."""
    run = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert mask_deep(run) == run


def test_text_rules_still_apply_under_ordinary_keys():
    assert mask_deep({"error": "connect postgresql://u:topsecret99@h/db"}) == {"error": f"connect {REDACTED}"}


# ------------------------------------------------------------------ the same names in text

@pytest.mark.parametrize("text, expected", [
    (f"token={PLAIN}", f"token={REDACTED}"),
    (f"failed: secret={PLAIN} retry", f"failed: secret={REDACTED} retry"),
    (f"api_key: {PLAIN}", f"api_key: {REDACTED}"),
    (f"X-Api-Key: {PLAIN}", f"X-Api-Key: {REDACTED}"),
    (f'{{"client_secret": "{PLAIN}", "n": 1}}', f'{{"client_secret": "{REDACTED}", "n": 1}}'),
    (f"access_token='{PLAIN}'&x=1", f"access_token='{REDACTED}'&x=1"),
    (f"Authorization: Bearer {PLAIN}", f"Authorization: Bearer {REDACTED}"),
    (f"Authorization: Basic {PLAIN}", f"Authorization: Basic {REDACTED}"),
    (f"sent with bearer {PLAIN}.abc", f"sent with bearer {REDACTED}"),
    ("GEMINI_API_KEY=AIzaSyA1234567890abcdefghij", f"GEMINI_API_KEY={REDACTED}"),
])
def test_values_given_to_sensitive_names_in_text_are_masked(text, expected):
    from app.security.masking import mask

    assert mask(text) == expected
    assert mask(mask(text)) == expected


@pytest.mark.parametrize("text", [
    "status=ok", "key=emp_id", "token_count=5", "prompt_tokens: 12", "max_tokens=1024",
    "v_token := 5;",                        # PL/SQL assignment
    "IF p_token == 'x' THEN",               # a comparison
    "the token was refused",                # no value given
    "secret santa", "passed: 3, failed: 0",
    f"Bearer {REDACTED}",                   # already masked
])
def test_ordinary_text_is_unchanged(text):
    from app.security.masking import mask

    assert mask(text) == text


# ------------------------------------------------------------------ Authorization, whatever its scheme

@pytest.mark.parametrize("text, expected", [
    ("Authorization: OAuth abcdefghijklmnop", f"Authorization: OAuth {REDACTED}"),
    ("Authorization: Negotiate YIIBhwYGKwYBBQUCoIIBezCCAXeg", f"Authorization: Negotiate {REDACTED}"),
    ("Authorization: NTLM TlRMTVNTUAABAAAAB4IIog==", f"Authorization: NTLM {REDACTED}"),
    ('Authorization: Digest username="u", realm="r", nonce="dcd98b", response="6629fae4"',
     f"Authorization: Digest {REDACTED}"),
    ("Authorization: AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261215, Signature=fe5f80f7",
     f"Authorization: AWS4-HMAC-SHA256 {REDACTED}"),
    ("Proxy-Authorization: Basic dXNlcjpwYXNz", f"Proxy-Authorization: Basic {REDACTED}"),
    ("authorization=OAuth abc", f"authorization=OAuth {REDACTED}"),
    ("auth_header: Custom xyz", f"auth_header: Custom {REDACTED}"),
    ("Authorization: rawtoken123", f"Authorization: {REDACTED}"),           # no scheme: all of it
    ("Authorization: OAuth", f"Authorization: {REDACTED}"),                 # one word: it may be the credential
    ('{"Authorization": "OAuth abc def", "n": 1}', f'{{"Authorization": "OAuth {REDACTED}", "n": 1}}'),
    ("headers={'Authorization: NTLM abc', 'x'}", f"headers={{'Authorization: NTLM {REDACTED}', 'x'}}"),
    ("Authorization: OAuth abc\nstatus=401", f"Authorization: OAuth {REDACTED}\nstatus=401"),  # ends at the line
])
def test_an_authorization_value_keeps_its_scheme_and_loses_its_credential(text, expected):
    from app.security.masking import mask

    assert mask(text) == expected
    assert mask(mask(text)) == expected


def test_nothing_of_a_multi_part_credential_is_left():
    from app.security.masking import mask

    shown = mask('Authorization: Digest username="alice", realm="r", nonce="dcd98b7102dd", response="6629fae49393"')
    for part in ("alice", "dcd98b7102dd", "6629fae49393"):
        assert part not in shown


# ------------------------------------------------------------------ Bearer, however short

@pytest.mark.parametrize("text, expected", [
    ("Bearer x", f"Bearer {REDACTED}"),
    ("Bearer abc", f"Bearer {REDACTED}"),
    ("Bearer short", f"Bearer {REDACTED}"),
    ("BEARER a1", f"BEARER {REDACTED}"),
    ("sent with Bearer abc.", f"sent with Bearer {REDACTED}"),
    ("bearer a1b2", f"bearer {REDACTED}"),                 # lower case: masked when it looks like a token
    ("bearer xY", f"bearer {REDACTED}"),
    ("bearer abc.def", f"bearer {REDACTED}"),
    ("bearer abcdefgh", f"bearer {REDACTED}"),
])
def test_a_short_bearer_credential_is_masked(text, expected):
    from app.security.masking import mask

    assert mask(text) == expected
    assert mask(mask(text)) == expected


@pytest.mark.parametrize("text", [
    "the bearer of bad news", "Bearer token missing", "Bearer token required", "a bearer bond",
    "bearer short", "the bearer is null", "Bearer null", "no bearer header",
])
def test_bearer_as_an_ordinary_word_is_left_alone(text):
    from app.security.masking import mask

    assert mask(text) == text


# ------------------------------------------------------------------ the platform's paths (PostgreSQL)

psycopg = pytest.importorskip("psycopg")

from app.database.models import Job, MigrationRunRecord  # noqa: E402
from app.orchestration import job_tracking, migration_runs  # noqa: E402
from tests.test_migration_runs import api, app_db, new_project  # noqa: E402,F401 - pytest fixtures

STORED = {"summary": {"passed": 1}, "objects": [{"object_id": "function:legacy.f", "reason": "ok",
                                                 "evidence": {"connection": {"password": PLAIN, "api_key": PLAIN},
                                                              "headers": {"Authorization": f"Bearer {PLAIN}"}}}],
          "client_secret": PLAIN}


def _stored_run(api, app_db, *, result=STORED, error=f"failed: token={PLAIN}"):
    """A completed run and its job written straight to the database, as an older version may have
    left them: nothing masked on the way in."""
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    started = api.post(f"/api/v1/projects/{project}/runs").json()
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(started["run_id"]))
        run.status, run.result, run.error = "completed", result, error
        job = db.get(Job, run.job_id)
        job.status, job.result, job.error = "succeeded", {"objects": 1, "api_key": PLAIN}, f"note: secret={PLAIN}"
        job.stage = f"done password={PLAIN}"
        db.commit()
    return started


def _no_plain(text: str) -> None:
    assert PLAIN not in text, text


def test_run_responses_mask_values_under_sensitive_keys(api, app_db):
    started = _stored_run(api, app_db)
    run_id, project = started["run_id"], api.get(f"/api/v1/runs/{started['run_id']}").json()["project_id"]
    detail = api.get(f"/api/v1/runs/{run_id}")
    _no_plain(detail.text)
    result = detail.json()["result"]
    assert result["objects"][0]["evidence"]["connection"] == {"password": REDACTED, "api_key": REDACTED}
    assert result["client_secret"] == REDACTED and result["summary"] == {"passed": 1}   # shape and counts kept
    _no_plain(api.get(f"/api/v1/projects/{project}/runs").text)
    report = api.get(f"/api/v1/runs/{run_id}/report?format=json")
    assert report.status_code == 200
    _no_plain(report.text)
    assert json.loads(report.text)["client_secret"] == REDACTED


def test_the_html_report_is_built_from_the_masked_result(api, app_db, monkeypatch):
    seen = []
    monkeypatch.setattr(migration_runs, "report_html", lambda result: seen.append(result) or "<html></html>")
    started = _stored_run(api, app_db)
    assert api.get(f"/api/v1/runs/{started['run_id']}/report").status_code == 200
    _no_plain(json.dumps(seen))
    assert seen[0]["client_secret"] == REDACTED


def test_job_responses_mask_values_under_sensitive_keys(api, app_db):
    started = _stored_run(api, app_db)
    job = api.get(f"/api/v1/jobs/{started['job_id']}")
    _no_plain(job.text)
    assert job.json()["result"] == {"objects": 1, "api_key": REDACTED}
    _no_plain(api.get("/api/v1/jobs").text)
    _no_plain(api.get(f"/api/v1/jobs?project_id={job.json()['project_id']}").text)
    _no_plain(api.get(f"/api/v1/runs/{started['run_id']}").text)      # the run's stage comes from its job


def test_reading_never_changes_the_stored_rows(api, app_db):
    session, _ = app_db
    started = _stored_run(api, app_db)
    api.get(f"/api/v1/runs/{started['run_id']}")
    api.get(f"/api/v1/jobs/{started['job_id']}")
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(started["run_id"]))
        assert run.result == STORED and db.get(Job, run.job_id).result["api_key"] == PLAIN


def test_values_under_sensitive_keys_are_masked_when_stored(api, app_db):
    """The write paths: the run's result (_finish) and its job (update_job)."""
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    started = api.post(f"/api/v1/projects/{project}/runs").json()
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(started["run_id"]))
        assert migration_runs._finish(db, run, [MigrationRunRecord.status == "queued"], status="completed",
                                      result=STORED, contract_version="0.8")
    job_tracking.update_job(started["job_id"], result={"nested": [{"access_token": PLAIN}]})
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(started["run_id"]))
        _no_plain(json.dumps(run.result))
        assert run.result["objects"][0]["evidence"]["headers"] == {"Authorization": REDACTED}
        assert db.get(Job, run.job_id).result == {"nested": [{"access_token": REDACTED}]}


# ------------------------------------------------------------------ escaped and unclosed quotes (review, 15 Dec)

@pytest.mark.parametrize("text, expected", [
    # JSON: the Digest parameters' quotes are escaped inside the value's own quotes
    (r'{"Authorization": "Digest username=\"alice\", realm=\"r\", nonce=\"dcd98b7102dd\", response=\"6629fae49393\""}',
     f'{{"Authorization": "Digest {REDACTED}"}}'),
    # the same with single quotes
    (r"{'Authorization': 'Digest username=\'alice\', response=\'6629fae49393\''}",
     f"{{'Authorization': 'Digest {REDACTED}'}}"),
    # one quoted string holding the header line
    (r"h = 'Authorization: Digest username=\'alice\', response=\'6629fae49393\''",
     f"h = 'Authorization: Digest {REDACTED}'"),
    # the other kind of quote inside a quoted value
    ('''{"Authorization": "Digest realm='r', response='6629fae49393'"}''', f'{{"Authorization": "Digest {REDACTED}"}}'),
    # an escaped backslash right before the closing quote: the value ends there
    (r'{"Authorization": "OAuth tok\\", "n": 1}', f'{{"Authorization": "OAuth {REDACTED}", "n": 1}}'),
    # cut short: the quote never closes, so the rest of the line is the value
    (r'{"Authorization": "Digest username=\"alice\", response=\"6629fae4', f'{{"Authorization": "Digest {REDACTED}'),
    # the same rules for other sensitive names
    (r'{"client_secret": "ab\"cd\"ef6629", "n": 1}', f'{{"client_secret": "{REDACTED}", "n": 1}}'),
    (r"{'api_key': 'ab\'cd\'ef6629', 'n': 1}", f"{{'api_key': '{REDACTED}', 'n': 1}}"),
    ('{"client_secret": "abc12345 cut sho', f'{{"client_secret": "{REDACTED}'),
])
def test_escaped_and_unclosed_quotes_never_leave_part_of_a_credential(text, expected):
    from app.security.masking import mask

    shown = mask(text)
    assert shown == expected
    assert mask(shown) == shown
    for part in ("alice", "dcd98b7102dd", "6629fae4", "6629", "ab\\", "abc12345"):
        assert part not in shown, part


def test_an_empty_quoted_value_is_left_as_it_is():
    from app.security.masking import mask

    assert mask('x "token": "", y') == 'x "token": "", y'


# ------------------------------------------------------------------ code is never rewritten (review of #40, 15 Dec)

CODE = ("CREATE OR REPLACE FUNCTION check_token(p_token text) RETURNS boolean AS $$\n"
        "BEGIN\n"
        "  UPDATE sessions SET token = p_token, api_key = :new_key, session_key = l_key WHERE secret = v_secret;\n"
        "  RETURN EXISTS (SELECT 1 FROM users u WHERE u.token = p_token AND u.auth = NULL);\n"
        "END; $$ LANGUAGE plpgsql;")


@pytest.mark.parametrize("key", ["code", "source_code", "target_code", "oracle_sql", "postgres_sql", "shown_code"])
def test_code_fields_keep_their_identifiers_and_binds(key):
    assert mask_deep({key: CODE}) == {key: CODE}
    assert mask_deep({"attempts": [{key: [CODE]}]}) == {"attempts": [{key: [CODE]}]}


def test_code_fields_still_lose_credentials_found_by_shape_or_value():
    from app.security.masking import mask_code, secrets_in_use

    code = "CREATE USER app IDENTIFIED BY s3cretpw;\n-- postgresql://u:topsecret99@h/db\nSELECT 'RunPw_99821';"
    with secrets_in_use("postgresql://x:RunPw_99821@h/db"):
        shown = mask_deep({"target_code": code})["target_code"]
        assert shown == mask_code(code)
    for part in ("s3cretpw", "topsecret99", "RunPw_99821"):
        assert part not in shown


def test_a_message_quoting_code_keeps_sql_names_and_binds():
    from app.security.masking import mask

    message = 'ERROR: syntax error at or near "WHERE"\nLINE 3: UPDATE sessions SET token = p_token, api_key = :new_key'
    assert mask(message) == message


@pytest.mark.parametrize("text, expected", [
    ("token = abc123", f"token = {REDACTED}"),                     # spaced, but no '_' or '.': a value
    ("token=p_token", f"token={REDACTED}"),                        # not spaced: key=value, a value
    ("token = 'abc'", f"token = '{REDACTED}'"),                    # a literal
    ("token = sk_live_51HxYz9AbCdEf", f"token = {REDACTED}"),      # too many digits for a SQL name
    ("api_key: v_key", f"api_key: {REDACTED}"),                    # ':' is never SQL comparison
])
def test_values_that_only_look_like_sql_are_still_masked(text, expected):
    from app.security.masking import mask

    assert mask(text) == expected


def test_a_fix_checks_shown_code_is_masked_as_code():
    from app.security.masking import mask_code

    assert mask_code(CODE) == CODE
    assert mask_code("ALTER USER x IDENTIFIED BY hunter2abc") == f"ALTER USER x IDENTIFIED BY {REDACTED}"


# ------------------------------------------------------------------ verification before C2 (15 Dec)

@pytest.mark.parametrize("text, expected", [
    # a value that only starts or ends with the marker is the rest of a secret: masked whole
    (f"token={REDACTED}secretTail", f"token={REDACTED}"),
    (f"token=x{REDACTED}", f"token={REDACTED}"),
    (f"api_key: '{REDACTED}more'", f"api_key: '{REDACTED}'"),
    (f'{{"client_secret": "{REDACTED}more", "n": 1}}', f'{{"client_secret": "{REDACTED}", "n": 1}}'),
    (f"Authorization: Bearer {REDACTED}leftover99", f"Authorization: Bearer {REDACTED}"),
    (f"Authorization: Bearer {REDACTED} leftover99", f"Authorization: Bearer {REDACTED}"),
    (f"Bearer {REDACTED}abc123", f"Bearer {REDACTED}"),
    (f"password=Bearer {REDACTED}tail", f"password={REDACTED} {REDACTED}"),   # redact() took "Bearer" as the value
    # exactly masked values stay as they are
    (f"token={REDACTED}", f"token={REDACTED}"), (f"Bearer {REDACTED}", f"Bearer {REDACTED}"),
    (f"token: Bearer {REDACTED}", f"token: Bearer {REDACTED}"), (f"done: {REDACTED}.", f"done: {REDACTED}."),
    (f"value {REDACTED}, next", f"value {REDACTED}, next"),
    # a name never takes its value from the next line
    ("bearer=bearer\n:tail", "bearer=bearer\n:tail"),
])
def test_a_value_counts_as_masked_only_when_it_is_exactly_the_marker(text, expected):
    from app.security.masking import mask

    assert mask(text) == expected
    assert mask(expected) == expected


def test_a_fragment_cut_out_of_a_known_secret_leaves_no_tail():
    from app.security.masking import mask, secrets_in_use

    with secrets_in_use("postgresql://u:RunOnlySecret42@h/db"):
        shown = mask("connect failed for RunOnlySec... (password RunOnlySecret42xyz)")
    assert "Secret42" not in shown and "xyz" not in shown and "RunOnlySec" not in shown


def _fuzz_corpus(seed: int, size: int) -> list[str]:
    import itertools
    import random

    names = ["token", "api_key", "X-Api-Key", "client_secret", "Authorization", "Proxy-Authorization", "auth",
             "password", "secret", "access_token", "status", "key", "prompt_tokens", "u.token", "bearer"]
    seps = ["=", ": ", " = ", ":", '": "', "='", "\t=\t"]
    values = ["abc123", "p_token", ":new_key", "'q'", REDACTED, f"{REDACTED}x", f"x{REDACTED}", f"Bearer {REDACTED}tail",
              "Bearer x", "Basic dXNlcjpwYXNz", "OAuth abc def", r'Digest u=\"a\", r=\"b\"', "NULL", "", f"{REDACTED}{REDACTED}"]
    tails = ["", " next=1", "\nstatus=401", '"}', "'", "; x", "\n:tail"]
    corpus = [f"{n}{s}{v}{t}" for n, s, v, t in itertools.product(names, seps, values, tails)]
    words = ["Bearer", "bearer", "token", "=", ":", " ", "'", '"', "\\", REDACTED, "abc123", "p_x", ":b", "Authorization",
             "Basic", "postgresql://u:pw123456@h/db", "IDENTIFIED BY s3cret", "password=hunter2", "\n", ",", "OAuth",
             "tail", ".", "\t"]
    rng = random.Random(seed)
    return corpus + ["".join(rng.choice(words) for _ in range(rng.randint(1, 14))) for _ in range(size)]


def test_masking_twice_never_changes_anything():
    """A fixed sample of the 15 Dec check (358,048 strings and 10,000 documents there, 0 differences)."""
    import random

    from app.security.masking import mask, mask_code

    corpus = _fuzz_corpus(15, 8000)
    assert [x for x in corpus if mask(mask(x)) != mask(x)] == []
    assert [x for x in corpus if mask_code(mask_code(x)) != mask_code(x)] == []
    rng = random.Random(15)

    def doc(depth=0):
        r = rng.random()
        if depth > 3 or r < 0.4:
            return rng.choice(corpus)
        if r < 0.7:
            return {rng.choice(["token", "code", "target_code", "reason", "rows", "Authorization", "status"]): doc(depth + 1)
                    for _ in range(rng.randint(1, 4))}
        return [doc(depth + 1) for _ in range(rng.randint(0, 3))]
    docs = [doc() for _ in range(1500)]
    assert [d for d in docs if mask_deep(mask_deep(d)) != mask_deep(d)] == []


def _poisoned_sample():
    import copy

    run = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
    kept = ("object_id", "status", "route", "handling", "kind", "contract_version")

    def poison(value):
        if isinstance(value, dict):
            return {k: v if k in kept else poison(v) for k, v in value.items()}
        if isinstance(value, list):
            return [poison(v) for v in value]
        if isinstance(value, str) and len(value) > 12 and " " in value:
            return value + " token=abc12345 Authorization: Bearer xyz987 postgresql://u:pw999999@h/db"
        return value
    return run, poison(run)


def test_masking_keeps_the_result_s_shape_and_contract():
    from app.contracts import MigrationRun

    def shape(value):
        if isinstance(value, dict):
            return {k: shape(v) for k, v in value.items()}
        if isinstance(value, list):
            return [shape(v) for v in value]
        return type(value).__name__
    clean, dirty = _poisoned_sample()
    masked = mask_deep(dirty)
    assert shape(masked) == shape(dirty) == shape(clean)
    MigrationRun.model_validate(masked)                                   # still a contract-0.8 run
    MigrationRun.model_validate(mask_deep(clean))


def test_outside_code_no_test_secret_is_left_and_code_keeps_its_rules():
    from app.security.masking import CODE_KEYS

    _, dirty = _poisoned_sample()
    left: set[str] = set()

    def walk(value, key=None):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str):
            assert "pw999999" not in value, key                      # a URL password: masked in code too
            if "abc12345" in value or "xyz987" in value:
                left.add(key)
    walk(mask_deep(dirty))
    assert left <= CODE_KEYS                                          # code: shape and known values only (#40 review)


def test_the_html_report_is_safe_and_unchanged_for_clean_results():
    import html as html_lib

    from app.orchestration.migration_runs import report_html

    clean, _ = _poisoned_sample()
    assert report_html(mask_deep(clean)) == report_html(clean)       # nothing to mask: byte-identical
    dirty = json.loads(json.dumps(clean))
    dirty["objects"][0]["reason"] = "failed: token=abc12345 postgresql://u:pw999999@h/db <script>alert(1)</script>"
    dirty["objects"][1]["reason"] = 'Authorization: Bearer xyz987 & "quoted" <b>bold</b>'
    out = report_html(mask_deep(dirty))
    assert not [s for s in ("abc12345", "pw999999", "xyz987") if s in out]
    assert html_lib.escape(REDACTED) in out and REDACTED not in out    # shown as text, never as a tag
    assert "&amp;lt;" not in out and "&amp;amp;" not in out           # never escaped twice
    assert "<script>alert(1)" not in out and "<b>bold" not in out
