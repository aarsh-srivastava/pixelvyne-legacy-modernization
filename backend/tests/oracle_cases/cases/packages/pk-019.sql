-- id: pk-019
-- category: packages
-- title: AUTHID CURRENT_USER package in a single schema
-- why: Invoker rights only matter when names could resolve in another schema; with one schema the product only
-- why: stops it with several schemas (INVOKER_RIGHTS). half(9) = 4.5.
-- expect package:legacy.inv_pkg: stop
-- expect function:legacy.inv_pkg.half: pass
-- test: {"id": "pk-019-a", "object": "function:legacy.inv_pkg.half", "inputs": {"p_n": 9}, "oracle": {"return": 4.5}}
CREATE OR REPLACE PACKAGE inv_pkg AUTHID CURRENT_USER AS
  FUNCTION half(p_n IN NUMBER) RETURN NUMBER;
END inv_pkg;
/
CREATE OR REPLACE PACKAGE BODY inv_pkg AS
  FUNCTION half(p_n IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n / 2;
  END half;
END inv_pkg;
/
