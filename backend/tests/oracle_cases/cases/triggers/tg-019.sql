-- id: tg-019
-- category: triggers
-- title: FOLLOWS clause orders two triggers
-- why: FOLLOWS makes b fire after a; PostgreSQL fires same-event triggers in name order. The order changes the
-- why: result (b reads what a wrote), so the product must not ignore FOLLOWS silently. (z_first_trg has no hand
-- why: test: on Oracle every insert fires both triggers, so its effect alone cannot be seen.)
-- uncertain: what the product should do with FOLLOWS is not decided; the case only says it must not pass
-- expect trigger:legacy.z_first_trg: convert
-- expect trigger:legacy.a_second_trg: not_pass
-- expect table:legacy.emp: pass
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id    NUMBER(6)     PRIMARY KEY,
  ename     VARCHAR2(40)  NOT NULL,
  dept_id   NUMBER(4),
  mgr_id    NUMBER(6),
  salary    NUMBER(10,2),
  hired_on  DATE
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER z_first_trg
BEFORE INSERT ON emp
FOR EACH ROW
BEGIN
  :NEW.ename := UPPER(:NEW.ename);
END;
/
CREATE OR REPLACE TRIGGER a_second_trg
BEFORE INSERT ON emp
FOR EACH ROW
FOLLOWS z_first_trg
BEGIN
  :NEW.ename := :NEW.ename || '!';
END;
/
