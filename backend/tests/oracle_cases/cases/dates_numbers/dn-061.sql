-- id: dn-061
-- category: dates_numbers
-- title: SYSDATE minus a hire date, in whole days
-- why: TRUNC(SYSDATE) - TRUNC(hired_on) is a whole number of days. SYSDATE, TRUNC and date subtraction have rules;
-- why: the result depends on today's date, so no fixed test: converted, not proven.
-- expect function:legacy.days_employed: convert
CREATE OR REPLACE FUNCTION days_employed(p_hired IN DATE) RETURN NUMBER IS
BEGIN
  RETURN TRUNC(SYSDATE) - TRUNC(p_hired);
END days_employed;
/
