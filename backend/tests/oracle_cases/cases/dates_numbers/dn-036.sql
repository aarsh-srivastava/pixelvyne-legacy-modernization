-- id: dn-036
-- category: dates_numbers
-- title: Implicit VARCHAR2 to NUMBER on assignment
-- why: Assigning the string '42' to a NUMBER variable converts it implicitly: the result is 43.
-- expect function:legacy.next_number: pass
-- test: {"id": "dn-036-a", "object": "function:legacy.next_number", "inputs": {"p_s": "42"}, "oracle": {"return": 43}}
CREATE OR REPLACE FUNCTION next_number(p_s IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  v := p_s;
  RETURN v + 1;
END next_number;
/
