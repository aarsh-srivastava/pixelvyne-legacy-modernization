-- id: dn-037
-- category: dates_numbers
-- title: Implicit NUMBER to text drops trailing zeros and the leading zero
-- why: Concatenating a NUMBER converts it with TO_CHAR's default: 1.50 becomes '1.5' and 0.5 becomes '.5' (Oracle
-- why: NUMBER keeps no scale, and the default format has no leading zero).
-- expect function:legacy.total_label: pass
-- test: {"id": "dn-037-a", "object": "function:legacy.total_label", "inputs": {"p_n": {"$dec": "1.50"}}, "oracle": {"return": "Total: 1.5"}}
-- test: {"id": "dn-037-b", "object": "function:legacy.total_label", "inputs": {"p_n": 0.5}, "oracle": {"return": "Total: .5"}}
-- test: {"id": "dn-037-c", "object": "function:legacy.total_label", "inputs": {"p_n": 12}, "oracle": {"return": "Total: 12"}}
CREATE OR REPLACE FUNCTION total_label(p_n IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  RETURN 'Total: ' || p_n;
END total_label;
/
