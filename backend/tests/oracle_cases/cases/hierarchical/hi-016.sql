-- id: hi-016
-- category: hierarchical
-- title: View over a hierarchical view
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted. The outer view is
-- why: plain SQL but depends on a view that cannot be converted: blocked (G5).
-- expect view:legacy.tree_base: stop
-- expect view:legacy.tree_top: stop
-- expect table:legacy.org_unit: pass
-- dep: view:legacy.tree_top -> view:legacy.tree_base
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_views.sql
CREATE OR REPLACE VIEW tree_base AS
  SELECT unit_id, LEVEL AS depth
    FROM org_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id;
-- file: 03_views.sql
CREATE OR REPLACE VIEW tree_top AS
  SELECT unit_id FROM tree_base WHERE depth = 1;
