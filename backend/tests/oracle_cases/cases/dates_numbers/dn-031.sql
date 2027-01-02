-- id: dn-031
-- category: dates_numbers
-- title: Concatenating only NULLs gives NULL
-- why: In Oracle NULL || NULL is NULL (and '' || '' is NULL too), not an empty string.
-- expect function:legacy.join2: pass
-- test: {"id": "dn-031-a", "object": "function:legacy.join2", "inputs": {"p_a": null, "p_b": null}, "oracle": {"return": null}}
-- test: {"id": "dn-031-b", "object": "function:legacy.join2", "inputs": {"p_a": "", "p_b": ""}, "oracle": {"return": null}}
CREATE OR REPLACE FUNCTION join2(p_a IN VARCHAR2, p_b IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN p_a || p_b;
END join2;
/
