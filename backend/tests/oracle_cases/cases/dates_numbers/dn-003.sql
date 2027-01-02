-- id: dn-003
-- category: dates_numbers
-- title: ADD_MONTHS from a month's last day keeps month-end
-- why: If the date is the last day of its month, ADD_MONTHS returns the last day of the resulting month:
-- why: ADD_MONTHS(DATE '2023-02-28', 1) = 2023-03-31 and ADD_MONTHS(DATE '2024-04-30', 1) = 2024-05-31. Adding an
-- why: interval of one month would give 03-28 and 05-30.
-- expect function:legacy.next_billing: pass
-- test: {"id": "dn-003-a", "object": "function:legacy.next_billing", "inputs": {"p_d": {"$ts": "2023-02-28T00:00:00"}}, "oracle": {"return": {"$ts": "2023-03-31T00:00:00"}}}
-- test: {"id": "dn-003-b", "object": "function:legacy.next_billing", "inputs": {"p_d": {"$ts": "2024-04-30T00:00:00"}}, "oracle": {"return": {"$ts": "2024-05-31T00:00:00"}}}
CREATE OR REPLACE FUNCTION next_billing(p_d IN DATE) RETURN DATE IS
BEGIN
  RETURN ADD_MONTHS(p_d, 1);
END next_billing;
/
