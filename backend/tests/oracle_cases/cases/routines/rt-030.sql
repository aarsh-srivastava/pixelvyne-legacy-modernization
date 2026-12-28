-- id: rt-030
-- category: routines
-- title: Named-notation call between uploaded functions
-- why: pay_line calls fmt_amount with named arguments in the reverse order; Oracle binds by name: fmt_amount(p_cur
-- why: => 'INR', p_amount => 5) = 'INR 5'.
-- expect function:legacy.fmt_amount: convert
-- expect function:legacy.pay_line: pass
-- dep: function:legacy.pay_line -> function:legacy.fmt_amount
-- test: {"id": "rt-030-a", "object": "function:legacy.pay_line", "inputs": {"p_amount": 5}, "oracle": {"return": "INR 5"}}
CREATE OR REPLACE FUNCTION fmt_amount(p_amount IN NUMBER, p_cur IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN p_cur || ' ' || p_amount;
END fmt_amount;
/
CREATE OR REPLACE FUNCTION pay_line(p_amount IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN fmt_amount(p_cur => 'INR', p_amount => p_amount);
END pay_line;
/
