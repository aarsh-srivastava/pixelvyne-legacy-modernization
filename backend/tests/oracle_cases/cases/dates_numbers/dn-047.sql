-- id: dn-047
-- category: dates_numbers
-- title: A string assigned to a DATE depends on NLS_DATE_FORMAT
-- why: v DATE := '2024-01-15' converts with the session's NLS_DATE_FORMAT; with the default DD-MON-RR it raises
-- why: ORA-01861, with YYYY-MM-DD it succeeds. The behaviour cannot be established from the upload, so it must
-- why: stop, as TRUNC(d, 'DAY') does for the same reason.
-- uncertain: depends on NLS_DATE_FORMAT of the calling session
-- expect function:legacy.fixed_start: stop
CREATE OR REPLACE FUNCTION fixed_start(p_dummy IN NUMBER) RETURN DATE IS
  v DATE;
BEGIN
  v := '2024-01-15';
  RETURN v;
END fixed_start;
/
