-- id: pk-006
-- category: packages
-- title: Member calls another member without qualification
-- why: Inside the body, gross(p) calls the sibling member bonus(p) unqualified; Oracle resolves it to the package's
-- why: own member. gross(1000) = 1000 + 50 = 1050.
-- expect package:legacy.pay_calc: stop
-- expect function:legacy.pay_calc.bonus: pass
-- expect function:legacy.pay_calc.gross: pass
-- dep: function:legacy.pay_calc.gross -> function:legacy.pay_calc.bonus
-- test: {"id": "pk-006-a", "object": "function:legacy.pay_calc.gross", "inputs": {"p_base": 1000}, "oracle": {"return": 1050}}
-- test: {"id": "pk-006-b", "object": "function:legacy.pay_calc.bonus", "inputs": {"p_base": 1000}, "oracle": {"return": 50}}
CREATE OR REPLACE PACKAGE pay_calc AS
  FUNCTION bonus(p_base IN NUMBER) RETURN NUMBER;
  FUNCTION gross(p_base IN NUMBER) RETURN NUMBER;
END pay_calc;
/
CREATE OR REPLACE PACKAGE BODY pay_calc AS
  FUNCTION bonus(p_base IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_base * 0.05;
  END bonus;
  FUNCTION gross(p_base IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_base + bonus(p_base);
  END gross;
END pay_calc;
/
