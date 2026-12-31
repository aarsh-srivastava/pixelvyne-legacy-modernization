-- id: hi-008
-- category: hierarchical
-- title: CONNECT BY with a WHERE filter applied after the walk
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted. WHERE filters rows
-- why: after the hierarchy is built, unlike a condition in CONNECT BY.
-- expect view:legacy.deep_units: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW deep_units AS
  SELECT unit_id, LEVEL AS depth
    FROM org_unit
   WHERE LEVEL > 2
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
