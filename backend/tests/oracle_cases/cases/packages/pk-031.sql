-- id: pk-031
-- category: packages
-- title: Package member written on one line
-- why: The name after END is optional in PL/SQL and layout has no meaning, so the package has this member: it must
-- why: be discovered, or a finding must say that it was not read. one returns 1.
-- expect package:legacy.one_line: stop
-- expect function:legacy.one_line.one: pass
-- test: {"id": "pk-031-a", "object": "function:legacy.one_line.one", "inputs": {}, "oracle": {"return": 1}}
CREATE OR REPLACE PACKAGE one_line AS
  FUNCTION one RETURN NUMBER;
END one_line;
/
CREATE OR REPLACE PACKAGE BODY one_line AS
  FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END one;
END one_line;
/
