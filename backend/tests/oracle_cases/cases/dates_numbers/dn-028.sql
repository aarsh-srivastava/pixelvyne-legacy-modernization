-- id: dn-028
-- category: dates_numbers
-- title: An empty string literal assigned to a variable is NULL
-- why: v := '' makes v NULL in Oracle, so the IS NULL branch is taken.
-- expect function:legacy.empty_is_null: pass
-- test: {"id": "dn-028-a", "object": "function:legacy.empty_is_null", "inputs": {"p_dummy": 1}, "oracle": {"return": "null"}}
CREATE OR REPLACE FUNCTION empty_is_null(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(10);
BEGIN
  v := '';
  IF v IS NULL THEN
    RETURN 'null';
  END IF;
  RETURN 'not null';
END empty_is_null;
/
