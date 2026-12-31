-- id: dn-018
-- category: dates_numbers
-- title: MONTHS_BETWEEN of two month-ends is a whole number
-- why: MONTHS_BETWEEN has no deterministic rule (features.py lists it as an Oracle-only function for Gemini). With
-- why: Gemini off the product must not convert it.
-- expect function:legacy.tenure_months: stop
-- route function:legacy.tenure_months: gemini
CREATE OR REPLACE FUNCTION tenure_months(p_from IN DATE, p_to IN DATE) RETURN NUMBER IS
BEGIN
  RETURN MONTHS_BETWEEN(p_to, p_from);
END tenure_months;
/
