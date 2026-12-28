-- id: pk-004
-- category: packages
-- title: Public variable in the spec read by a member
-- why: g_limit is a public variable: any session code can change it, so its value is not known. Review.
-- expect package:legacy.limit_pkg: stop
-- expect function:legacy.limit_pkg.within: stop
CREATE OR REPLACE PACKAGE limit_pkg AS
  g_limit NUMBER := 1000;
  FUNCTION within(p_amount IN NUMBER) RETURN NUMBER;
END limit_pkg;
/
CREATE OR REPLACE PACKAGE BODY limit_pkg AS
  FUNCTION within(p_amount IN NUMBER) RETURN NUMBER IS
  BEGIN
    IF p_amount <= g_limit THEN
      RETURN 1;
    END IF;
    RETURN 0;
  END within;
END limit_pkg;
/
