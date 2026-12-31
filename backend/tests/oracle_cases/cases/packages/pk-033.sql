-- id: pk-033
-- category: packages
-- title: A member calls a sibling closed with an unnamed END
-- why: The name after END is optional in PL/SQL and layout has no meaning, so the package has this member: it must
-- why: be discovered, or a finding must say that it was not read. one calls two without brackets and returns 2.
-- expect package:legacy.sibling_pkg: stop
-- expect function:legacy.sibling_pkg.one: pass
-- expect function:legacy.sibling_pkg.two: pass
-- test: {"id": "pk-033-a", "object": "function:legacy.sibling_pkg.one", "inputs": {}, "oracle": {"return": 2}}
-- test: {"id": "pk-033-b", "object": "function:legacy.sibling_pkg.two", "inputs": {}, "oracle": {"return": 2}}
CREATE OR REPLACE PACKAGE sibling_pkg AS
  FUNCTION one RETURN NUMBER;
  FUNCTION two RETURN NUMBER;
END sibling_pkg;
/
CREATE OR REPLACE PACKAGE BODY sibling_pkg AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN two;
  END one;
  FUNCTION two RETURN NUMBER IS
  BEGIN
    RETURN 2;
  END;
END sibling_pkg;
/
