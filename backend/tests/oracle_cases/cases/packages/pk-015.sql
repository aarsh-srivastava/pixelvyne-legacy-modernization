-- id: pk-015
-- category: packages
-- title: Member and standalone function with the same name
-- why: Inside the package body an unqualified helper() resolves to the package's own member (inner scope first),
-- why: not to the standalone helper: run_it returns 2, the standalone helper returns 1.
-- expect package:legacy.scope_pkg: stop
-- expect function:legacy.scope_pkg.helper: pass
-- expect function:legacy.scope_pkg.run_it: pass
-- expect function:legacy.helper: pass
-- dep: function:legacy.scope_pkg.run_it -> function:legacy.scope_pkg.helper
-- nodep: function:legacy.scope_pkg.run_it -> function:legacy.helper
-- test: {"id": "pk-015-a", "object": "function:legacy.scope_pkg.run_it", "inputs": {}, "oracle": {"return": 2}}
-- test: {"id": "pk-015-b", "object": "function:legacy.helper", "inputs": {}, "oracle": {"return": 1}}
-- test: {"id": "pk-015-c", "object": "function:legacy.scope_pkg.helper", "inputs": {}, "oracle": {"return": 2}}
CREATE OR REPLACE FUNCTION helper RETURN NUMBER IS
BEGIN
  RETURN 1;
END helper;
/
CREATE OR REPLACE PACKAGE scope_pkg AS
  FUNCTION helper RETURN NUMBER;
  FUNCTION run_it RETURN NUMBER;
END scope_pkg;
/
CREATE OR REPLACE PACKAGE BODY scope_pkg AS
  FUNCTION helper RETURN NUMBER IS
  BEGIN
    RETURN 2;
  END helper;
  FUNCTION run_it RETURN NUMBER IS
  BEGIN
    RETURN helper();
  END run_it;
END scope_pkg;
/
