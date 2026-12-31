-- id: hi-001
-- category: hierarchical
-- title: CONNECT BY PRIOR with START WITH in a view
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect view:legacy.unit_tree: stop
-- expect table:legacy.org_unit: pass
-- route view:legacy.unit_tree: gemini
-- dep: view:legacy.unit_tree -> table:legacy.org_unit
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW unit_tree AS
  SELECT unit_id, unit_name, LEVEL AS depth
    FROM org_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
