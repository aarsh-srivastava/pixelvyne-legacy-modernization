-- id: rt-015
-- category: routines
-- title: A table that is not in the upload
-- why: The function reads bonus_rules, which no uploaded file defines: an unresolved reference must stop it
-- why: (blocker).
-- expect function:legacy.bonus_rate: stop
-- finding function:legacy.bonus_rate: UNRESOLVED_REFERENCE
-- blocked: function:legacy.bonus_rate
CREATE OR REPLACE FUNCTION bonus_rate(p_grade IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT rate INTO v FROM bonus_rules WHERE grade = p_grade;
  RETURN v;
END bonus_rate;
/
