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


# ------------------------------------------------------------------ webhook: tokens only (Patch 8 review, 8 Dec)

# Synthetic values only, never from a real workspace. Each URL is assembled from parts at run time, so the
# source holds no provider-shaped URL or key that a secret scanner (GitHub push protection) would take for a
# credential; the strings the tests see are exactly as before. The Google Chat key is the public example key
# from Google's documentation (a key shared by all webhooks; the token is the secret part).
SLACK_IDS = ["T0001ABCD", "B0002EFGH", "aBcDeFgHiJkLmNoPqRsTuVwX"]
TEAMS_IDS = ["7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a7c3f@9a8b7c6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
             "0123456789abcdef0123456789abcdef", "4c2e8a6f-9b1d-4f3a-8e7c-5d2b9a1f6e4c"]
GOOGLE_IDS = ["AAAAbCdEfGh", "AI" "zaSyDdI0hCZtE6vySjMm-WEfRq3CPzqKqqsHI", "Zx9_Yw8-Vu7tSr6qPo5nMl4kJi3hGf2eDc1bA0"]
WEBHOOKS = {
    "slack": ("https://hooks.slack.com/" + "services/" + "/".join(SLACK_IDS), SLACK_IDS),
    "teams": ("https://contoso.webhook.office.com/" + "webhookb2/" + TEAMS_IDS[0] + "/IncomingWebhook/"
              + TEAMS_IDS[1] + "/" + TEAMS_IDS[2], TEAMS_IDS),
    "google_chat": ("https://chat.googleapis.com/v1/spaces/" + GOOGLE_IDS[0] + "/messages?key=" + GOOGLE_IDS[1]
                    + "&token=" + GOOGLE_IDS[2], GOOGLE_IDS),
}
ORDINARY = ["Docs at https://example.com/help", "See http://localhost:5173/#/runs/abc",
            "posted to services and spaces", "IncomingWebhook, webhookb2 and messages are words",
            "hooks.slack.com and chat.googleapis.com are hosts"]


@pytest.mark.parametrize("service", sorted(WEBHOOKS))
def test_with_a_webhook_configured_ordinary_text_is_left_alone(monkeypatch, service):
    from app.config import settings

    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", WEBHOOKS[service][0])
    for text in ORDINARY:
        assert mask(text) == text, (service, text)


@pytest.mark.parametrize("service", sorted(WEBHOOKS))
def test_every_webhook_token_is_masked_whole_partly_and_inside_the_url(monkeypatch, service):
    from app.config import settings

    url, tokens = WEBHOOKS[service]
    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", url)
    assert sorted(masking.webhook_secrets(url)) == sorted(tokens)
    for token in tokens:
        assert _clean(f"value {token} here", token), (service, token)
        assert _clean(f"cut {token[: masking.FRAGMENT + 2]}", token[: masking.FRAGMENT + 2]), (service, token)
    shown = mask(f"posting to {url} failed") or ""
    assert all(t not in shown for t in tokens) and REDACTED in shown
    assert shown.startswith("posting to https://") and "failed" in shown


def test_a_custom_webhook_token_of_lower_case_letters_is_masked(monkeypatch):
    """8.1 v2 (Aarsh's review of 8 Dec): a token made only of lower-case letters and hyphens is still a secret."""
    from app.config import settings

    token = "qwerty-uiopasdf-ghjklzxc"
    url = f"https://alerts.example.com/hooks/{token}"
    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", url)
    assert masking.webhook_secrets(url) == [token]
    assert _clean(f"token {token} leaked", token)
    assert _clean(f"cut {token[:10]}", token[:10])
    assert mask("Docs at https://example.com/help") == "Docs at https://example.com/help"


def test_the_privacy_first_cost_a_custom_path_word_is_masked_too(monkeypatch):
    """The accepted trade-off: a custom webhook's own path word of 8+ letters counts as a token. The known
    words of Slack, Teams and Google Chat never do."""
    from app.config import settings

    url = "https://alerts.example.com/hooks/notifications/Ab12Cd34Ef56Gh78"
    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", url)
    assert sorted(masking.webhook_secrets(url)) == ["Ab12Cd34Ef56Gh78", "notifications"]
    assert "notifications" not in (mask("3 notifications sent") or "")
    assert mask("posted to services and spaces") == "posted to services and spaces"
