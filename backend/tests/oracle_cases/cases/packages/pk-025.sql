-- id: pk-025
-- category: packages
-- title: Caller relies on a DEFAULT parameter value
-- why: invoice_total calls with_gst2(p) without the second argument, so Oracle uses DEFAULT 0.18:
-- why: invoice_total(100) = 118.
-- expect package:legacy.gst2_pkg: stop
-- expect function:legacy.gst2_pkg.with_gst2: pass
-- expect function:legacy.invoice_total: pass
-- test: {"id": "pk-025-b", "object": "function:legacy.gst2_pkg.with_gst2", "inputs": {"p_amount": 100, "p_rate": 0.05}, "oracle": {"return": 105}}
-- test: {"id": "pk-025-a", "object": "function:legacy.invoice_total", "inputs": {"p_amount": 100}, "oracle": {"return": 118}}
CREATE OR REPLACE PACKAGE gst2_pkg AS
  FUNCTION with_gst2(p_amount IN NUMBER, p_rate IN NUMBER DEFAULT 0.18) RETURN NUMBER;
END gst2_pkg;
/
CREATE OR REPLACE PACKAGE BODY gst2_pkg AS
  FUNCTION with_gst2(p_amount IN NUMBER, p_rate IN NUMBER DEFAULT 0.18) RETURN NUMBER IS
  BEGIN
    RETURN p_amount * (1 + p_rate);
  END with_gst2;
END gst2_pkg;
/
CREATE OR REPLACE FUNCTION invoice_total(p_amount IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN gst2_pkg.with_gst2(p_amount);
END invoice_total;
/
