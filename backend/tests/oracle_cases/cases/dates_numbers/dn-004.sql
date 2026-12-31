-- id: dn-004
-- category: dates_numbers
-- title: ADD_MONTHS with a negative count
-- why: ADD_MONTHS(DATE '2024-03-31', -1) = 2024-02-29 (month-end kept going backwards); ADD_MONTHS(DATE
-- why: '2024-03-15', -12) = 2023-03-15.
-- expect function:legacy.months_back: pass
-- test: {"id": "dn-004-a", "object": "function:legacy.months_back", "inputs": {"p_d": {"$ts": "2024-03-31T00:00:00"}, "p_n": 1}, "oracle": {"return": {"$ts": "2024-02-29T00:00:00"}}}
-- test: {"id": "dn-004-b", "object": "function:legacy.months_back", "inputs": {"p_d": {"$ts": "2024-03-15T00:00:00"}, "p_n": 12}, "oracle": {"return": {"$ts": "2023-03-15T00:00:00"}}}
CREATE OR REPLACE FUNCTION months_back(p_d IN DATE, p_n IN NUMBER) RETURN DATE IS
BEGIN
  RETURN ADD_MONTHS(p_d, -p_n);
END months_back;
/
