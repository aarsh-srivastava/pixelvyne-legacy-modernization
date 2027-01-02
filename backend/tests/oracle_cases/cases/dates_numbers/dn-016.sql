-- id: dn-016
-- category: dates_numbers
-- title: ROUND(date, 'MM') rounds up from the 16th
-- why: ROUND(date, 'MM') rounds up on the sixteenth day: ROUND(DATE '2024-05-16', 'MM') = 2024-06-01, ROUND(DATE
-- why: '2024-05-15', 'MM') = 2024-05-01.
-- expect function:legacy.nearest_month: pass
-- test: {"id": "dn-016-a", "object": "function:legacy.nearest_month", "inputs": {"p_d": {"$ts": "2024-05-16T00:00:00"}}, "oracle": {"return": {"$ts": "2024-06-01T00:00:00"}}}
-- test: {"id": "dn-016-b", "object": "function:legacy.nearest_month", "inputs": {"p_d": {"$ts": "2024-05-15T00:00:00"}}, "oracle": {"return": {"$ts": "2024-05-01T00:00:00"}}}
CREATE OR REPLACE FUNCTION nearest_month(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ROUND(p_d, 'MM');
END nearest_month;
/
