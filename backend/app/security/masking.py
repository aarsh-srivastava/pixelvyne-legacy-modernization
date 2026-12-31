"""Credential masking for everything the platform stores, shows or logs (Aarsh's review, 30 Nov).

The contract's ``redact()`` (contracts/readiness.py, jointly owned, unchanged here) finds
credentials by their *shape*: a ``*password*`` name given a value, ``IDENTIFIED BY``, a URL with
a user. It cannot know a secret that appears without that shape. This module adds what the
platform itself knows: the secret values it was configured with (database, Redis and Oracle
passwords, the Gemini key, the alert webhook's tokens) and the ones a run was given (``secrets_in_use``),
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
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit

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
    for name in ("TARGET_DEPLOYER_URL", "TARGET_RUNNER_URL", "TARGET_SCHEMA_OWNER_URL"):     # SecretStr: the live engine's roles (P0)
        secret = getattr(settings, name, None)
        raw = secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret or "")
        if pw := _url_password(raw):
            values.append(pw)
    for name in ("ORACLE_PASSWORD", "GEMINI_API_KEY"):
        if value := str(getattr(settings, name, "") or ""):
            values.append(value)
    if webhook := str(getattr(settings, "ALERT_WEBHOOK_URL", "") or ""):
        values += webhook_secrets(webhook)
    return values


#: Path words of the incoming-webhook URLs we support (Slack, Microsoft Teams, Google Chat). They are
#: the same for everyone, so they are not secret and are never masked on their own. Only these: any
#: other path part or query value of MIN_SECRET+ characters is treated as a token, even an ordinary
#: word (privacy first, Aarsh's review of 8 Dec: a custom webhook's word such as "notifications" may
#: then be masked in other texts too, rather than risk leaving a lower-case token unmasked).
_WEBHOOK_PUBLIC_PARTS = frozenset({"services", "webhookb2", "incomingwebhook", "webhooks", "messages", "spaces"})


def webhook_secrets(url: str) -> list[str]:
    """The secret parts of an incoming-webhook URL: its tokens, not its scheme, host or path words.

    The whole URL is deliberately not a secret: its 8-character fragments include ``https://``, the
    host and words such as ``services``, which would then be masked in every text (Patch 8 review,
    8 Dec). What is secret: every path part and query value of at least MIN_SECRET characters that
    is not one of the known path words above (whatever its letters), and a password in the URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    pieces = [p for p in parts.path.split("/") if p] + [v for _, v in parse_qsl(parts.query)]
    found = [p for p in pieces
             if len(p) >= MIN_SECRET and p.lower() not in _WEBHOOK_PUBLIC_PARTS]
    if password := _url_password(url):
        found.append(password)
    return found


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
    """``text`` with every credential masked: by shape (redact), by the names values are given to
    (mask_keyed_text) and by value (see the module). For code, use mask_code."""
    if not text:
        return text
    return _GLUED.sub(REDACTED, mask_code(mask_keyed_text(redact(text) or ""), extra) or "")


#: Letters or digits stuck to REDACTED are the rest of a secret masked only in part (a value-based
#: rule cut a fragment out, or redact() took "Bearer" for the value): they go with it. Punctuation
#: after it ("<redacted>." or "<redacted>,") is kept. Messages only: code keeps mask_code's result.
_GLUED = re.compile(re.escape(REDACTED) + r"[A-Za-z0-9][A-Za-z0-9._~+/=-]*")


def mask_code(text: str | None, extra: Iterable[str] = ()) -> str | None:
    """Code (SQL, PL/SQL) with credentials masked by shape (redact) and by value, as before C1, but
    not by mask_keyed_text: in code, "token = p_token" or "api_key = :new_key" name a column and a
    variable, and rewriting them would break the stored code (review of #40, 15 Dec)."""
    if not text:
        return text
    text = redact(text) or ""
    text = _CUT_URL.sub(lambda m: m.group(1) + REDACTED, text)
    pattern = _pattern(active_secrets(extra))
    return pattern.sub(REDACTED, text) if pattern else text


