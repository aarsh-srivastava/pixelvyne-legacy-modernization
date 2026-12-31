-- id: pk-024
-- category: packages
-- title: Package member with a DEFAULT parameter
-- why: p_rate DEFAULT 0.18; the test passes both arguments explicitly: with_gst(100, 0.18) = 118.
-- expect package:legacy.gst_pkg: stop
-- expect function:legacy.gst_pkg.with_gst: pass
-- test: {"id": "pk-024-a", "object": "function:legacy.gst_pkg.with_gst", "inputs": {"p_amount": 100, "p_rate": 0.18}, "oracle": {"return": 118}}
CREATE OR REPLACE PACKAGE gst_pkg AS
  FUNCTION with_gst(p_amount IN NUMBER, p_rate IN NUMBER DEFAULT 0.18) RETURN NUMBER;
END gst_pkg;
/
CREATE OR REPLACE PACKAGE BODY gst_pkg AS
  FUNCTION with_gst(p_amount IN NUMBER, p_rate IN NUMBER DEFAULT 0.18) RETURN NUMBER IS
  BEGIN
    RETURN p_amount * (1 + p_rate);
  END with_gst;
END gst_pkg;
/
