-- id: pk-002
-- category: packages
-- title: Public CONSTANT in the package spec
-- why: A CONSTANT declared in the spec can never be changed, by the package or by anyone else (PLS-00363). Inlining
-- why: it is safe: rate_of(200) = 30.
-- expect package:legacy.rates_pkg: stop
-- expect function:legacy.rates_pkg.rate_of: pass
-- test: {"id": "pk-002-a", "object": "function:legacy.rates_pkg.rate_of", "inputs": {"p_amount": 200}, "oracle": {"return": 30}}
CREATE OR REPLACE PACKAGE rates_pkg AS
  c_vat CONSTANT NUMBER := 0.15;
  FUNCTION rate_of(p_amount IN NUMBER) RETURN NUMBER;
END rates_pkg;
/
CREATE OR REPLACE PACKAGE BODY rates_pkg AS
  FUNCTION rate_of(p_amount IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_amount * c_vat;
  END rate_of;
END rates_pkg;
/
