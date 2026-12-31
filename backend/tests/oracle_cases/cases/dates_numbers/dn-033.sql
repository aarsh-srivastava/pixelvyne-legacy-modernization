-- id: dn-033
-- category: dates_numbers
-- title: DECODE without a default returns NULL
-- why: DECODE with no default returns NULL when nothing matches.
-- expect function:legacy.status_name: pass
-- test: {"id": "dn-033-a", "object": "function:legacy.status_name", "inputs": {"p_code": "I"}, "oracle": {"return": "Inactive"}}
-- test: {"id": "dn-033-b", "object": "function:legacy.status_name", "inputs": {"p_code": "Z"}, "oracle": {"return": null}}
CREATE OR REPLACE FUNCTION status_name(p_code IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN DECODE(p_code, 'A', 'Active', 'I', 'Inactive');
END status_name;
/
