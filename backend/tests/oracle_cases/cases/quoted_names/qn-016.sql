-- id: qn-016
-- category: quoted_names
-- title: Quoted reserved-word table name ORDER
-- why: "ORDER" is a reserved word in both databases; the planner refuses reserved names (D6).
-- run: not_run
-- expect table:legacy.order: stop
-- file: 01_tables.sql
CREATE TABLE "ORDER" (
  order_id NUMBER(8) PRIMARY KEY
);
