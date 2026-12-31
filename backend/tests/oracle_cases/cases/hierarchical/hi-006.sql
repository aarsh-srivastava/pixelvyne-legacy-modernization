-- id: hi-006
-- category: hierarchical
-- title: ORDER SIBLINGS BY
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted. ORDER SIBLINGS BY
-- why: orders within each level of the tree.
-- expect view:legacy.unit_outline: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW unit_outline AS
  SELECT LPAD(' ', 2 * (LEVEL - 1)) || unit_name AS line
    FROM org_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id
   ORDER SIBLINGS BY unit_name;
