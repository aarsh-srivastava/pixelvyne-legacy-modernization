-- id: hi-010
-- category: hierarchical
-- title: CONNECT BY in a cursor FOR loop
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect function:legacy.tree_names: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION tree_names(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(4000);
BEGIN
  FOR r IN (SELECT unit_name FROM org_unit START WITH parent_id IS NULL CONNECT BY PRIOR unit_id = parent_id) LOOP
    v := v || r.unit_name || ';';
  END LOOP;
  RETURN v;
END tree_names;
/
