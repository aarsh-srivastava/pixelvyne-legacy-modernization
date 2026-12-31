-- id: rt-011
-- category: routines
-- title: One function calls another uploaded function
-- why: net_salary calls tax_for; both are in the upload, so the call is a dependency. tax_for(1000) = 100 and
-- why: net_salary(1000) = 900.
-- expect function:legacy.tax_for: pass
-- expect function:legacy.net_salary: pass
-- dep: function:legacy.net_salary -> function:legacy.tax_for
-- test: {"id": "rt-011-a", "object": "function:legacy.tax_for", "inputs": {"p_gross": 1000}, "oracle": {"return": 100}}
-- test: {"id": "rt-011-b", "object": "function:legacy.net_salary", "inputs": {"p_gross": 1000}, "oracle": {"return": 900}}
CREATE OR REPLACE FUNCTION tax_for(p_gross IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN ROUND(p_gross * 0.1, 2);
END tax_for;
/
CREATE OR REPLACE FUNCTION net_salary(p_gross IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_gross - tax_for(p_gross);
END net_salary;
/
