-- id: sc-022
-- category: schemas
-- title: Upper-case schema prefix in code
-- why: HR.STAFF and hr.staff are the same (unquoted names fold): the reader depends on hr.staff. 1 row -> 1.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect function:legacy.hr_upper_count: pass
-- dep: function:legacy.hr_upper_count -> table:hr.staff
-- test: {"id": "sc-022-a", "object": "function:legacy.hr_upper_count", "inputs": {"p_dummy": 0}, "oracle": {"return": 1}, "fixture_rows": {"hr.staff": [{"staff_id": 1, "name": "A", "dept_id": null}]}}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION hr_upper_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM HR.STAFF;
  RETURN v;
END;
/