# --- sensitive key names (C1, 15 Dec) ------------------------------------------------------------
#
# A value stored under a key such as "password" or "api_key" is a credential whatever it looks like,
# and may be one the platform was never told about (so neither redact() nor the known values find
# it). Keys are split into words (camelCase, '-', '_', '.', spaces), so "X-Api-Key", "apiKey",
# "db_password" and "client_secret" all count. A key that only describes a credential ("prompt_tokens",
# "token_count", "password_policy_name") does not: plural "tokens" is not "token", and a key ending in
# a describing word (count, type, name, ...) is left alone. Generic words alone ("key", "auth" with
# another word, "primary_key", "foreign_keys") are not sensitive: the contract uses them.

#: Any one of these words makes a key sensitive.
_SENSITIVE_WORDS = frozenset({
    "password", "passwd", "pwd", "passphrase", "secret", "secrets", "token", "apikey", "authorization",
    "credential", "credentials", "cookie", "privatekey", "accesskey", "secretkey", "signingkey",
    "encryptionkey", "sessionkey", "bearer", "dsn",
})
#: Two adjacent words that make one sensitive word ("api", "key" -> "apikey").
_SENSITIVE_PAIRS = {("api", "key"), ("private", "key"), ("access", "key"), ("secret", "key"),
                    ("signing", "key"), ("encryption", "key"), ("session", "key"), ("auth", "header"),
                    ("auth", "key")}
#: A key whose last word is one of these describes a credential rather than holding one.
_DESCRIBING_WORDS = frozenset({"count", "counts", "total", "limit", "length", "len", "type", "kind", "name",
                               "names", "used", "usage", "expires", "expiry", "ttl", "at", "policy",
                               "required", "enabled", "present", "set", "hint", "rule", "rules"})
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_WORD_SPLIT = re.compile(r"[^a-z0-9]+")


@lru_cache(maxsize=4096)
def is_sensitive_key(key: str) -> bool:
    """True when a value stored under ``key`` must be masked whatever it looks like."""
    words = [w for w in _WORD_SPLIT.split(_CAMEL.sub("_", key).lower()) if w]
    if not words:
        return False
    if words == ["auth"]:
        return True
    if len(words) > 1 and words[-1] in _DESCRIBING_WORDS:
        return False
    return any(w in _SENSITIVE_WORDS for w in words) or any(p in _SENSITIVE_PAIRS for p in zip(words, words[1:]))


#: In text: a name followed by '=' or ':' (never ':=' or '==': PL/SQL assignments and comparisons).
#: Only the name and its separator are matched, so a name that is not sensitive never swallows the
#: text after it ("failed: secret=..." still finds "secret").
_NAME_SEP = re.compile(r"\b(?P<name>[A-Za-z_][\w.-]*)(?P<sep>[\"']?[ \t]*(?::(?!=)|=(?!=))[ \t]*)")
#: (Spaces and tabs only around the separator: a name never takes its value from the next line.)
#: The value given to a sensitive name: a known scheme word kept, then the value quoted or bare.
#: A quoted value ends at the first quote of its own kind that is not escaped (\" or \' inside it stays).
_QUOTED = r"\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'"
_KEYED_VALUE = re.compile(r"(?P<scheme>(?:bearer|basic|token|digest)\s+)?"
                          r"(?P<value>" + _QUOTED + r"|(?:[^\s,;&'\"<>(){}\[\]]|" + re.escape(REDACTED) + r")+"
                          r"|[\"'][^\r\n]*)", re.IGNORECASE)
