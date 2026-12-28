-- id: qn-009
-- category: quoted_names
-- title: A column named with an Oracle reserved word, quoted
-- why: "DATE" (upper case) is the identifier DATE, which Oracle reserves, so it must be quoted. Folded like every
-- why: other upper-case Oracle name it is the PostgreSQL column date, which PostgreSQL allows: the table is fine.
-- why: Code reading it must quote it in Oracle; the converted reader must return the stored date.
-- expect table:legacy.holiday: pass
-- expect function:legacy.holiday_on: pass
-- test: {"id": "qn-009-a", "object": "function:legacy.holiday_on", "inputs": {"p_id": 1}, "oracle": {"return": {"$ts": "2024-08-15T00:00:00"}}, "fixture_rows": {"holiday": [{"holiday_id": 1, "date": {"$ts": "2024-08-15T00:00:00"}}]}}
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
