-- id: hi-011
-- category: hierarchical
-- title: Recursive WITH (ANSI) instead of CONNECT BY
-- why: Oracle 11gR2+ recursive subquery factoring (WITH t (cols) AS (anchor UNION ALL recursive)) without the
-- why: RECURSIVE keyword. Tree 1 <- 2 <- 3 and 1 <- 4: depth of unit 3 is 3. PostgreSQL needs WITH RECURSIVE.
-- expect function:legacy.depth_of: pass
-- expect table:legacy.org_unit: pass
-- test: {"id": "hi-011-a", "object": "function:legacy.depth_of", "inputs": {"p_unit": 3}, "oracle": {"return": 3}, "fixture_rows": {"org_unit": [{"unit_id": 1, "parent_id": null, "unit_name": "HQ"}, {"unit_id": 2, "parent_id": 1, "unit_name": "Ops"}, {"unit_id": 3, "parent_id": 2, "unit_name": "Ops North"}, {"unit_id": 4, "parent_id": 1, "unit_name": "Sales"}]}}
-- file: 01_tables.sql
CREATE TABLE org_unit (
  unit_id    NUMBER(6)    PRIMARY KEY,
  parent_id  NUMBER(6),
  unit_name  VARCHAR2(40) NOT NULL
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION depth_of(p_unit IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  WITH tree (unit_id, depth) AS (
    SELECT unit_id, 1 FROM org_unit WHERE parent_id IS NULL
    UNION ALL
    SELECT o.unit_id, t.depth + 1 FROM org_unit o JOIN tree t ON o.parent_id = t.unit_id
  )
  SELECT depth INTO v FROM tree WHERE unit_id = p_unit;
  RETURN v;
END depth_of;
/
