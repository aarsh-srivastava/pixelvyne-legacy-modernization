-- id: dn-072
-- category: dates_numbers
-- title: TRUNC(d) - d is minus the time of day
-- why: TRUNC(d) - d at noon is -0.5 (a NUMBER of days).
-- expect function:legacy.day_part: pass
-- test: {"id": "dn-072-a", "object": "function:legacy.day_part", "inputs": {"p_d": {"$ts": "2024-02-10T12:00:00"}}, "oracle": {"return": -0.5}}
CREATE OR REPLACE FUNCTION day_part(p_d IN DATE) RETURN NUMBER IS
BEGIN
  RETURN TRUNC(p_d) - p_d;
END day_part;
/
