-- id: pk-021
-- category: packages
-- title: Local function inside a package member
-- why: A function declared inside another function's declarations has no PostgreSQL counterpart; no rule exists, so
-- why: it must not pass.
-- expect package:legacy.nest_pkg: stop
-- expect function:legacy.nest_pkg.outer_calc: not_pass
CREATE OR REPLACE PACKAGE nest_pkg AS
  FUNCTION outer_calc(p_n IN NUMBER) RETURN NUMBER;
END nest_pkg;
/
CREATE OR REPLACE PACKAGE BODY nest_pkg AS
  FUNCTION outer_calc(p_n IN NUMBER) RETURN NUMBER IS
    FUNCTION sq(p_x IN NUMBER) RETURN NUMBER IS
    BEGIN
      RETURN p_x * p_x;
    END sq;
  BEGIN
    RETURN sq(p_n) + 1;
  END outer_calc;
END nest_pkg;
/
