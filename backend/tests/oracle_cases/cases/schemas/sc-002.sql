-- id: sc-002
-- category: schemas
-- title: Qualified reference to an unmapped schema
-- why: FINANCE is not in the schema map: it never falls back to public (docs/schema-map.md). Its table needs a
-- why: person and the reader is blocked.
-- schema_map: {"legacy": "public", "hr": "hr_target"}
-- expect table:finance.ledger: stop
-- expect function:legacy.ledger_total: stop
-- file: 01_tables.sql
CREATE TABLE finance.ledger (
  entry_id NUMBER(8) PRIMARY KEY,
  amount   NUMBER(12,2)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION ledger_total(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT SUM(amount) INTO v FROM finance.ledger;
  RETURN v;
END;
/
