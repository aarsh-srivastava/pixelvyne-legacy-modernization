-- id: dd-016
-- category: ddl
-- title: Named table-level primary key
-- why: CONSTRAINT pk PRIMARY KEY (a, b) with a name: a composite key, planned and checked.
-- expect table:legacy.enrolment: pass
-- file: 01_tables.sql
CREATE TABLE enrolment (
  student_id NUMBER(8),
  course_id  NUMBER(8),
  CONSTRAINT enrolment_pk PRIMARY KEY (student_id, course_id)
);
