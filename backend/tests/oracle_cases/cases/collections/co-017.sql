-- id: co-017
-- category: collections
-- title: The words TABLE OF only in a comment
-- why: Comments are masked: the function has no collection and is a plain calculation (rules). area(3, 4) = 12.
-- expect function:legacy.area: pass
-- test: {"id": "co-017-a", "object": "function:legacy.area", "inputs": {"p_w": 3, "p_h": 4}, "oracle": {"return": 12}}
CREATE OR REPLACE FUNCTION area(p_w IN NUMBER, p_h IN NUMBER) RETURN NUMBER IS
  -- a TABLE OF dimensions was used here before
BEGIN
  RETURN p_w * p_h;
END area;
/
