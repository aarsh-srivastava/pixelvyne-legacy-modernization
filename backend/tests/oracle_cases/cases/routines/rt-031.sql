-- id: rt-031
-- category: routines
-- title: Nested anonymous block with its own declarations
-- why: An inner DECLARE ... BEGIN ... END block shadows v; the outer v is unchanged: result 'outer:inner'.
-- expect function:legacy.scopes: pass
-- test: {"id": "rt-031-a", "object": "function:legacy.scopes", "inputs": {"p_dummy": 0}, "oracle": {"return": "outer:inner"}}
CREATE OR REPLACE FUNCTION scopes(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  v      VARCHAR2(20) := 'outer';
  v_seen VARCHAR2(20);
BEGIN
  DECLARE
    v VARCHAR2(20) := 'inner';
  BEGIN
    v_seen := v;
  END;
  RETURN v || ':' || v_seen;
END scopes;
/
