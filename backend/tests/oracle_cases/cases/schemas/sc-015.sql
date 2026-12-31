-- id: sc-015
-- category: schemas
-- title: Explicit legacy. prefix on the upload schema
-- why: legacy.dept and dept are the same table when the code is in LEGACY. 2 rows -> 2.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:legacy.dept: pass
-- expect function:legacy.dept_rows: pass
-- dep: function:legacy.dept_rows -> table:legacy.dept
-- test: {"id": "sc-015-a", "object": "function:legacy.dept_rows", "inputs": {"p_dummy": 0}, "oracle": {"return": 2}, "fixture_rows": {"dept": [{"dept_id": 1, "dname": "A", "loc": null}, {"dept_id": 2, "dname": "B", "loc": null}]}}
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION dept_rows(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM legacy.dept;
  RETURN v;
END;
/
