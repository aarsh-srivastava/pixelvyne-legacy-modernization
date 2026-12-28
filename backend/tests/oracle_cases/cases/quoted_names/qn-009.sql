-- id: qn-009
-- category: quoted_names
-- title: A column named with an Oracle reserved word, quoted
-- why: "DATE" (upper case) is the identifier DATE, which Oracle reserves, so it must be quoted. Folded like every
-- why: other upper-case Oracle name it is the PostgreSQL column date, which PostgreSQL allows: the table is fine.
-- why: Code reading it must quote it in Oracle and need not in PostgreSQL: no tested rule, so the reader must not
-- why: pass.
-- expect table:legacy.holiday: pass
-- expect function:legacy.holiday_on: not_pass
-- file: 01_tables.sql
CREATE TABLE holiday (
  holiday_id NUMBER(6) PRIMARY KEY,
  "DATE"     DATE
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION holiday_on(p_id IN NUMBER) RETURN DATE IS
  v DATE;
BEGIN
  SELECT "DATE" INTO v FROM holiday WHERE holiday_id = p_id;
  RETURN v;
END;
/
