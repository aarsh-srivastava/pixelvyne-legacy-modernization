-- id: sc-011
-- category: schemas
-- title: A trigger on a table of a mapped schema
-- why: A legacy trigger on hr.staff: the trigger is in the upload schema and the table is mapped. Inserting a row
-- why: upper-cases the name. (The test's action is written against the mapped PostgreSQL table hr_target.staff; on
-- why: Oracle it is the same INSERT into hr.staff.) PixelVyne has no rule for it yet and says so: a coverage gap,
-- why: stopped like every other missing rule.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect trigger:legacy.staff_upper: stop
-- dep: trigger:legacy.staff_upper -> table:hr.staff
-- test: {"id": "sc-011-a", "object": "trigger:legacy.staff_upper", "inputs": {}, "oracle": {"table_diffs": [{"table": "hr.staff", "inserted": [{"staff_id": 5, "name": "ZOE", "dept_id": null}]}]}, "action": "INSERT INTO hr_target.staff (staff_id, name) VALUES (5, 'zoe')"}
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER staff_upper
BEFORE INSERT ON hr.staff
FOR EACH ROW
BEGIN
  :NEW.name := UPPER(:NEW.name);
END;
/
