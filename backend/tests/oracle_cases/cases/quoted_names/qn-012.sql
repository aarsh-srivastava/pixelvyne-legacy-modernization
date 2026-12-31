-- id: qn-012
-- category: quoted_names
-- title: Quoted name with a space
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person. A name with a space is not a valid object
-- why: id (contracts/object_ids.py), so the table has a stand-in id and goes to a person; never a crash.
-- expect table:legacy.unsupported_name_87ce02e66a00: stop
-- file: 01_tables.sql
CREATE TABLE "Order Line" (
  line_id NUMBER(8) PRIMARY KEY
);
