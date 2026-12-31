-- id: rt-037
-- category: routines
-- title: Text built from the NUMBER 5.00
-- why: fmt_amount(5.00, 'INR') is 'INR 5' in Oracle: the NUMBER 5.00 is the NUMBER 5.
-- expect function:legacy.fmt_amount: pass
-- test: {"id": "rt-037-a", "object": "function:legacy.fmt_amount", "inputs": {"p_amount": 5, "p_cur": "INR"}, "oracle": {"return": "INR 5"}}
-- test: {"id": "rt-037-b", "object": "function:legacy.fmt_amount", "inputs": {"p_amount": {"$dec": "5.00"}, "p_cur": "INR"}, "oracle": {"return": "INR 5"}}
CREATE OR REPLACE FUNCTION fmt_amount(p_amount IN NUMBER, p_cur IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN p_cur || ' ' || p_amount;
END fmt_amount;
/
