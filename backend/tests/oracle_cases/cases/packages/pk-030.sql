-- id: pk-030
-- category: packages
-- title: Package member closed with an unnamed END
-- why: The name after END is optional in PL/SQL and layout has no meaning, so the package has this member: it must
-- why: be discovered, or a finding must say that it was not read. one returns 1.
-- expect package:legacy.plain_end: stop
-- expect function:legacy.plain_end.one: pass
-- test: {"id": "pk-030-a", "object": "function:legacy.plain_end.one", "inputs": {}, "oracle": {"return": 1}}
CREATE OR REPLACE PACKAGE plain_end AS
  FUNCTION one RETURN NUMBER;
END plain_end;
/
CREATE OR REPLACE PACKAGE BODY plain_end AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN 1;
  END;
END plain_end;
/
