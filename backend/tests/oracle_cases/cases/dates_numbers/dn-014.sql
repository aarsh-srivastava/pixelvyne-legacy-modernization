-- id: dn-014
-- category: dates_numbers
-- title: TRUNC(date, 'DAY') depends on NLS_TERRITORY
-- why: TRUNC(date, 'DAY') goes back to the first day of the week, which Oracle takes from NLS_TERRITORY (Sunday in
-- why: AMERICA, Monday in most of Europe and in INDIA). The upload does not say which session settings the code
-- why: runs with, so PixelVyne cannot establish the behaviour.
-- uncertain: the first day of the week depends on the session's NLS_TERRITORY
-- expect function:legacy.week_start: not_pass
CREATE OR REPLACE FUNCTION week_start(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d, 'DAY');
END week_start;
/
