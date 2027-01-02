-- id: hi-014
-- category: hierarchical
-- title: CONNECT BY with two conditions
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted.
-- expect view:legacy.same_site_tree: stop
-- expect table:legacy.site_unit: pass
-- file: 01_tables.sql
CREATE TABLE site_unit (
  unit_id   NUMBER(6) PRIMARY KEY,
  parent_id NUMBER(6),
  site      VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE VIEW same_site_tree AS
  SELECT unit_id, LEVEL AS depth
    FROM site_unit
   START WITH parent_id IS NULL
 CONNECT BY PRIOR unit_id = parent_id AND PRIOR site = site;
