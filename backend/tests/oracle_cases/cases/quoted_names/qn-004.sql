-- id: qn-004
-- category: quoted_names
-- title: Two tables EMP and "Emp" in one upload
-- why: EMP and "Emp" are distinct Oracle tables; both map to emp in a folded PostgreSQL namespace. The product must
-- why: not merge or guess them.
-- uncertain: object ids are lower case (contracts/object_ids.py), so both tables have the id table:legacy.emp; the clash
-- uncertain: can only be reported, and the independent function must not suffer from it
-- expect table:legacy.emp: not_pass
-- expect function:legacy.independent_two: convert
-- file: 01_tables.sql
CREATE TABLE emp (
  emp_id NUMBER(6) PRIMARY KEY
);
CREATE TABLE "Emp" (
  emp_id NUMBER(6) PRIMARY KEY
);
-- file: 02_code.sql
CREATE OR REPLACE FUNCTION independent_two RETURN NUMBER IS
BEGIN
  RETURN 2;
END independent_two;
/
