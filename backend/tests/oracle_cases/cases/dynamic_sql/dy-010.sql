-- id: dy-010
-- category: dynamic_sql
-- title: The words EXECUTE IMMEDIATE only in a string literal
-- why: A string is not code: returning the text 'use EXECUTE IMMEDIATE' runs nothing dynamic.
-- expect function:legacy.advice: pass
-- test: {"id": "dy-010-a", "object": "function:legacy.advice", "inputs": {"p_dummy": 0}, "oracle": {"return": "use EXECUTE IMMEDIATE sparingly"}}
CREATE OR REPLACE FUNCTION advice(p_dummy IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'use EXECUTE IMMEDIATE sparingly';
END advice;
/
