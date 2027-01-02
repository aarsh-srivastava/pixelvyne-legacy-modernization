-- id: sc-001
-- category: schemas
-- title: Qualified reference to a mapped schema
-- why: legacy.hr_count reads hr.staff; HR is mapped to hr_target, so the table exists there. Two rows -> 2.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect function:legacy.hr_count: pass
-- dep: function:legacy.hr_count -> table:hr.staff
-- test: {"id": "sc-001-a", "object": "function:legacy.hr_count", "inputs": {"p_dummy": 0}, "oracle": {"return": 2}, "fixture_rows": {"hr.staff": [{"staff_id": 1, "name": "A", "dept_id": null}, {"staff_id": 2, "name": "B", "dept_id": null}]}}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION hr_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM hr.staff;
  RETURN v;
END;
/
