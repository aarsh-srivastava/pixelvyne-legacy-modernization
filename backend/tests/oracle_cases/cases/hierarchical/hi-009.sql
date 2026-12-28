-- id: hi-009
-- category: hierarchical
-- title: PRIOR on the other side (walking up)
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect function:legacy.chain_up: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION chain_up(p_unit IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM org_unit START WITH unit_id = p_unit CONNECT BY unit_id = PRIOR parent_id;
  RETURN v;
END chain_up;
/
