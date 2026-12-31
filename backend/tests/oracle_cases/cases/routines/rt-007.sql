-- id: rt-007
-- category: routines
-- title: CASE statement without ELSE raises CASE_NOT_FOUND
-- why: A searched CASE statement with no matching WHEN and no ELSE raises CASE_NOT_FOUND (ORA-06592).
-- uncertain: the comparator has no category for ORA-06592, so even a correct conversion may not be judged
-- expect function:legacy.shift_name: not_pass
-- test: {"id": "rt-007-a", "object": "function:legacy.shift_name", "inputs": {"p_code": 2}, "oracle": {"return": "evening"}}
-- test: {"id": "rt-007-b", "object": "function:legacy.shift_name", "inputs": {"p_code": 3}, "oracle": {"error": {"code": "ORA-06592"}}}
CREATE OR REPLACE FUNCTION shift_name(p_code IN NUMBER) RETURN VARCHAR2 IS
  v_name VARCHAR2(10);
BEGIN
  CASE
    WHEN p_code = 1 THEN v_name := 'morning';
    WHEN p_code = 2 THEN v_name := 'evening';
  END CASE;
  RETURN v_name;
END shift_name;
/
