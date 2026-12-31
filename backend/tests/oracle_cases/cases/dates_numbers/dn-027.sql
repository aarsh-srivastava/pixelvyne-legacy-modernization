-- id: dn-027
-- category: dates_numbers
-- title: NVL on an empty string argument
-- why: Oracle passes an empty string as NULL, so NVL(p_s, 'none') returns 'none' for '' and for NULL.
-- expect function:legacy.label_or_none: pass
-- test: {"id": "dn-027-a", "object": "function:legacy.label_or_none", "inputs": {"p_s": ""}, "oracle": {"return": "none"}}
-- test: {"id": "dn-027-b", "object": "function:legacy.label_or_none", "inputs": {"p_s": null}, "oracle": {"return": "none"}}
-- test: {"id": "dn-027-c", "object": "function:legacy.label_or_none", "inputs": {"p_s": "x"}, "oracle": {"return": "x"}}
CREATE OR REPLACE FUNCTION label_or_none(p_s IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN NVL(p_s, 'none');
END label_or_none;
/
