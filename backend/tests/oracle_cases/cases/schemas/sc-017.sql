-- id: sc-017
-- category: schemas
-- title: Sequence of another mapped schema
-- why: hr.staff_seq is mapped; a legacy procedure inserts with hr.staff_seq.NEXTVAL (sequence rule). The first
-- why: value of the new sequence is 100.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect sequence:hr.staff_seq: pass
-- expect procedure:legacy.hire_staff: pass
-- dep: procedure:legacy.hire_staff -> sequence:hr.staff_seq
-- dep: procedure:legacy.hire_staff -> table:hr.staff
-- test: {"id": "sc-017-a", "object": "procedure:legacy.hire_staff", "inputs": {"p_name": "Zoe"}, "oracle": {"table_diffs": [{"table": "hr.staff", "inserted": [{"staff_id": 100, "name": "Zoe", "dept_id": null}]}]}}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
CREATE SEQUENCE hr.staff_seq START WITH 100;
-- file: 02_code.sql
CREATE OR REPLACE PROCEDURE hire_staff(p_name IN VARCHAR2) IS
BEGIN
  INSERT INTO hr.staff (staff_id, name) VALUES (hr.staff_seq.NEXTVAL, p_name);
END hire_staff;
/
