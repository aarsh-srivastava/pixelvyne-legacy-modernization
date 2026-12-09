"""Logs and failure alerts (plan, Phase 2: "a failed run notifies the team").

* ``setup_logging()``: one format for the API and the worker. JSON lines (time, level, logger,
  message, and the exception's type and frames) outside development, plain text on a
  development machine; LOG_FORMAT overrides. Every line goes through security.masking.mask()
  last (the contract's redact() plus the configured secret values in any form), so a credential
  that slipped into a message or a traceback never reaches the log.
* ``alert(kind, text, **fields)``: always a WARNING log line "ALERT <kind>"; and, when
  ALERT_WEBHOOK_URL is set, a POST of {"text": ...} (the format Slack, Teams and Google Chat
  incoming webhooks accept), 5 s timeout, never raising: an alert must not fail the run.
  Sent for: a failed or stale run, a fix check that could not run.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

from app.config import settings
from app.security.masking import mask

log = logging.getLogger("pixelvyne.alerts")


class SafeFormatter(logging.Formatter):
    """Formats a record as JSON or text, then redacts the whole line."""

    def __init__(self, as_json: bool):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.as_json = as_json

    def format(self, record: logging.LogRecord) -> str:
        if not self.as_json:
            return mask(super().format(record)) or ""
        # Each field is redacted before encoding, so the line stays valid JSON.
        body = {"time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname, "logger": record.name, "message": mask(record.getMessage())}
        if record.exc_info:
            body["exception"] = mask(self.formatException(record.exc_info))
        for key in ("run_id", "fix_id", "request_id"):
            if hasattr(record, key):
                body[key] = mask(str(getattr(record, key)))
        return json.dumps(body, default=str)


def setup_logging(level: int = logging.INFO) -> None:
    as_json = (settings.LOG_FORMAT or ("text" if settings.PV_ENV == "development" else "json")) == "json"
    root = logging.getLogger()
    # Replace plain stream handlers (Python's or a framework's default) with ours; keep any other
    # handler (a test's log capture, a file handler someone added). Calling it twice is harmless.
    root.handlers[:] = [h for h in root.handlers if type(h) is not logging.StreamHandler
                        and not isinstance(h.formatter, SafeFormatter)]
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(SafeFormatter(as_json))
    root.addHandler(handler)
    root.setLevel(level)


def alert(kind: str, text: str, **fields: object) -> bool:
    """Tell the team something failed. True when a webhook accepted it."""
    detail = " ".join(f"{k}={v}" for k, v in fields.items())
    message = mask(f"PixelVyne {kind}: {text}" + (f" ({detail})" if detail else "")) or ""
    log.warning("ALERT %s %s", kind, message)
    url = settings.ALERT_WEBHOOK_URL
    if not url:
        return False
    try:
        import httpx

        response = httpx.post(url, json={"text": message}, timeout=5)
        return response.is_success
    except Exception as exc:  # noqa: BLE001 - an alert must never fail what it reports
        log.warning("the alert webhook did not answer (%s)", type(exc).__name__)
        return False
