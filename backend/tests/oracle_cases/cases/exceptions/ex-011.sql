-- id: ex-011
-- category: exceptions
-- title: SQLERRM text returned
-- why: SQLERRM for a division by zero is 'ORA-01476: divisor is equal to zero'.
-- expect function:legacy.error_text: pass
-- test: {"id": "ex-011-a", "object": "function:legacy.error_text", "inputs": {"p_b": 0}, "oracle": {"return": "ORA-01476: divisor is equal to zero"}}
CREATE OR REPLACE FUNCTION error_text(p_b IN NUMBER) RETURN VARCHAR2 IS
  v NUMBER;
BEGIN
  v := 1 / p_b;
  RETURN 'none';
EXCEPTION
  WHEN OTHERS THEN
    RETURN SQLERRM;
END error_text;
/
