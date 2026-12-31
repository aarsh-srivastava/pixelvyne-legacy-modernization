-- id: hi-004
-- category: hierarchical
-- title: CONNECT BY NOCYCLE with CONNECT_BY_ISCYCLE
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect view:legacy.unit_cycles: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW unit_cycles AS
  SELECT unit_id, CONNECT_BY_ISCYCLE AS is_cycle
    FROM org_unit
   START WITH unit_id = 1
 CONNECT BY NOCYCLE PRIOR unit_id = parent_id;
