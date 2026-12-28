-- id: pk-014
-- category: packages
-- title: Package procedure with an OUT parameter
-- why: split_amount(100, 3) gives p_each = 33.33 (ROUND(100/3, 2)) and p_rest = 0.01.
-- expect package:legacy.split_pkg: stop
-- expect procedure:legacy.split_pkg.split_amount: pass
-- test: {"id": "pk-014-a", "object": "procedure:legacy.split_pkg.split_amount", "inputs": {"p_total": 100, "p_parts": 3}, "oracle": {"out": {"p_each": 33.33, "p_rest": 0.01}}}
CREATE OR REPLACE PACKAGE split_pkg AS
  PROCEDURE split_amount(p_total IN NUMBER, p_parts IN NUMBER, p_each OUT NUMBER, p_rest OUT NUMBER);
END split_pkg;
/
CREATE OR REPLACE PACKAGE BODY split_pkg AS
  PROCEDURE split_amount(p_total IN NUMBER, p_parts IN NUMBER, p_each OUT NUMBER, p_rest OUT NUMBER) IS
  BEGIN
    p_each := ROUND(p_total / p_parts, 2);
    p_rest := p_total - p_each * p_parts;
  END split_amount;
END split_pkg;
/
