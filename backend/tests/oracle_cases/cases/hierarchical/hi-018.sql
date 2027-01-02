-- id: hi-018
-- category: hierarchical
-- title: Lower-case connect by prior
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted. Detection must not
-- why: depend on letter case.
-- expect view:legacy.lc_tree: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
create or replace view lc_tree as
  select unit_id, level as depth
    from org_unit
   start with parent_id is null
 connect by prior unit_id = parent_id;
