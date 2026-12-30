-- HR routines: not deployed (only the upload schema's routines are), so they go to review.
CREATE OR REPLACE FUNCTION hr.headcount RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM employees;   -- unqualified: HR's own employees
  RETURN v;
END;
/
