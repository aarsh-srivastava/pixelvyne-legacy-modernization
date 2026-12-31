-- id: pk-023
-- category: packages
-- title: Two packages calling each other
-- why: a_pkg.f calls b_pkg.g and b_pkg.g calls a_pkg.f for smaller inputs: a dependency cycle (warning only).
-- why: a_pkg.f(3) = 3 + b_pkg.g(2) = 3 + (2 + a_pkg.f(1)) = 3 + 2 + 1 = 6.
-- expect package:legacy.a_pkg: stop
-- expect package:legacy.b_pkg: stop
-- expect function:legacy.a_pkg.f: pass
-- expect function:legacy.b_pkg.g: convert
-- finding function:legacy.a_pkg.f: DEPENDENCY_CYCLE
-- test: {"id": "pk-023-a", "object": "function:legacy.a_pkg.f", "inputs": {"p_n": 3}, "oracle": {"return": 6}}
CREATE OR REPLACE PACKAGE a_pkg AS
  FUNCTION f(p_n IN NUMBER) RETURN NUMBER;
END a_pkg;
/
CREATE OR REPLACE PACKAGE b_pkg AS
  FUNCTION g(p_n IN NUMBER) RETURN NUMBER;
END b_pkg;
/
CREATE OR REPLACE PACKAGE BODY a_pkg AS
  FUNCTION f(p_n IN NUMBER) RETURN NUMBER IS
  BEGIN
    IF p_n <= 1 THEN
      RETURN p_n;
    END IF;
    RETURN p_n + b_pkg.g(p_n - 1);
  END f;
END a_pkg;
/
CREATE OR REPLACE PACKAGE BODY b_pkg AS
  FUNCTION g(p_n IN NUMBER) RETURN NUMBER IS
  BEGIN
    IF p_n <= 1 THEN
      RETURN p_n;
    END IF;
    RETURN p_n + a_pkg.f(p_n - 1);
  END g;
END b_pkg;
/
