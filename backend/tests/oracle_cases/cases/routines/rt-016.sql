-- id: rt-016
-- category: routines
-- title: A blocked object stops its callers, not the independent ones
-- why: uses_rate calls bonus_rate, which reads a table outside the upload: both stop (G5). flat_bonus is
-- why: independent and must still be converted.
-- expect function:legacy.bonus_rate2: stop
-- expect function:legacy.uses_rate: stop
-- expect function:legacy.flat_bonus: pass
-- dep: function:legacy.uses_rate -> function:legacy.bonus_rate2
-- blocked: function:legacy.bonus_rate2
-- blocked: function:legacy.uses_rate
-- test: {"id": "rt-016-a", "object": "function:legacy.flat_bonus", "inputs": {"p_amount": 100}, "oracle": {"return": 600}}
CREATE OR REPLACE FUNCTION bonus_rate2(p_grade IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT rate INTO v FROM missing_rules WHERE grade = p_grade;
  RETURN v;
END bonus_rate2;
/
CREATE OR REPLACE FUNCTION uses_rate(p_grade IN VARCHAR2) RETURN NUMBER IS
BEGIN
  RETURN bonus_rate2(p_grade) * 100;
END uses_rate;
/
CREATE OR REPLACE FUNCTION flat_bonus(p_amount IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_amount + 500;
END flat_bonus;
/
