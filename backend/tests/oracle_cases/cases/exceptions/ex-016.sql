-- id: ex-016
-- category: exceptions
-- title: VALUE_ERROR for a string that is too long
-- why: Assigning 'ABCD' to VARCHAR2(3) raises VALUE_ERROR (ORA-06502), handled as 'too long'. PixelVyne has no rule
-- why: for it yet and says so: a coverage gap, stopped like every other missing rule.
-- expect function:legacy.fit3: stop
-- test: {"id": "ex-016-a", "object": "function:legacy.fit3", "inputs": {"p_s": "ABCD"}, "oracle": {"return": "too long"}}
-- test: {"id": "ex-016-b", "object": "function:legacy.fit3", "inputs": {"p_s": "ABC"}, "oracle": {"return": "ABC"}}
CREATE OR REPLACE FUNCTION fit3(p_s IN VARCHAR2) RETURN VARCHAR2 IS
  v VARCHAR2(3);
BEGIN
  v := p_s;
  RETURN v;
EXCEPTION
  WHEN VALUE_ERROR THEN
    RETURN 'too long';
END fit3;
/
