-- id: qn-002
-- category: quoted_names
-- title: Quoted upper-case name equals the unquoted name
-- why: "EMP" and EMP are the same Oracle identifier (unquoted names fold to upper case), so this is the ordinary
-- why: table emp; nothing case-sensitive. The function reads it: 3 rows -> 3.
-- expect table:legacy.emp: pass
-- expect function:legacy.emp_rows: pass
-- test: {"id": "qn-002-a", "object": "function:legacy.emp_rows", "inputs": {"p_dummy": 0}, "oracle": {"return": 3}, "fixture_rows": {"emp": [{"emp_id": 1, "ename": "x"}, {"emp_id": 2, "ename": "x"}, {"emp_id": 3, "ename": "x"}]}}
-- file: 01_tables.sql
CREATE TABLE "EMP" (
  "EMP_ID" NUMBER(6) PRIMARY KEY,
  "ENAME"  VARCHAR2(40)
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION emp_rows(p_dummy IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT COUNT(*) INTO v FROM "EMP";
  RETURN v;
END;
/
