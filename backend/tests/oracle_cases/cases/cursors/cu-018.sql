-- id: cu-018
-- category: cursors
-- title: FETCH BULK COLLECT from a cursor variable
-- why: BULK COLLECT and a REF cursor: collections and cursors have no rule; not converted.
-- expect function:legacy.count_via_bulk: stop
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
CREATE OR REPLACE FUNCTION count_via_bulk(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE id_list IS TABLE OF NUMBER;
  ids id_list;
  rc  SYS_REFCURSOR;
BEGIN
  OPEN rc FOR SELECT emp_id FROM emp;
  FETCH rc BULK COLLECT INTO ids;
  CLOSE rc;
  RETURN ids.COUNT;
END count_via_bulk;
/
