-- id: pk-029
-- category: packages
-- title: Variable assigned through an OUT argument, with a test
-- why: The same package as pk-028 with a hand-written test: fill(g_last) sets g_last to 9 through its OUT
-- why: parameter, so last_value returns 9. Inlining g_last as its initial value passes the constant 5 to an OUT
-- why: parameter, which PostgreSQL refuses at run time.
-- expect package:legacy.out2_pkg: stop
-- expect procedure:legacy.out2_pkg.fill: pass
-- expect function:legacy.out2_pkg.last_value: stop
-- test: {"id": "pk-029-b", "object": "procedure:legacy.out2_pkg.fill", "inputs": {}, "oracle": {"out": {"p_v": 9}}}
-- test: {"id": "pk-029-a", "object": "function:legacy.out2_pkg.last_value", "inputs": {}, "oracle": {"return": 9}}
CREATE OR REPLACE PACKAGE out2_pkg AS
  PROCEDURE fill(p_v OUT NUMBER);
  FUNCTION last_value RETURN NUMBER;
END out2_pkg;
/
CREATE OR REPLACE PACKAGE BODY out2_pkg AS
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
END out2_pkg;
/
