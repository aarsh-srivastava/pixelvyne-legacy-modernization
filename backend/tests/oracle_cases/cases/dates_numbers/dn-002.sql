-- id: dn-002
-- category: dates_numbers
-- title: ADD_MONTHS from 31 January lands on the last day of February
-- why: ADD_MONTHS returns the last day of the resulting month when the day does not exist there: ADD_MONTHS(DATE
-- why: '2024-01-31', 1) = 2024-02-29. ADD_MONTHS has a rule.
-- expect function:legacy.plus_one_month: pass
-- test: {"id": "dn-002-a", "object": "function:legacy.plus_one_month", "inputs": {"p_d": {"$ts": "2024-01-31T00:00:00"}}, "oracle": {"return": {"$ts": "2024-02-29T00:00:00"}}}
-- test: {"id": "dn-002-b", "object": "function:legacy.plus_one_month", "inputs": {"p_d": {"$ts": "2023-01-31T00:00:00"}}, "oracle": {"return": {"$ts": "2023-02-28T00:00:00"}}}
CREATE OR REPLACE FUNCTION plus_one_month(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ADD_MONTHS(p_d, 1);
END plus_one_month;
/
