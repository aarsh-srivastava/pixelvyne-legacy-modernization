-- id: dn-030
-- category: dates_numbers
-- title: Concatenation ignores NULL
-- why: 'A' || NULL || 'B' is 'AB' in Oracle (NULL concatenates as an empty string).
-- expect function:legacy.wrap: pass
-- test: {"id": "dn-030-a", "object": "function:legacy.wrap", "inputs": {"p_s": null}, "oracle": {"return": "AB"}}
-- test: {"id": "dn-030-b", "object": "function:legacy.wrap", "inputs": {"p_s": "x"}, "oracle": {"return": "AxB"}}
CREATE OR REPLACE FUNCTION wrap(p_s IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN 'A' || p_s || 'B';
END wrap;
/
