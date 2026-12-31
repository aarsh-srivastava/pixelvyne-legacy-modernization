-- id: dn-015
-- category: dates_numbers
-- title: ROUND(date) rounds to the nearest day, noon rounds up
-- why: ROUND(date) with no format rounds to the nearest day; 12:00:00 rounds up: ROUND(2024-05-17 11:59:59) =
-- why: 2024-05-17 and ROUND(2024-05-17 12:00:00) = 2024-05-18. ROUND is on the allow-list.
-- expect function:legacy.nearest_day: pass
-- test: {"id": "dn-015-a", "object": "function:legacy.nearest_day", "inputs": {"p_d": {"$ts": "2024-05-17T11:59:59"}}, "oracle": {"return": {"$ts": "2024-05-17T00:00:00"}}}
-- test: {"id": "dn-015-b", "object": "function:legacy.nearest_day", "inputs": {"p_d": {"$ts": "2024-05-17T12:00:00"}}, "oracle": {"return": {"$ts": "2024-05-18T00:00:00"}}}
CREATE OR REPLACE FUNCTION nearest_day(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ROUND(p_d);
END nearest_day;
/
