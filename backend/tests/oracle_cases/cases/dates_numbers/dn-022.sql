-- id: dn-022
-- category: dates_numbers
-- title: PLS_INTEGER assignment rounds a NUMBER quotient
-- why: 7/2 is the NUMBER 3.5; assigning it to a PLS_INTEGER rounds to 4 (PL/SQL rounds NUMBER to integer types).
-- why: -7/2 rounds to -4.
-- expect function:legacy.half_rounded: pass
-- test: {"id": "dn-022-a", "object": "function:legacy.half_rounded", "inputs": {"p_a": 7}, "oracle": {"return": 4}}
-- test: {"id": "dn-022-b", "object": "function:legacy.half_rounded", "inputs": {"p_a": -7}, "oracle": {"return": -4}}
CREATE OR REPLACE FUNCTION half_rounded(p_a IN PLS_INTEGER) RETURN PLS_INTEGER IS
  v PLS_INTEGER;
BEGIN
  v := p_a / 2;
  RETURN v;
END half_rounded;
/
