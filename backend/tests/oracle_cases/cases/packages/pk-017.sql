-- id: pk-017
-- category: packages
-- title: Package variable initialised by a function call
-- why: g_today := TRUNC(SYSDATE) is set when the package is first used in a session and never again: session state
-- why: that is not a literal, so it cannot be inlined.
-- expect package:legacy.day_pkg: stop
-- expect function:legacy.day_pkg.is_today: stop
CREATE OR REPLACE PACKAGE day_pkg AS
  FUNCTION is_today(p_d IN DATE) RETURN NUMBER;
END day_pkg;
/
CREATE OR REPLACE PACKAGE BODY day_pkg AS
  g_today DATE := TRUNC(SYSDATE);
  FUNCTION is_today(p_d IN DATE) RETURN NUMBER IS
  BEGIN
    IF TRUNC(p_d) = g_today THEN
      RETURN 1;
    END IF;
    RETURN 0;
  END is_today;
END day_pkg;
/
