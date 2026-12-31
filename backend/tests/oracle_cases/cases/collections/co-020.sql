-- id: co-020
-- category: collections
-- title: Associative array of VARCHAR2 used as a lookup
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.country_name: stop
CREATE OR REPLACE FUNCTION country_name(p_code IN VARCHAR2) RETURN VARCHAR2 IS
  TYPE names_t IS TABLE OF VARCHAR2(40) INDEX BY VARCHAR2(2);
  n names_t;
BEGIN
  n('IN') := 'India';
  n('NP') := 'Nepal';
  IF n.EXISTS(p_code) THEN
    RETURN n(p_code);
  END IF;
  RETURN NULL;
END country_name;
/