#: (A bare value runs through any REDACTED inside it: "x<redacted>" and "<redacted>tail" are one value,
#: masked whole, so masking twice changes nothing.)
#: (The last form is a quoted value that never closes, e.g. a message cut short: the rest of the line.)
#: An Authorization value, whatever its scheme (Bearer, Basic, OAuth, Negotiate, NTLM, Digest, AWS4-...):
#: quoted, or bare. A bare value on a header line runs to the end of the line, quotes included (Digest's
#: username="u", realm="r", ...); when the header itself sits inside a quoted string ('Authorization: x'),
#: it stops at that string's closing quote. Escaped quotes (\" \') never end a value, and a quoted value
#: that never closes runs to the end of the line. Its first word is kept as the scheme when more
#: follows; everything after it is the credential.
_AUTH_VALUE = re.compile(r"(?P<quoted>" + _QUOTED + r")|(?P<bare>[^\r\n]+)")
_SCHEME = re.compile(r"(?P<scheme>[A-Za-z][\w.-]*\s+)(?=\S)")
# A value counts as masked only when it is exactly REDACTED (masking it again gives the same text):
# "<redacted>tail" is the tail of a secret an older, value-based rule cut short, and is masked whole.
#: "Bearer <value>" anywhere, whatever names it. Written as the scheme ("Bearer", "BEARER"), any value
#: is a credential, however short. In lower case ("bearer") it is more often a plain word, so the
#: value must look like a token (a digit or one of ._~+/=-, mixed case, or 8 characters or more).
#: Either way a few ordinary words after it are left alone ("Bearer token missing", "bearer of").
_BEARER = re.compile(r"\b(?P<word>bearer)(?P<gap>\s+)(?P<value>(?:[A-Za-z0-9._~+/=-]|" + re.escape(REDACTED) + r")*)",
                     re.IGNORECASE)
_BEARER_PLAIN_WORDS = frozenset({
    "token", "tokens", "auth", "authentication", "authorization", "scheme", "header", "headers", "credential",
    "credentials", "of", "the", "a", "an", "and", "or", "is", "was", "are", "to", "for", "in", "on", "with",
    "not", "missing", "none", "null", "required", "expected", "invalid", "bond", "bonds", "instrument",
})


def _token_like(value: str) -> bool:
    return (len(value) >= 8 or any(c.isdigit() or c in "._~+/=-" for c in value)
            or (any(c.islower() for c in value) and any(c.isupper() for c in value)))


def _bearer(m: re.Match[str]) -> str:
    word, value = m.group("word"), m.group("value")
    if value in ("", REDACTED):
        return m.group(0)
    if REDACTED in value:                                     # part of a secret cut short: all of it
        return f"{word}{m.group('gap')}{REDACTED}"
    if value.lower() in _BEARER_PLAIN_WORDS:
        return m.group(0)
    if word == "bearer" and not _token_like(value):          # lower case: a plain word unless token-like
        return m.group(0)
    return f"{word}{m.group('gap')}{REDACTED}"


def _is_authorization(name: str) -> bool:
    words = [w for w in _WORD_SPLIT.split(_CAMEL.sub("_", name).lower()) if w]
    return "authorization" in words or ("auth", "header") in zip(words, words[1:]) or words == ["auth"]


def _closing_quote(text: str, quote: str) -> int | None:
    """Where ``quote`` first appears in ``text`` unescaped (a backslash escapes the next character)."""
    i = 0
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i
        i += 1
    return None


def _masked_auth(value: str) -> str:
    """An Authorization value with its scheme word kept and the credential masked."""
    value = value.rstrip()
    s = _SCHEME.match(value)
    return (s.group("scheme") if s else "") + REDACTED


