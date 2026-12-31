-- id: qn-015
-- category: quoted_names
-- title: Quoted lower-case column that equals its folded name in PostgreSQL
-- why: "ename" (quoted lower case) is a different column from ENAME in Oracle, and exactly the PostgreSQL column
-- why: ename (PostgreSQL folds to lower case). The table has only that column, so the target ename is the same
-- why: column: nothing is renamed, unlike "Amount" (qn-007), and the product has no rule that stops quoted columns,
-- why: unlike tables (qn-003).
-- expect table:legacy.staff_q: not_pass
-- file: 01_tables.sql
CREATE TABLE staff_q (
  staff_id NUMBER(6) PRIMARY KEY,
  "ename"  VARCHAR2(40)
);
