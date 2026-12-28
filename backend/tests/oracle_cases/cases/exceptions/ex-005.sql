-- id: ex-005
-- category: exceptions
-- title: User-defined exception raised and handled
-- why: e_negative is declared, raised for a negative input and handled in the same block: 'negative'.
-- expect function:legacy.check_amount: pass
-- test: {"id": "ex-005-a", "object": "function:legacy.check_amount", "inputs": {"p_amount": -5}, "oracle": {"return": "negative"}}
-- test: {"id": "ex-005-b", "object": "function:legacy.check_amount", "inputs": {"p_amount": 5}, "oracle": {"return": "ok"}}
CREATE OR REPLACE FUNCTION check_amount(p_amount IN NUMBER) RETURN VARCHAR2 IS
  e_negative EXCEPTION;
BEGIN
  IF p_amount < 0 THEN
    RAISE e_negative;
  END IF;
  RETURN 'ok';
EXCEPTION
  WHEN e_negative THEN
    RETURN 'negative';
END check_amount;
/
