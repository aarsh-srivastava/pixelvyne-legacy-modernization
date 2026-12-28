-- id: dn-010
-- category: dates_numbers
-- title: TRUNC(date, 'MM') is the first of the month
-- why: TRUNC(date, 'MM') returns the first day of the month at midnight.
-- expect function:legacy.month_start: pass
-- test: {"id": "dn-010-a", "object": "function:legacy.month_start", "inputs": {"p_d": {"$ts": "2024-05-17T22:10:05"}}, "oracle": {"return": {"$ts": "2024-05-01T00:00:00"}}}
CREATE OR REPLACE FUNCTION month_start(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d, 'MM');
END month_start;
/
