-- id: rt-034
-- category: routines
-- title: UPPER and LOWER on parameters
-- why: UPPER('Asha') || '/' || LOWER('Asha') = 'ASHA/asha'.
-- expect function:legacy.cases_of: pass
-- test: {"id": "rt-034-a", "object": "function:legacy.cases_of", "inputs": {"p_s": "Asha"}, "oracle": {"return": "ASHA/asha"}}
CREATE OR REPLACE FUNCTION cases_of(p_s IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN UPPER(p_s) || '/' || LOWER(p_s);
END cases_of;
/
