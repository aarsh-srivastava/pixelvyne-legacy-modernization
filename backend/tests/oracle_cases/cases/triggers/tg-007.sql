-- id: tg-007
-- category: triggers
-- title: Compound trigger
-- why: A COMPOUND TRIGGER shares state between its timing points (BEFORE STATEMENT, AFTER EACH ROW, AFTER
-- why: STATEMENT). PostgreSQL has no compound triggers and the product no rule: must not pass.
-- expect trigger:legacy.emp_batch_trg: not_pass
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
CREATE OR REPLACE TRIGGER emp_batch_trg
FOR UPDATE OF salary ON emp
COMPOUND TRIGGER
  g_rows NUMBER := 0;
  BEFORE STATEMENT IS
  BEGIN
    g_rows := 0;
  END BEFORE STATEMENT;
  AFTER EACH ROW IS
  BEGIN
    g_rows := g_rows + 1;
  END AFTER EACH ROW;
  AFTER STATEMENT IS
  BEGIN
    INSERT INTO change_log (log_id, what) VALUES (g_rows, 'salary batch');
  END AFTER STATEMENT;
END emp_batch_trg;
/
