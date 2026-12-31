-- id: qn-018
-- category: quoted_names
-- title: Quoted package member call
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person.
-- expect package:legacy.util: stop
-- expect function:legacy.util.one: stop
-- expect function:legacy.use_util: stop
CREATE OR REPLACE PACKAGE "Util" AS
  FUNCTION one RETURN NUMBER;
END;
/
CREATE OR REPLACE PACKAGE BODY "Util" AS
  FUNCTION one RETURN NUMBER IS
  BEGIN
    RETURN 1;
  END one;
END;
/
CREATE OR REPLACE FUNCTION use_util RETURN NUMBER IS
BEGIN
  RETURN "Util".one;
END use_util;
/
