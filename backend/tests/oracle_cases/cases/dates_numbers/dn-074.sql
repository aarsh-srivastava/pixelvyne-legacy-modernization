-- id: dn-074
-- category: dates_numbers
-- title: Text from a NUMBER(10,2) variable has no trailing zeros
-- why: Oracle NUMBER stores no trailing zeros and the implicit conversion to text shows none: 1.50 gives '1.5',
-- why: 3.00 gives '3', 1000.00 gives '1000'.
-- expect function:legacy.price_label: pass
-- test: {"id": "dn-074-a", "object": "function:legacy.price_label", "inputs": {"p_n": 1.5}, "oracle": {"return": "Price 1.5"}}
-- test: {"id": "dn-074-b", "object": "function:legacy.price_label", "inputs": {"p_n": 3}, "oracle": {"return": "Price 3"}}
-- test: {"id": "dn-074-c", "object": "function:legacy.price_label", "inputs": {"p_n": 1000}, "oracle": {"return": "Price 1000"}}
CREATE OR REPLACE FUNCTION price_label(p_n IN NUMBER) RETURN VARCHAR2 IS
  v NUMBER(10,2);
BEGIN
  v := p_n;
  RETURN 'Price ' || v;
END price_label;
/
