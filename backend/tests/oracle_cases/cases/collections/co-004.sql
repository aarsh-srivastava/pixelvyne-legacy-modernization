-- id: co-004
-- category: collections
-- title: VARRAY with a size limit
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.third_day: stop
CREATE OR REPLACE FUNCTION third_day(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  TYPE week_t IS VARRAY(7) OF VARCHAR2(3);
  w week_t := week_t('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun');
BEGIN
  RETURN w(3);
END third_day;
/
