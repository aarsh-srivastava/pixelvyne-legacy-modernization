-- id: tg-023
-- category: triggers
-- title: Trigger with the same name as its table
-- why: Triggers have their own namespace in Oracle, so a trigger named like its table is legal: two objects. An
-- why: empty status is NULL in Oracle, so NVL stores 'NEW'.
-- expect trigger:legacy.invoice: pass
-- expect table:legacy.invoice: pass
-- test: {"id": "tg-023-a", "object": "trigger:legacy.invoice", "inputs": {}, "oracle": {"table_diffs": [{"table": "invoice", "inserted": [{"inv_id": 1, "status": "NEW"}]}]}, "action": "INSERT INTO invoice (inv_id, status) VALUES (1, '')"}
-- test: {"id": "tg-023-b", "object": "trigger:legacy.invoice", "inputs": {}, "oracle": {"table_diffs": [{"table": "invoice", "inserted": [{"inv_id": 2, "status": "PAID"}]}]}, "action": "INSERT INTO invoice (inv_id, status) VALUES (2, 'PAID')"}
-- file: 01_tables.sql
CREATE TABLE invoice (
  inv_id NUMBER(8) PRIMARY KEY,
  status VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER invoice
BEFORE INSERT ON invoice
FOR EACH ROW
BEGIN
  :NEW.status := NVL(:NEW.status, 'NEW');
END;
/
