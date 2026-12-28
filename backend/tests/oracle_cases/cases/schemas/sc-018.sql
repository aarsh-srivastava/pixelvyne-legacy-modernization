-- id: sc-018
-- category: schemas
-- title: Unmapped table blocks only its users
-- why: finance.ledger2 is unmapped: its reader stops, but an unrelated legacy function in the same run converts.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:finance.ledger2: stop
-- expect function:legacy.ledger2_rows: stop
-- expect function:legacy.plain_seven: pass
-- test: {"id": "sc-018-a", "object": "function:legacy.plain_seven", "inputs": {"p_dummy": 0}, "oracle": {"return": 7}}
-- file: 01_tables.sql
CREATE TABLE finance.ledger2 (
  entry_id NUMBER(8) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION ledger2_rows(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM finance.ledger2;
  RETURN v;
END;
/
CREATE OR REPLACE FUNCTION plain_seven(p_dummy IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN 7;
END;
/
