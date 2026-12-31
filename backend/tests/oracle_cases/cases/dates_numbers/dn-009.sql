-- id: dn-009
-- category: dates_numbers
-- title: TRUNC(date) drops the time
-- why: TRUNC(date) with no format truncates to midnight of the same day.
-- expect function:legacy.day_of: pass
-- test: {"id": "dn-009-a", "object": "function:legacy.day_of", "inputs": {"p_d": {"$ts": "2024-05-17T22:10:05"}}, "oracle": {"return": {"$ts": "2024-05-17T00:00:00"}}}
CREATE OR REPLACE FUNCTION day_of(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d);
END day_of;
/
