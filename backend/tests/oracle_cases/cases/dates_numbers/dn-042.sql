-- id: dn-042
-- category: dates_numbers
-- title: NEXT_DAY depends on the session language
-- why: NEXT_DAY(d, 'MONDAY') takes a day name in the session's NLS_DATE_LANGUAGE; there is no rule (Gemini route),
-- why: so with Gemini off it is not converted.
-- expect function:legacy.next_monday: stop
CREATE OR REPLACE FUNCTION next_monday(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN NEXT_DAY(p_d, 'MONDAY');
END next_monday;
/
