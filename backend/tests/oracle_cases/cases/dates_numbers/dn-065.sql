-- id: dn-065
-- category: dates_numbers
-- title: INSTR is an Oracle-only function
-- why: INSTR is listed as an Oracle-only function with no rule; with Gemini off it is not converted.
-- expect function:legacy.at_pos: stop
CREATE OR REPLACE FUNCTION at_pos(p_s IN VARCHAR2) RETURN NUMBER IS
BEGIN
  RETURN INSTR(p_s, '@');
END at_pos;
/
