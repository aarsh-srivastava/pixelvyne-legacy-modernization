-- id: dn-059
-- category: dates_numbers
-- title: DATE plus an INTERVAL literal
-- why: DATE '2024-01-01 10:00' + INTERVAL '90' MINUTE = 2024-01-01 11:30:00.
-- expect function:legacy.slot_end: pass
-- test: {"id": "dn-059-a", "object": "function:legacy.slot_end", "inputs": {"p_d": {"$ts": "2024-01-01T10:00:00"}}, "oracle": {"return": {"$ts": "2024-01-01T11:30:00"}}}
CREATE OR REPLACE FUNCTION slot_end(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN p_d + INTERVAL '90' MINUTE;
END slot_end;
/
