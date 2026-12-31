-- id: pk-032
-- category: packages
-- title: END of a package member on the last statement's line
-- why: The name after END is optional in PL/SQL and layout has no meaning, so the package has this member: it must
-- why: be discovered, or a finding must say that it was not read. one returns 1.
-- expect package:legacy.tail_end: stop
-- expect function:legacy.tail_end.one: pass
-- test: {"id": "pk-032-a", "object": "function:legacy.tail_end.one", "inputs": {}, "oracle": {"return": 1}}
CREATE OR REPLACE PACKAGE tail_end AS
  FUNCTION one RETURN NUMBER;
END tail_end;
/
CREATE OR REPLACE PACKAGE BODY tail_end AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN 1; END one;
END tail_end;
/
