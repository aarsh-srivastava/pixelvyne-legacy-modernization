-- id: sc-004
-- category: schemas
-- title: A routine created in another schema
-- why: CREATE FUNCTION hr.f: only routines of the upload schema are converted on #53; it needs a person.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect function:hr.staff_total: stop
-- expect table:hr.staff: pass
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION hr.staff_total(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM hr.staff;
  RETURN v;
END;
/
