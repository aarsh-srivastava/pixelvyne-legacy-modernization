-- id: pk-026
-- category: packages
-- title: Body member that is not declared in the spec is called from outside
-- why: hidden is private to the body; outside code calling hidden_pkg.hidden does not compile in Oracle
-- why: (PLS-00302). The caller is an invalid object in Oracle, so there is no behaviour to migrate: it must stop.
-- expect package:legacy.hidden_pkg: stop
-- expect function:legacy.hidden_pkg.hidden: pass
-- expect function:legacy.hidden_pkg.shown: pass
-- expect function:legacy.peek: stop
-- test: {"id": "pk-026-a", "object": "function:legacy.hidden_pkg.hidden", "inputs": {}, "oracle": {"return": 42}}
-- test: {"id": "pk-026-b", "object": "function:legacy.hidden_pkg.shown", "inputs": {}, "oracle": {"return": 42}}
CREATE OR REPLACE PACKAGE hidden_pkg AS
  FUNCTION shown RETURN NUMBER;
END hidden_pkg;
/
CREATE OR REPLACE PACKAGE BODY hidden_pkg AS
  FUNCTION hidden RETURN NUMBER IS
  BEGIN
    RETURN 42;
  END hidden;
  FUNCTION shown RETURN NUMBER IS
  BEGIN
    RETURN hidden;
  END shown;
END hidden_pkg;
/
CREATE OR REPLACE FUNCTION peek RETURN NUMBER IS
BEGIN
  RETURN hidden_pkg.hidden;
END peek;
/
