-- id: dn-068
-- category: dates_numbers
-- title: Days to month end, from LAST_DAY minus the date
-- why: LAST_DAY(d) - d keeps the time on both sides, so for 2024-02-10 13:45 the result is exactly 19.
-- expect function:legacy.days_left_in_month: pass
-- test: {"id": "dn-068-a", "object": "function:legacy.days_left_in_month", "inputs": {"p_d": {"$ts": "2024-02-10T13:45:00"}}, "oracle": {"return": 19}}
CREATE OR REPLACE FUNCTION days_left_in_month(p_d IN DATE) RETURN NUMBER IS
BEGIN
  RETURN LAST_DAY(p_d) - p_d;
END days_left_in_month;
/
