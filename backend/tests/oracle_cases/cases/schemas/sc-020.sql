-- id: sc-020
-- category: schemas
-- title: Dependency through a view in another schema
-- why: legacy.v_top reads hr.v_staff (a view of another schema): views of other schemas are not converted, so the
-- why: legacy view is blocked.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect view:hr.v_staff: stop
-- expect view:legacy.v_top: stop
-- dep: view:legacy.v_top -> view:hr.v_staff
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_hr_view.sql
CREATE OR REPLACE VIEW hr.v_staff AS
  SELECT staff_id, name FROM hr.staff;
-- file: 03_view.sql
CREATE OR REPLACE VIEW v_top AS
  SELECT staff_id FROM hr.v_staff WHERE staff_id < 10;
