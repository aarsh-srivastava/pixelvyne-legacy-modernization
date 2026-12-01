"""Credential masking for everything the platform stores, shows or logs (Aarsh's review, 30 Nov).

The contract's ``redact()`` (contracts/readiness.py, jointly owned, unchanged here) finds
credentials by their *shape*: a ``*password*`` name given a value, ``IDENTIFIED BY``, a URL with
a user. It cannot know a secret that appears without that shape. This module adds what the
platform itself knows: the secret values it was configured with (database, Redis and Oracle
passwords, the Gemini key, the alert webhook) and the ones a run was given (``secrets_in_use``),
and masks them in any form they may take on the way out:

* exactly, and in any letter case;
* URL-encoded (``%40`` for ``@``, ``+`` for a space) and base64 (standard and URL-safe);
* **partly**: any run of FRAGMENT or more consecutive characters of a secret (a message cut at
  200 characters, a value split across two fields), so a truncated secret is masked too;
* a connection URL whose ``user:password@`` was cut before the ``@`` at the end of a text.

``mask(text)`` = ``redact(text)`` plus the above. ``mask_deep(value)`` does the same for every
string in a JSON-like value (dicts, lists). Values that are public development defaults (in
config.py or the demo's role passwords) or shorter than MIN_SECRET are not treated as secrets:
masking the word "sandbox" everywhere would hide nothing and break every report.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urlsplit

from app.contracts.readiness import REDACTED, redact

#: A configured value shorter than this is not treated as a secret (and not searched for).
MIN_SECRET = 8
#: The shortest run of a secret's characters that is masked on its own (a partial leak).
FRAGMENT = 8

_EXTRA: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar("pv_extra_secrets", default=())
#: user:password at the very end of a text, cut before its @ (a truncated connection URL).
_CUT_URL = re.compile(r"([a-z][a-z0-9+.-]*://[^\s/@'\"]*:)[^\s/@'\"]+$", re.IGNORECASE)


def _url_password(value: str) -> str | None:
    try:
        password = urlsplit(value).password
    except ValueError:
        return None
    return unquote(password) if password else None


def _public_defaults() -> frozenset[str]:
    from app.config import Settings
    from app.orchestration.demo_engine import ROLE_PASSWORDS

    found: set[str] = set(ROLE_PASSWORDS.values())
    for name, field in Settings.model_fields.items():
        default = field.default
        if isinstance(default, str) and default:
            found.add(default)
            if "://" in default and (pw := _url_password(default)):
                found.add(pw)
    return frozenset(found)


def configured_secrets() -> list[str]:
    """The secret values in the running configuration (none of them a public default)."""
    from app.config import settings

    values: list[str] = []
    for name in ("APP_DATABASE_URL", "TARGET_DATABASE_URL", "REDIS_URL"):
        if pw := _url_password(str(getattr(settings, name, "") or "")):
            values.append(pw)
    for name in ("ORACLE_PASSWORD", "GEMINI_API_KEY", "ALERT_WEBHOOK_URL"):
        if value := str(getattr(settings, name, "") or ""):
            values.append(value)
            if name == "ALERT_WEBHOOK_URL":
                values += [part for part in urlsplit(value).path.split("/") if len(part) >= MIN_SECRET]
    return values


@contextlib.contextmanager
def secrets_in_use(*urls_or_values: str | None) -> Iterator[None]:
    """Within the block, also mask these (a connection URL's password, or a bare value)."""
    extra = []
    for item in urls_or_values:
        if not item:
            continue
        extra.append(_url_password(item) or ("" if "://" in item else item))
    token = _EXTRA.set(_EXTRA.get() + tuple(v for v in extra if v))
    try:
        yield
    finally:
        _EXTRA.reset(token)


def _forms(secret: str) -> set[str]:
    raw = secret.encode()
    forms = {secret, quote(secret, safe=""), quote_plus(secret)}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        text = encode(raw).decode()
        forms |= {text, text.rstrip("=")}
    return {f for f in forms if f}


def _fragments(secret: str) -> set[str]:
    if len(secret) <= FRAGMENT:
        return set()
    return {secret[i:i + FRAGMENT] for i in range(len(secret) - FRAGMENT + 1)}


@lru_cache(maxsize=64)
def _pattern(secrets: tuple[str, ...]) -> re.Pattern[str] | None:
    public = _public_defaults()
    pieces: set[str] = set()
    for secret in secrets:
        if len(secret) < MIN_SECRET or secret in public:
            continue
        pieces |= _forms(secret) | _fragments(secret)
    if not pieces:
        return None
    # Longest first, so a whole secret is replaced in one piece, then what is left of it.
    alternation = "|".join(re.escape(p) for p in sorted(pieces, key=lambda p: (-len(p), p)))
    return re.compile(f"(?:{alternation})+", re.IGNORECASE)


def active_secrets(extra: Iterable[str] = ()) -> tuple[str, ...]:
    return tuple(sorted({*configured_secrets(), *_EXTRA.get(), *extra}))


def mask(text: str | None, extra: Iterable[str] = ()) -> str | None:
    """``text`` with every credential masked: by shape (redact) and by value (see the module)."""
    if not text:
        return text
    text = redact(text) or ""
    text = _CUT_URL.sub(lambda m: m.group(1) + REDACTED, text)
    pattern = _pattern(active_secrets(extra))
    return pattern.sub(REDACTED, text) if pattern else text


def mask_deep(value: Any, extra: Iterable[str] = ()) -> Any:
    """Every string value inside a JSON-like value masked (keys are field names: kept); others unchanged."""
    if isinstance(value, str):
        return mask(value, extra)
    if isinstance(value, dict):
        return {k: mask_deep(v, extra) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(mask_deep(v, extra) for v in value)
    return value
