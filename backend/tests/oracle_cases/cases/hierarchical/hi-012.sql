-- id: hi-012
-- category: hierarchical
-- title: A column called prior_level is not PRIOR or LEVEL
-- why: prior_level is an ordinary column name; nothing hierarchical. Plain SELECT INTO: 4.
-- expect function:legacy.read_prior_level: pass
-- expect table:legacy.grading: pass
-- test: {"id": "hi-012-a", "object": "function:legacy.read_prior_level", "inputs": {"p_id": 1}, "oracle": {"return": 4}, "fixture_rows": {"grading": [{"grading_id": 1, "prior_level": 4}]}}
-- file: 01_tables.sql
CREATE TABLE grading (
  grading_id  NUMBER(6) PRIMARY KEY,
  prior_level NUMBER(3)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION read_prior_level(p_id IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT prior_level INTO v FROM grading WHERE grading_id = p_id;
  RETURN v;
END read_prior_level;
/
