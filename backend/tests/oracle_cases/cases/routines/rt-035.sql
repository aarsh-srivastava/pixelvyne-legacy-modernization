-- id: rt-035
-- category: routines
-- title: A function with no parameters and no parentheses in the call
-- why: Oracle allows calling a parameterless function without parentheses: base_rate + 1 where base_rate returns 7.
-- expect function:legacy.base_rate: pass
-- expect function:legacy.rate_plus_one: pass
-- dep: function:legacy.rate_plus_one -> function:legacy.base_rate
-- test: {"id": "rt-035-b", "object": "function:legacy.base_rate", "inputs": {}, "oracle": {"return": 7}}
-- test: {"id": "rt-035-a", "object": "function:legacy.rate_plus_one", "inputs": {}, "oracle": {"return": 8}}
CREATE OR REPLACE FUNCTION base_rate RETURN NUMBER IS
BEGIN
  RETURN 7;
END base_rate;
/
CREATE OR REPLACE FUNCTION rate_plus_one RETURN NUMBER IS
BEGIN
  RETURN base_rate + 1;
END rate_plus_one;
/
