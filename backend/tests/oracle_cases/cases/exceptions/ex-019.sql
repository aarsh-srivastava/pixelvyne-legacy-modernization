-- id: ex-019
-- category: exceptions
-- title: A specific handler wins over WHEN OTHERS
-- why: With both WHEN ZERO_DIVIDE and WHEN OTHERS, a division by zero goes to ZERO_DIVIDE: 'zero'.
-- expect function:legacy.which_handler: pass
-- test: {"id": "ex-019-a", "object": "function:legacy.which_handler", "inputs": {"p_b": 0}, "oracle": {"return": "zero"}}
CREATE OR REPLACE FUNCTION which_handler(p_b IN NUMBER) RETURN VARCHAR2 IS
  v NUMBER;
BEGIN
  v := 1 / p_b;
  RETURN 'none';
EXCEPTION
  WHEN ZERO_DIVIDE THEN
    RETURN 'zero';
  WHEN OTHERS THEN
    RETURN 'other';
END which_handler;
/
