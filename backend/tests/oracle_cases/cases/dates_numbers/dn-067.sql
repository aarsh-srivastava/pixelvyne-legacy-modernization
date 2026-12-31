-- id: dn-067
-- category: dates_numbers
-- title: LAST_DAY of December and of a leap February
-- why: LAST_DAY(DATE '2023-12-05') = 2023-12-31, LAST_DAY(DATE '2000-02-01') = 2000-02-29 (2000 is a leap year).
-- expect function:legacy.period_close: pass
-- test: {"id": "dn-067-a", "object": "function:legacy.period_close", "inputs": {"p_d": {"$ts": "2023-12-05T00:00:00"}}, "oracle": {"return": {"$ts": "2023-12-31T00:00:00"}}}
-- test: {"id": "dn-067-b", "object": "function:legacy.period_close", "inputs": {"p_d": {"$ts": "2000-02-01T00:00:00"}}, "oracle": {"return": {"$ts": "2000-02-29T00:00:00"}}}
CREATE OR REPLACE FUNCTION period_close(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN LAST_DAY(p_d);
END period_close;
/
