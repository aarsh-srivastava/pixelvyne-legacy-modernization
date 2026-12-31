-- id: pk-001
-- category: packages
-- title: Package with a private constant in the body
-- why: c_rate is declared in the body with a literal and never assigned: it can be inlined (D4). net(1000) = 900.
-- why: The package itself is never deployed (D1): not_converted.
-- expect package:legacy.tax_pkg: stop
-- expect function:legacy.tax_pkg.net: pass
-- route package:legacy.tax_pkg: none
-- route function:legacy.tax_pkg.net: rules
-- test: {"id": "pk-001-a", "object": "function:legacy.tax_pkg.net", "inputs": {"p_gross": 1000}, "oracle": {"return": 900}}
CREATE OR REPLACE PACKAGE tax_pkg AS
  FUNCTION net(p_gross IN NUMBER) RETURN NUMBER;
END tax_pkg;
/
CREATE OR REPLACE PACKAGE BODY tax_pkg AS
  c_rate CONSTANT NUMBER := 0.1;
  FUNCTION net(p_gross IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_gross - ROUND(p_gross * c_rate, 2);
  END net;
END tax_pkg;
/
