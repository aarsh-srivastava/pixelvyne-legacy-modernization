-- id: hi-017
-- category: hierarchical
-- title: Recursive WITH with a cycle clause
-- why: CYCLE unit_id SET is_cycle TO 'Y' DEFAULT 'N' marks cycles in Oracle's recursive WITH; PostgreSQL 14+ has a
-- why: CYCLE clause with a different syntax. CYCLE/SET/TO are not on the allow-list.
-- expect function:legacy.cyclic_count: stop
-- expect table:legacy.org_unit: pass
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION cyclic_count(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  WITH tree (unit_id, parent_id) AS (
    SELECT unit_id, parent_id FROM org_unit WHERE unit_id = 1
    UNION ALL
    SELECT o.unit_id, o.parent_id FROM org_unit o JOIN tree t ON o.parent_id = t.unit_id
  ) CYCLE unit_id SET is_cycle TO 'Y' DEFAULT 'N'
  SELECT COUNT(*) INTO v FROM tree WHERE is_cycle = 'Y';
  RETURN v;
END cyclic_count;
/
