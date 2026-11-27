"""Contract follow-up C2 (27 Nov, found by the output security test): a password declared
with its type, or given by DEFAULT, is a credential; SECRET and redact() stay in step."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize("text, kept", [
    ("v_password VARCHAR2(40) := 'S1';", "v_password VARCHAR2(40) := "),
    ("p_password IN VARCHAR2 DEFAULT 'S1'", "p_password IN VARCHAR2 DEFAULT "),
    ("p_password IN OUT NOCOPY VARCHAR2 := 'S1'", "p_password IN OUT NOCOPY VARCHAR2 := "),
    ("c_password CONSTANT varchar(20) := 'S1';", "c_password CONSTANT varchar(20) := "),
    ("v_password emp.pwd%TYPE := 'S1';", "v_password emp.pwd%TYPE := "),
    ("v_password VARCHAR2(40 CHAR) NOT NULL := 'S1';", "v_password VARCHAR2(40 CHAR) NOT NULL := "),
    ("password_hash text DEFAULT 'S1'", "password_hash text DEFAULT "),
    ("v_password varchar(40) := /* why */ 'S1';", "v_password varchar(40) := /* why */ "),
])
def test_a_password_declared_with_its_type_is_redacted(text, kept):
    from app.contracts.readiness import REDACTED, SECRET, redact

    assert SECRET.search(text)
    out = redact(text)
    assert "S1" not in out and out.startswith(kept + REDACTED) and not SECRET.search(out)


@pytest.mark.parametrize("text", ["password VARCHAR2(30) NOT NULL,", "SELECT password FROM users",
                                  "x := password;", "IF v_password IS NULL THEN"])
def test_a_password_column_or_reference_without_a_value_is_left_alone(text):
    from app.contracts.readiness import SECRET, redact

    assert redact(text) == text and not SECRET.search(text)
