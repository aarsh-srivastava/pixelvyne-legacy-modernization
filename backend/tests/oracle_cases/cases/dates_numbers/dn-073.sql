-- id: dn-073
-- category: dates_numbers
-- title: ADD_MONTHS(d, 1) - d is the length of the billing period
-- why: ADD_MONTHS(2024-02-10, 1) is 2024-03-10; minus 2024-02-10 it is 29 days (leap year).
-- expect function:legacy.period_days: pass
-- test: {"id": "dn-073-a", "object": "function:legacy.period_days", "inputs": {"p_d": {"$ts": "2024-02-10T00:00:00"}}, "oracle": {"return": 29}}
CREATE OR REPLACE FUNCTION period_days(p_d IN DATE) RETURN NUMBER IS
BEGIN
  RETURN ADD_MONTHS(p_d, 1) - p_d;
END period_days;
/
