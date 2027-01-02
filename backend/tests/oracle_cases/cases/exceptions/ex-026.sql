-- id: ex-026
-- category: exceptions
-- title: Named exception for an INVALID_NUMBER in SQL
-- why: In SQL (not PL/SQL), TO_NUMBER-style implicit conversion of a bad value raises INVALID_NUMBER (ORA-01722):
-- why: code = 5 over a row with code 'x5' fails, and the handler returns -1.
-- expect function:legacy.count_five: pass
-- expect table:legacy.item: pass
-- test: {"id": "ex-026-a", "object": "function:legacy.count_five", "inputs": {"p_dummy": 0}, "oracle": {"return": -1}, "fixture_rows": {"item": [{"item_id": 1, "code": "5"}, {"item_id": 2, "code": "x5"}]}}
-- file: 01_tables.sql
CREATE TABLE item (
  item_id NUMBER(6) PRIMARY KEY,
  code    VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION count_five(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM item WHERE code = 5;
  RETURN v;
EXCEPTION
  WHEN INVALID_NUMBER THEN
    RETURN -1;
END count_five;
/
