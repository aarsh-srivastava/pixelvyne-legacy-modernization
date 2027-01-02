-- id: dn-041
-- category: dates_numbers
-- title: NVL2 has no rule
-- why: NVL2 is listed as an Oracle-only function without a rule (Gemini route); Gemini is off, so not converted.
-- expect function:legacy.bonus_flag: stop
-- route function:legacy.bonus_flag: gemini
CREATE OR REPLACE FUNCTION bonus_flag(p_bonus IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN NVL2(p_bonus, 'Y', 'N');
END bonus_flag;
/
