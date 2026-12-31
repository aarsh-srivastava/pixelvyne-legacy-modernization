-- id: rt-004
-- category: routines
-- title: IN OUT parameter doubled
-- why: An IN OUT NUMBER parameter is read and written: 21 becomes 42.
-- expect procedure:legacy.double_it: pass
-- test: {"id": "rt-004-a", "object": "procedure:legacy.double_it", "inputs": {"p_value": 21}, "oracle": {"out": {"p_value": 42}}}
CREATE OR REPLACE PROCEDURE double_it(p_value IN OUT NUMBER) IS
BEGIN
  p_value := p_value * 2;
END double_it;
/
