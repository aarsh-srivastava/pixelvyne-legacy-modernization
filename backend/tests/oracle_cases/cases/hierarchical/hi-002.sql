-- id: hi-002
-- category: hierarchical
-- title: SYS_CONNECT_BY_PATH in a view
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- why: SYS_CONNECT_BY_PATH must also fail with ORA-30004 when a value contains the separator.
-- expect view:legacy.unit_paths: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW unit_paths AS
  SELECT unit_id, SYS_CONNECT_BY_PATH(unit_name, '/') AS path
    FROM org_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
