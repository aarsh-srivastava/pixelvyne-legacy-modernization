-- id: tg-024
-- category: triggers
-- title: Trigger that sets :NEW on an empty string
-- why: Inserting status '' stores NULL in Oracle ('' is NULL), and NVL then makes it 'NEW'.
-- expect trigger:legacy.ticket_status_trg: pass
-- expect table:legacy.ticket: pass
-- test: {"id": "tg-024-a", "object": "trigger:legacy.ticket_status_trg", "inputs": {}, "oracle": {"table_diffs": [{"table": "ticket", "inserted": [{"ticket_id": 1, "status": "NEW"}]}]}, "action": "INSERT INTO ticket (ticket_id, status) VALUES (1, '')"}
-- file: 01_tables.sql
CREATE TABLE ticket (
  ticket_id NUMBER(8) PRIMARY KEY,
  status    VARCHAR2(10)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER ticket_status_trg
BEFORE INSERT ON ticket
FOR EACH ROW
BEGIN
  :NEW.status := NVL(:NEW.status, 'NEW');
END;
/
