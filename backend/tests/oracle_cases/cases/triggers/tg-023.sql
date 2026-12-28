-- id: tg-023
-- category: triggers
-- title: Trigger with the same name as its table
-- why: Triggers have their own namespace in Oracle, so a trigger named like its table is legal: two objects.
-- expect trigger:legacy.invoice: convert
-- expect table:legacy.invoice: pass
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
