-- id: hi-003
-- category: hierarchical
-- title: LEVEL in a function counting depth
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect function:legacy.max_depth: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION max_depth(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT MAX(LEVEL) INTO v FROM org_unit START WITH parent_id IS NULL CONNECT BY PRIOR unit_id = parent_id;
  RETURN v;
END max_depth;
/
