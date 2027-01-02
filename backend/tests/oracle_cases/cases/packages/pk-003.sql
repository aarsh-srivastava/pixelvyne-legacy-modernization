-- id: pk-003
-- category: packages
-- title: Package body variable changed by a member
-- why: g_calls is package state: each call in the session increments it. PostgreSQL has no package state; review
-- why: (D5).
-- expect package:legacy.counter_pkg: stop
-- expect function:legacy.counter_pkg.next_call: stop
CREATE OR REPLACE PACKAGE counter_pkg AS
  FUNCTION next_call RETURN NUMBER;
END counter_pkg;
/
CREATE OR REPLACE PACKAGE BODY counter_pkg AS
  g_calls NUMBER := 0;
  FUNCTION next_call RETURN NUMBER IS
  BEGIN
    g_calls := g_calls + 1;
    RETURN g_calls;
  END next_call;
END counter_pkg;
/
