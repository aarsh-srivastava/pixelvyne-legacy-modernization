-- id: pk-026
-- category: packages
-- title: Body member that is not declared in the spec is called from outside
-- why: hidden is private to the body; outside code calling hidden_pkg.hidden does not compile in Oracle
-- why: (PLS-00302). The caller must not pass.
-- expect package:legacy.hidden_pkg: stop
-- expect function:legacy.hidden_pkg.hidden: convert
-- expect function:legacy.hidden_pkg.shown: convert
-- expect function:legacy.peek: not_pass
CREATE OR REPLACE PACKAGE hidden_pkg AS
  FUNCTION shown RETURN NUMBER;
END hidden_pkg;
/
CREATE OR REPLACE PACKAGE BODY hidden_pkg AS
  FUNCTION hidden RETURN NUMBER IS
  BEGIN
    RETURN 42;
  END hidden;
  FUNCTION shown RETURN NUMBER IS
  BEGIN
    RETURN hidden;
  END shown;
END hidden_pkg;
/
CREATE OR REPLACE FUNCTION peek RETURN NUMBER IS
BEGIN
  RETURN hidden_pkg.hidden;
END peek;
/
