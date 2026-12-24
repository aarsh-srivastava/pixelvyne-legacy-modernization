-- LEGACY routines: deployed to public; they read HR through the map (hr -> hr_target).
CREATE OR REPLACE FUNCTION local_count RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM employees;   -- unqualified: LEGACY's own employees
  RETURN v;
END;
/

CREATE OR REPLACE FUNCTION hr_staff RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM hr.employees;
  RETURN v;
END;
/

CREATE OR REPLACE FUNCTION dept_payroll(p_dept IN NUMBER) RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT NVL(SUM(e.salary), 0) INTO v
    FROM hr.employees e JOIN hr.departments d ON d.dept_id = e.dept_id
   WHERE d.dept_id = p_dept;
  RETURN v;
END;
/

CREATE OR REPLACE FUNCTION all_staff RETURN NUMBER AS
BEGIN
  RETURN local_count + hr_staff;           -- calls without brackets, as Oracle allows
END;
/

CREATE OR REPLACE FUNCTION fin_total RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT NVL(SUM(amount), 0) INTO v FROM finance.ledger;
  RETURN v;
END;
/

CREATE OR REPLACE FUNCTION fin_per_head RETURN NUMBER AS
BEGIN
  RETURN fin_total / local_count;
END;
/

CREATE OR REPLACE FUNCTION uses_hr_code RETURN NUMBER AS
BEGIN
  RETURN hr.headcount;
END;
/

CREATE OR REPLACE FUNCTION contractors RETURN NUMBER AS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM hr.contractors;   -- HR is uploaded, but has no such table
  RETURN v;
END;
/
