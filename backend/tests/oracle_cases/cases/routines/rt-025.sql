-- id: rt-025
-- category: routines
-- title: DBMS_OUTPUT in a procedure
-- why: DBMS_OUTPUT has no rule (Gemini route); with Gemini off it is not converted.
-- expect procedure:legacy.print_total: stop
-- route procedure:legacy.print_total: gemini
CREATE OR REPLACE PROCEDURE print_total(p_total IN NUMBER) IS
BEGIN
  DBMS_OUTPUT.PUT_LINE('Total = ' || p_total);
END print_total;
/
