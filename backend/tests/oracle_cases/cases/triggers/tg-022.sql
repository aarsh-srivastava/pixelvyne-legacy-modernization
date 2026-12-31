-- id: tg-022
-- category: triggers
-- title: Trigger with an exception handler
-- why: The trigger divides by the new quantity and maps ZERO_DIVIDE to a NULL unit price; inserting quantity 0
-- why: stores unit_price NULL, quantity 4 with total 10 stores 2.5.
-- expect trigger:legacy.line_unit_price: pass
-- expect table:legacy.order_line: pass
-- test: {"id": "tg-022-a", "object": "trigger:legacy.line_unit_price", "inputs": {}, "oracle": {"table_diffs": [{"table": "order_line", "inserted": [{"line_id": 1, "qty": 0, "total": 10, "unit_price": null}]}]}, "action": "INSERT INTO order_line (line_id, qty, total) VALUES (1, 0, 10)"}
-- test: {"id": "tg-022-b", "object": "trigger:legacy.line_unit_price", "inputs": {}, "oracle": {"table_diffs": [{"table": "order_line", "inserted": [{"line_id": 2, "qty": 4, "total": 10, "unit_price": 2.5}]}]}, "action": "INSERT INTO order_line (line_id, qty, total) VALUES (2, 4, 10)"}
-- file: 01_tables.sql
CREATE TABLE order_line (
  line_id    NUMBER(8) PRIMARY KEY,
  qty        NUMBER(6),
  total      NUMBER(12,2),
  unit_price NUMBER(12,4)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER line_unit_price
BEFORE INSERT ON order_line
FOR EACH ROW
BEGIN
  :NEW.unit_price := :NEW.total / :NEW.qty;
EXCEPTION
  WHEN ZERO_DIVIDE THEN
    :NEW.unit_price := NULL;
END;
/
