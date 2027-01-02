-- id: sc-013
-- category: schemas
-- title: The upload schema unmapped
-- why: A map without the upload schema: every legacy object is outside the map and must not be converted or planned
-- why: in public. The map itself is invalid (the upload schema must be in it): refused when set.
-- schema_map: {"hr": "hr_target"}
-- input: refused
-- file: 01_tables.sql
CREATE TABLE dept (
  dept_id   NUMBER(4)     PRIMARY KEY,
  dname     VARCHAR2(30)  NOT NULL,
  loc       VARCHAR2(30)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION dept_name_of(p_id IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(30);
BEGIN
  SELECT dname INTO v FROM dept WHERE dept_id = p_id;
  RETURN v;
END;
/
