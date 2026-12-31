-- id: rt-026
-- category: routines
-- title: GOTO
-- why: GOTO is recognised with no rule: review.
-- expect function:legacy.first_positive: stop
CREATE OR REPLACE FUNCTION first_positive(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  IF p_a > 0 THEN
    GOTO done;
  END IF;
  RETURN p_b;
  <<done>>
  RETURN p_a;
END first_positive;
/
