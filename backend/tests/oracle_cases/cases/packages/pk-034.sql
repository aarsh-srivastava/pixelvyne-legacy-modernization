-- id: pk-034
-- category: packages
-- title: Package state changed through an OUT argument in one member and read in another
-- why: upd passes g to fill, whose OUT parameter sets it to 9, so after upd the function lv returns 9 for the rest
-- why: of the session (5 before). g is package state: review (D5). A constant 5 in lv would be wrong without any
-- why: error.
-- expect package:legacy.state_pkg: stop
-- expect procedure:legacy.state_pkg.fill: pass
-- expect procedure:legacy.state_pkg.upd: stop
-- expect function:legacy.state_pkg.lv: stop
-- test: {"id": "pk-034-a", "object": "procedure:legacy.state_pkg.fill", "inputs": {}, "oracle": {"out": {"p_v": 9}}}
CREATE OR REPLACE PACKAGE state_pkg AS
  PROCEDURE fill(p_v OUT NUMBER);
  PROCEDURE upd;
  FUNCTION lv RETURN NUMBER;
END state_pkg;
/
CREATE OR REPLACE PACKAGE BODY state_pkg AS
  g NUMBER := 5;
  PROCEDURE fill(p_v OUT NUMBER) IS
  BEGIN
    p_v := 9;
  END fill;
  PROCEDURE upd IS
  BEGIN
    fill(g);
  END upd;
  FUNCTION lv RETURN NUMBER IS
  BEGIN
    RETURN g;
  END lv;
END state_pkg;
/
