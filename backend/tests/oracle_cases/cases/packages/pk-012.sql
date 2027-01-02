-- id: pk-012
-- category: packages
-- title: A constant of one package used by another
-- why: fees_pkg.total uses consts_pkg.c_fee, a spec CONSTANT of another package: total(10) = 10 + 2.5 = 12.5.
-- expect package:legacy.consts_pkg: stop
-- expect package:legacy.fees_pkg: stop
-- expect function:legacy.fees_pkg.total: pass
-- test: {"id": "pk-012-a", "object": "function:legacy.fees_pkg.total", "inputs": {"p_amount": 10}, "oracle": {"return": 12.5}}
CREATE OR REPLACE PACKAGE consts_pkg AS
  c_fee CONSTANT NUMBER := 2.5;
END consts_pkg;
/
CREATE OR REPLACE PACKAGE fees_pkg AS
  FUNCTION total(p_amount IN NUMBER) RETURN NUMBER;
END fees_pkg;
/
CREATE OR REPLACE PACKAGE BODY fees_pkg AS
  FUNCTION total(p_amount IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_amount + consts_pkg.c_fee;
  END total;
END fees_pkg;
/
