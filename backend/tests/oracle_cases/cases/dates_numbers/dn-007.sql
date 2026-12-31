-- id: dn-007
-- category: dates_numbers
-- title: DATE plus a fraction of a day (1/24 is one hour)
-- why: In Oracle 1/24 is a NUMBER (0.041666...), so DATE + 1/24 adds one hour: 2024-03-10 23:30 + 1/24 = 2024-03-11
-- why: 00:30. Integer division would add nothing.
-- expect function:legacy.plus_hour: pass
-- test: {"id": "dn-007-a", "object": "function:legacy.plus_hour", "inputs": {"p_d": {"$ts": "2024-03-10T23:30:00"}}, "oracle": {"return": {"$ts": "2024-03-11T00:30:00"}}}
CREATE OR REPLACE FUNCTION plus_hour(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN p_d + 1/24;
END plus_hour;
/
