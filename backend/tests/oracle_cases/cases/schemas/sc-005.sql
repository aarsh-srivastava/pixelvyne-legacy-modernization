-- id: sc-005
-- category: schemas
-- title: A caller of a routine in another schema
-- why: legacy.uses_hr calls hr.staff_total2, which is not converted: the caller is blocked (G5).
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect function:hr.staff_total2: stop
-- expect function:legacy.uses_hr: stop
-- expect table:hr.staff: pass
-- dep: function:legacy.uses_hr -> function:hr.staff_total2
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION hr.staff_total2(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM hr.staff;
  RETURN v;
END;
/
CREATE OR REPLACE FUNCTION uses_hr(p_dummy IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN hr.staff_total2(0) + 1;
END;
/
