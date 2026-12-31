-- id: dn-029
-- category: dates_numbers
-- title: Comparing with '' is never true
-- why: p_s = '' compares with NULL, which is never true in Oracle, so the function always returns 'ne'.
-- expect function:legacy.is_blank: pass
-- test: {"id": "dn-029-a", "object": "function:legacy.is_blank", "inputs": {"p_s": "x"}, "oracle": {"return": "ne"}}
-- test: {"id": "dn-029-b", "object": "function:legacy.is_blank", "inputs": {"p_s": null}, "oracle": {"return": "ne"}}
CREATE OR REPLACE FUNCTION is_blank(p_s IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  IF p_s = '' THEN
    RETURN 'eq';
  END IF;
  RETURN 'ne';
END is_blank;
/