def mask_keyed_text(text: str) -> str:
    """``text`` with the values given to sensitive names (``token=...``, ``api_key: ...``,
    ``Authorization: <scheme> ...``) and bearer tokens masked. Part of mask(); redact() keeps its own
    *password* and URL rules."""
    out, done = [], 0
    for m in _NAME_SEP.finditer(text):
        if m.start() < done or not is_sensitive_key(m.group("name")):
            continue
        if _is_authorization(m.group("name")):
            v = _AUTH_VALUE.match(text, m.end())
            if v is None:
                continue
            if v.group("quoted"):
                quote, inner = v.group("quoted")[0], v.group("quoted")[1:-1]
                if not inner.strip():
                    continue
                masked, end = quote + _masked_auth(inner) + quote, v.end()
            else:
                bare = v.group("bare")
                opened = text[m.start() - 1] if m.start() and text[m.start() - 1] in "\"'" else ""
                if m.group("sep").startswith(opened):         # the name had its own quotes ("Authorization": ...)
                    opened = ""
                if opened:                                    # one string holds name and value: stop at its end
                    close = _closing_quote(bare, opened)
                    bare = bare if close is None else bare[:close]
                bare = bare.rstrip()
                if not bare:
                    continue
                lead = bare[0] if bare[0] in "\"'" else ""   # a quoted value that never closes: keep its quote
                masked, end = lead + _masked_auth(bare[len(lead):]), v.start() + len(bare)
            out.append(text[done:m.end()] + masked)
            done = end
            continue
        v = _KEYED_VALUE.match(text, m.end())
        if v is None or v.group("value").strip("\"':=") in ("", REDACTED) or _sql_name(v.group("value"), m.group("sep")):
            continue
        value = v.group("value")
        quote = value[0] if value[0] in "\"'" else ""
        closed = quote if len(value) > 1 and value.endswith(quote) and _closing_quote(value[1:], quote) == len(value) - 2 \
            else ""
        out.append(text[done:v.start("value")] + quote + REDACTED + closed)
        done = v.end()
    text = "".join(out) + text[done:]
    return _BEARER.sub(_bearer, text)


#: A bind or substitution variable (:new_key, &pw, @p), or a qualified or snake_case SQL name.
_BIND = re.compile(r"[:&@][A-Za-z_][\w$#]*")
_SQL_IDENT = re.compile(r"[A-Za-z_][\w$#]*(?:\.[A-Za-z_][\w$#]*)*")
_SQL_WORDS = frozenset({"null", "true", "false", "default"})


def _sql_name(value: str, sep: str) -> bool:
    """True when the value given to a sensitive name is SQL, not a credential: a bind variable, or,
    after a spaced "=" ("WHERE token = p_token" in an error that quotes code), a SQL keyword or a
    snake_case or qualified name with at most two digits. "token=abc123", "token = abc123" and
    "token = sk_live_51HxYz..." are still masked (no spaces, no '_' or '.', too many digits)."""
    if _BIND.fullmatch(value):
        return True
    spaced_equals = "=" in sep and sep[:1].isspace() and sep[-1:].isspace()
    if not spaced_equals or not _SQL_IDENT.fullmatch(value):
        return False
    if value.lower() in _SQL_WORDS:
        return True
    return (any(c in value for c in "_.$#") and sum(c.isdigit() for c in value) <= 2 and len(value) <= 40)


def _hide(value: Any) -> Any:
    """A value under a sensitive key: every string in it becomes REDACTED; the shape is kept (fail closed).

    Dicts and lists keep their keys and length, so a field that must stay a list or an object still
    is; numbers, booleans and None are kept (they carry no text). REDACTED itself stays as it is."""
    if isinstance(value, str):
        return REDACTED if value else value
    if isinstance(value, dict):
        return {k: _hide(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_hide(v) for v in value)
    return value


#: Keys whose strings are code: the contract's source_code, target_code, an attempt's code, a ticket's
#: oracle_sql / postgres_sql, and a fix check's shown_code. They go through mask_code, not mask.
CODE_KEYS = frozenset({"code", "source_code", "target_code", "oracle_sql", "postgres_sql", "shown_code"})


def mask_deep(value: Any, extra: Iterable[str] = (), *, code: bool = False) -> Any:
    """Every string inside a JSON-like value masked; everything under a sensitive key hidden.

    Keys are kept (they are field names). A value under a sensitive key (is_sensitive_key) is hidden
    whole, at any depth: every string in it is REDACTED, its shape kept. Strings under a code key
    (CODE_KEYS) go through mask_code; every other string through mask(). Numbers, booleans and None
    are unchanged."""
    if isinstance(value, str):
        return mask_code(value, extra) if code else mask(value, extra)
    if isinstance(value, dict):
        return {k: _hide(v) if isinstance(k, str) and is_sensitive_key(k)
                else mask_deep(v, extra, code=code or k in CODE_KEYS) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(mask_deep(v, extra, code=code) for v in value)
    return value
