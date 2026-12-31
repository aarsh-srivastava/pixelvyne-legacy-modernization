-- id: tg-021
-- category: triggers
-- title: Trigger on a table that is not uploaded
-- why: The trigger's table, bonus_ledger, is in no uploaded file: unresolved, the trigger must stop.
-- expect trigger:legacy.ledger_trg: stop
-- blocked: trigger:legacy.ledger_trg
CREATE OR REPLACE TRIGGER ledger_trg
BEFORE INSERT ON bonus_ledger
FOR EACH ROW
BEGIN
  :NEW.amount := ROUND(:NEW.amount, 2);
END;
/
