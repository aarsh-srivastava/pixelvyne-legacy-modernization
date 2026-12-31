-- id: dn-032
-- category: dates_numbers
-- title: DECODE matches NULL with NULL
-- why: DECODE treats two NULLs as equal: DECODE(NULL, NULL, 'none', 1, 'one', 'other') = 'none'.
-- expect function:legacy.code_label: pass
-- test: {"id": "dn-032-a", "object": "function:legacy.code_label", "inputs": {"p_x": null}, "oracle": {"return": "none"}}
-- test: {"id": "dn-032-b", "object": "function:legacy.code_label", "inputs": {"p_x": 1}, "oracle": {"return": "one"}}
-- test: {"id": "dn-032-c", "object": "function:legacy.code_label", "inputs": {"p_x": 7}, "oracle": {"return": "other"}}
CREATE OR REPLACE FUNCTION code_label(p_x IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN DECODE(p_x, NULL, 'none', 1, 'one', 'other');
END code_label;
/
