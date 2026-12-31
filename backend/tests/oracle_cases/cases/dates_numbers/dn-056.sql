-- id: dn-056
-- category: dates_numbers
-- title: Implicit TO_NUMBER of a VARCHAR2 column compared with a number
-- why: code = 10 with code VARCHAR2 converts code to a number: '10' and '010' both match (2 rows). Oracle raises
-- why: ORA-01722 instead if any row's code is not numeric.
-- expect function:legacy.count_code: pass
-- expect table:legacy.item: pass
-- test: {"id": "dn-056-a", "object": "function:legacy.count_code", "inputs": {"p_dummy": 0}, "oracle": {"return": 2}, "fixture_rows": {"item": [{"item_id": 1, "code": "10"}, {"item_id": 2, "code": "010"}, {"item_id": 3, "code": "11"}]}}
-- file: 01_tables.sql
CREATE TABLE item (
  item_id NUMBER(6) PRIMARY KEY,
  code    VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION count_code(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM item WHERE code = 10;
  RETURN v;
END count_code;
/
