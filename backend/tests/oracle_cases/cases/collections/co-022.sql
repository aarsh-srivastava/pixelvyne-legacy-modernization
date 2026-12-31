-- id: co-022
-- category: collections
-- title: A column called table_of is not a collection
-- why: table_of is an ordinary column name; only TABLE OF (two words) declares a collection. Plain SELECT INTO
-- why: (rules): the stored value is 7.
-- expect function:legacy.read_table_of: pass
-- expect table:legacy.layout: pass
-- test: {"id": "co-022-a", "object": "function:legacy.read_table_of", "inputs": {"p_id": 1}, "oracle": {"return": 7}, "fixture_rows": {"layout": [{"layout_id": 1, "table_of": 7}]}}
-- file: 01_tables.sql
CREATE TABLE layout (
  layout_id NUMBER(6) PRIMARY KEY,
  table_of  NUMBER(6)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION read_table_of(p_id IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT table_of INTO v FROM layout WHERE layout_id = p_id;
  RETURN v;
END read_table_of;
/
