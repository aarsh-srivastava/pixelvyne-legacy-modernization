-- id: dn-034
-- category: dates_numbers
-- title: DECODE on an empty string code
-- why: An empty string argument is NULL, so DECODE(p_code, NULL, 'missing', 'present') returns 'missing' for ''.
-- expect function:legacy.code_presence: pass
-- test: {"id": "dn-034-a", "object": "function:legacy.code_presence", "inputs": {"p_code": ""}, "oracle": {"return": "missing"}}
-- test: {"id": "dn-034-b", "object": "function:legacy.code_presence", "inputs": {"p_code": "Q"}, "oracle": {"return": "present"}}
CREATE OR REPLACE FUNCTION code_presence(p_code IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN DECODE(p_code, NULL, 'missing', 'present');
END code_presence;
/
