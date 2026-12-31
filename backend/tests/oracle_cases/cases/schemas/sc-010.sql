-- id: sc-010
-- category: schemas
-- title: AUTHID CURRENT_USER with several schemas
-- why: An invoker-rights function resolves unqualified names in the caller's schema; with several schemas that is
-- why: unknown (INVOKER_RIGHTS, D3): stop.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:hr.staff: pass
-- expect table:legacy.staff: pass
-- expect function:legacy.inv_count: stop
-- file: 01_tables.sql
CREATE TABLE hr.staff (
  staff_id NUMBER(6)    PRIMARY KEY,
  name     VARCHAR2(40) NOT NULL,
  dept_id  NUMBER(4)
);
CREATE TABLE staff (
  staff_id NUMBER(6) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION inv_count(p_dummy IN NUMBER) RETURN NUMBER AUTHID CURRENT_USER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM staff;
  RETURN v;
END inv_count;
/
