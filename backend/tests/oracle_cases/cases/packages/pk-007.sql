-- id: pk-007
-- category: packages
-- title: Standalone function calls a package member
-- why: yearly(100) calls month_pkg.monthly(100) * 12 = 1200; the call is a dependency on the member.
-- expect package:legacy.month_pkg: stop
-- expect function:legacy.month_pkg.monthly: pass
-- expect function:legacy.yearly: pass
-- dep: function:legacy.yearly -> function:legacy.month_pkg.monthly
-- test: {"id": "pk-007-b", "object": "function:legacy.month_pkg.monthly", "inputs": {"p_amount": 100}, "oracle": {"return": 100}}
-- test: {"id": "pk-007-a", "object": "function:legacy.yearly", "inputs": {"p_amount": 100}, "oracle": {"return": 1200}}
CREATE OR REPLACE PACKAGE month_pkg AS
  FUNCTION monthly(p_amount IN NUMBER) RETURN NUMBER;
END month_pkg;
/
CREATE OR REPLACE PACKAGE BODY month_pkg AS
  FUNCTION monthly(p_amount IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_amount;
  END monthly;
END month_pkg;
/
CREATE OR REPLACE FUNCTION yearly(p_amount IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN month_pkg.monthly(p_amount) * 12;
END yearly;
/
