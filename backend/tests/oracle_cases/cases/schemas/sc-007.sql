-- id: sc-007
-- category: schemas
-- title: A synonym is not followed
-- why: CREATE SYNONYM staff_syn FOR hr.staff: synonyms are not followed (docs/schema-map.md). The reader of
-- why: staff_syn must not be guessed onto hr.staff.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect function:legacy.via_synonym: stop
-- nodep: function:legacy.via_synonym -> table:hr.staff
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE SYNONYM staff_syn FOR hr.staff;
CREATE OR REPLACE FUNCTION via_synonym(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM staff_syn;
  RETURN v;
END;
/
