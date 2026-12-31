-- id: hi-015
-- category: hierarchical
-- title: CONNECT_BY_ISLEAF
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect view:legacy.leaf_units: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW leaf_units AS
  SELECT unit_id
    FROM org_unit
   WHERE CONNECT_BY_ISLEAF = 1
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
