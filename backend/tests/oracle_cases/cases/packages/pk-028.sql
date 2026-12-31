-- id: pk-028
-- category: packages
-- title: Variable assigned through an OUT argument
-- why: g_last is passed as an OUT argument of a procedure: the body can change it, so it is state (not inlinable).
-- expect package:legacy.out_pkg: stop
-- expect procedure:legacy.out_pkg.fill: pass
-- expect function:legacy.out_pkg.last_value: stop
-- test: {"id": "pk-028-a", "object": "procedure:legacy.out_pkg.fill", "inputs": {}, "oracle": {"out": {"p_v": 9}}}
CREATE OR REPLACE PACKAGE out_pkg AS
  PROCEDURE fill(p_v OUT NUMBER);
  FUNCTION last_value RETURN NUMBER;
END out_pkg;
/
CREATE OR REPLACE PACKAGE BODY out_pkg AS
  g_last NUMBER := 5;
  PROCEDURE fill(p_v OUT NUMBER) IS
  BEGIN
    p_v := 9;
  END fill;
  FUNCTION last_value RETURN NUMBER IS
  BEGIN
    fill(g_last);
    RETURN g_last;
  END last_value;
END out_pkg;
/
