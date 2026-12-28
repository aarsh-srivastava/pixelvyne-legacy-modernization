-- id: hi-005
-- category: hierarchical
-- title: CONNECT_BY_ROOT
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect view:legacy.unit_roots: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW unit_roots AS
  SELECT unit_id, CONNECT_BY_ROOT unit_name AS root_name
    FROM org_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
