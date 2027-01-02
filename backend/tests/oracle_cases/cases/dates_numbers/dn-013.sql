-- id: dn-013
-- category: dates_numbers
-- title: TRUNC(date, 'IW') is the Monday of the ISO week
-- why: TRUNC(date, 'IW') returns the Monday of the ISO week, whatever the NLS settings: Friday 2024-05-17 -> Monday
-- why: 2024-05-13; Sunday 2024-05-19 -> 2024-05-13.
-- expect function:legacy.iso_week_start: pass
-- test: {"id": "dn-013-a", "object": "function:legacy.iso_week_start", "inputs": {"p_d": {"$ts": "2024-05-17T09:00:00"}}, "oracle": {"return": {"$ts": "2024-05-13T00:00:00"}}}
-- test: {"id": "dn-013-b", "object": "function:legacy.iso_week_start", "inputs": {"p_d": {"$ts": "2024-05-19T09:00:00"}}, "oracle": {"return": {"$ts": "2024-05-13T00:00:00"}}}
CREATE OR REPLACE FUNCTION iso_week_start(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN TRUNC(p_d, 'IW');
END iso_week_start;
/
