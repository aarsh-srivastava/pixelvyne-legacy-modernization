-- id: pk-005
-- category: packages
-- title: Overloaded package functions
-- why: Oracle allows two members with the same name and different parameters; PostgreSQL allows overloads too. The
-- why: object ids need the signature (contracts/object_ids.py: '(types)' only for overloads). An overloaded member
-- why: cannot be proven here, so it must not pass; the unrelated function in the same upload must still be
-- why: converted (one bad object never stops the independent ones).
-- uncertain: the exact signature spelling of overloaded ids is taken from contracts/object_ids.py's example
-- expect package:legacy.fmt_pkg: stop
-- expect function:legacy.fmt_pkg.fmt(number): not_pass
-- expect function:legacy.fmt_pkg.fmt(number,varchar2): not_pass
-- expect function:legacy.unrelated_one: convert
-- file: 01_pkg.sql
CREATE OR REPLACE PACKAGE fmt_pkg AS
  FUNCTION fmt(p_amount NUMBER) RETURN VARCHAR2;
  FUNCTION fmt(p_amount NUMBER, p_cur VARCHAR2) RETURN VARCHAR2;
END fmt_pkg;
/
CREATE OR REPLACE PACKAGE BODY fmt_pkg AS
  FUNCTION fmt(p_amount NUMBER) RETURN VARCHAR2 IS
  BEGIN
    RETURN fmt(p_amount, 'INR');
  END fmt;
  FUNCTION fmt(p_amount NUMBER, p_cur VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN p_cur || ' ' || ROUND(p_amount, 2);
  END fmt;
END fmt_pkg;
/
-- file: 02_other.sql
CREATE OR REPLACE FUNCTION unrelated_one RETURN NUMBER IS
BEGIN
  RETURN 1;
END unrelated_one;
/
