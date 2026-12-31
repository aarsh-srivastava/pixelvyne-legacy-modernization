-- id: tg-010
-- category: triggers
-- title: Autonomous-transaction audit trigger
-- why: An audit trigger with PRAGMA AUTONOMOUS_TRANSACTION and COMMIT keeps its row even when the change rolls
-- why: back: D5 review.
-- expect trigger:legacy.emp_audit_auto: stop
-- expect table:legacy.emp: pass
-- expect table:legacy.change_log: pass
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
CREATE TABLE change_log (
  log_id NUMBER(10) PRIMARY KEY,
  what   VARCHAR2(40)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER emp_audit_auto
AFTER DELETE ON emp
FOR EACH ROW
DECLARE
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO change_log (log_id, what) VALUES (:OLD.emp_id, 'deleted');
  COMMIT;
END;
/
