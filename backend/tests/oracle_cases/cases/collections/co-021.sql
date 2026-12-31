-- id: co-021
-- category: collections
-- title: Collection constructor in a SQL IN list via MEMBER OF
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.is_weekend_day: stop
CREATE OR REPLACE FUNCTION is_weekend_day(p_day IN VARCHAR2) RETURN NUMBER IS
  TYPE days_t IS TABLE OF VARCHAR2(3);
  w days_t := days_t('SAT', 'SUN');
BEGIN
  IF p_day MEMBER OF w THEN
    RETURN 1;
  END IF;
  RETURN 0;
END is_weekend_day;
/
