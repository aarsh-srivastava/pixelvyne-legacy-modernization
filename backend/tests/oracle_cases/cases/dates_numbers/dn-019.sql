-- id: dn-019
-- category: dates_numbers
-- title: MONTHS_BETWEEN with a fraction, rounded
-- why: MONTHS_BETWEEN uses a 31-day month for the fraction; no rule exists, so with Gemini off it is not converted.
-- expect function:legacy.age_in_months: stop
CREATE OR REPLACE FUNCTION age_in_months(p_birth IN DATE) RETURN NUMBER IS
BEGIN
  RETURN ROUND(MONTHS_BETWEEN(DATE '2024-06-15', p_birth), 2);
END age_in_months;
/
