-- id: ex-008
-- category: exceptions
-- title: RAISE_APPLICATION_ERROR with a message
-- why: RAISE_APPLICATION_ERROR has no rule (Gemini route); with Gemini off it is not converted.
-- expect procedure:legacy.check_salary: stop
-- route procedure:legacy.check_salary: gemini
CREATE OR REPLACE PROCEDURE check_salary(p_salary IN NUMBER) IS
BEGIN
  IF p_salary > 500000 THEN
    RAISE_APPLICATION_ERROR(-20001, 'Salary above the approved band');
  END IF;
END check_salary;
/
