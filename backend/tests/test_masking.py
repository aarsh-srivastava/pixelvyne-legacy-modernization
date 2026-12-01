"""security/masking.py: configured secrets masked in every form, partial leaks included (30 Nov).

No database: the configuration is patched, and mask() is called directly."""

from __future__ import annotations

import base64
import json
import logging
from urllib.parse import quote, quote_plus

import pytest

from app.contracts.readiness import REDACTED
from app.security import masking
from app.security.masking import mask, mask_deep, secrets_in_use

ORACLE = "Ora#Secret@2026 pw!"            # spaces and URL-special characters on purpose
GEMINI = "AIzaPlantedKey-9f8e7d6c5b4a"
DB = "Db:Pass/w0rd%x"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ORACLE_PASSWORD", ORACLE)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", GEMINI)
    monkeypatch.setattr(settings, "APP_DATABASE_URL", f"postgresql+psycopg://app:{quote(DB, safe='')}@db:5432/app")
    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", "https://hooks.example.com/services/T000/B000/xYzWebhookToken123")


def _clean(text: str, secret: str) -> bool:
    out = mask(text) or ""
    low = out.lower()
    return all(piece.lower() not in low for piece in (secret, secret[:masking.FRAGMENT], secret[-masking.FRAGMENT:]))


@pytest.mark.parametrize("secret", [ORACLE, GEMINI, DB])
@pytest.mark.parametrize("form", ["exact", "upper", "lower", "url", "url_plus", "b64", "b64_nopad", "b64_url",
                                  "first_part", "last_part", "middle_part", "in_json"])
def test_a_configured_secret_is_masked_in_every_form(secret, form):
    raw = secret.encode()
    text = {
        "exact": secret, "upper": secret.upper(), "lower": secret.lower(),
        "url": quote(secret, safe=""), "url_plus": quote_plus(secret),
        "b64": base64.b64encode(raw).decode(), "b64_nopad": base64.b64encode(raw).decode().rstrip("="),
        "b64_url": base64.urlsafe_b64encode(raw).decode(),
        "first_part": secret[:masking.FRAGMENT + 2], "last_part": secret[-(masking.FRAGMENT + 1):],
        "middle_part": secret[2:2 + masking.FRAGMENT], "in_json": json.dumps({"detail": secret}),
    }[form]
    out = mask(f"connect failed: {text} (retrying)") or ""
    assert REDACTED in out, out
    assert text not in out and (form not in ("upper", "lower") or text.lower() not in out.lower())
    assert out.startswith("connect failed: ") and out.endswith("(retrying)")       # the rest is kept


def test_a_message_cut_in_the_middle_of_a_secret_leaves_none_of_it():
    message = f"error near password {GEMINI}"[:-5]           # truncated at a length limit
    assert _clean(message, GEMINI)


def test_public_development_defaults_and_short_values_are_not_treated_as_secrets(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ORACLE_PASSWORD", "legacy")             # the documented default
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "short")               # under MIN_SECRET
    text = "the legacy schema on the sandbox target, pv_runner role; short answer"
    assert mask(text) == text


def test_a_connection_url_cut_before_its_at_sign_is_masked_even_if_unknown():
    out = mask("could not connect: postgresql://svc:UnknownSecretValue") or ""
    assert "UnknownSecretValue" not in out and out.endswith("postgresql://svc:" + REDACTED)


def test_redact_by_shape_still_applies():
    assert mask("v_password VARCHAR2(40) := 'NotConfigured-123';") == f"v_password VARCHAR2(40) := {REDACTED};"


def test_secrets_given_to_a_run_are_masked_only_within_it():
    url = "postgresql://admin:RunOnlyAdminPw-77@db:5432/target"
    assert "RunOnlyAdminPw-77" in (mask("pw RunOnlyAdminPw-77") or "")
    with secrets_in_use(url, None):
        assert "RunOnlyAdminPw" not in (mask("pw RunOnlyAdminPw-77 and RUNONLYADMINPW-77") or "")
    assert "RunOnlyAdminPw-77" in (mask("pw RunOnlyAdminPw-77") or "")


def test_mask_deep_masks_every_string_value_and_keeps_keys_and_other_values():
    value = {"error": f"x {ORACLE}", "objects": [{"code": GEMINI.lower(), "n": 3, "ok": True}], "none": None}
    out = mask_deep(value)
    assert set(out) == {"error", "objects", "none"} and out["objects"][0]["n"] == 3 and out["none"] is None
    assert ORACLE not in json.dumps(out) and GEMINI.lower() not in json.dumps(out)


def test_the_log_formatter_and_alerts_mask_altered_secrets(caplog):
    from app.observability import SafeFormatter, alert

    record = logging.LogRecord("t", logging.WARNING, __file__, 1, "token %s", (GEMINI.upper(),), None)
    for as_json in (False, True):
        line = SafeFormatter(as_json=as_json).format(record)
        assert GEMINI.upper() not in line and REDACTED in line
    caplog.set_level(logging.WARNING)
    alert("run failed", f"webhook {quote(ORACLE, safe='')}")
    assert all(quote(ORACLE, safe="") not in r.getMessage() for r in caplog.records)


def test_the_webhook_url_and_its_token_are_secrets():
    assert "xYzWebhookToken123" not in (mask("posted to services/T000/B000/xYzWebhookToken123") or "")
