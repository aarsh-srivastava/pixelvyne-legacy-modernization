-- id: pk-020
-- category: packages
-- title: PRAGMA SERIALLY_REUSABLE package
-- why: SERIALLY_REUSABLE changes when package state is reset (after each call). The product has no rule for it; the
-- why: member must not pass silently.
-- expect package:legacy.sr_pkg: stop
-- expect function:legacy.sr_pkg.touch: not_pass
CREATE OR REPLACE PACKAGE sr_pkg AS
  PRAGMA SERIALLY_REUSABLE;
  FUNCTION touch RETURN NUMBER;
END sr_pkg;
/
CREATE OR REPLACE PACKAGE BODY sr_pkg AS
  PRAGMA SERIALLY_REUSABLE;
  g_n NUMBER := 0;
  FUNCTION touch RETURN NUMBER IS
  BEGIN
    g_n := g_n + 1;
    RETURN g_n;
  END touch;
END sr_pkg;
/
