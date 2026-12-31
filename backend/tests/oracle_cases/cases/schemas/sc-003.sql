-- id: sc-003
-- category: schemas
-- title: The same table name in two schemas
-- why: legacy.staff and hr.staff are two objects. local_staff reads the unqualified staff, which in the upload
-- why: schema (LEGACY) is legacy.staff, never hr.staff: 1 local row.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:legacy.staff: pass
-- expect table:hr.staff: pass
-- expect function:legacy.local_staff: pass
-- dep: function:legacy.local_staff -> table:legacy.staff
-- nodep: function:legacy.local_staff -> table:hr.staff
-- test: {"id": "sc-003-a", "object": "function:legacy.local_staff", "inputs": {"p_dummy": 0}, "oracle": {"return": 1}, "fixture_rows": {"staff": [{"staff_id": 1, "name": "L"}], "hr.staff": [{"staff_id": 1, "name": "A", "dept_id": null}, {"staff_id": 2, "name": "B", "dept_id": null}]}}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
CREATE TABLE staff (
  staff_id NUMBER(6) PRIMARY KEY,
  name     VARCHAR2(40)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION local_staff(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM staff;
  RETURN v;
END;
/
