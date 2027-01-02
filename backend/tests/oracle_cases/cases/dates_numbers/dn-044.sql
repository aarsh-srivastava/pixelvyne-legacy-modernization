-- id: dn-044
-- category: dates_numbers
-- title: LENGTH of an empty string is NULL
-- why: LENGTH('') is NULL in Oracle. LENGTH is not on the allow-list, so the object goes to review (G3).
-- expect function:legacy.name_length: stop
CREATE OR REPLACE FUNCTION name_length(p_s IN VARCHAR2) RETURN NUMBER IS
BEGIN
  RETURN LENGTH(p_s);
END name_length;
/
