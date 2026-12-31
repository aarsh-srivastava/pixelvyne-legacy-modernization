-- id: qn-012
-- category: quoted_names
-- title: Quoted name with a space
-- why: A quoted, case-sensitive name has no safe PostgreSQL spelling the product can rely on; it is never guessed
-- why: (docs/schema-map.md): the object and what uses it go to a person. A name with a space is not a valid object
-- why: id (contracts/object_ids.py), so the upload must be refused with a reason (MigrationInputError), never
-- why: crash.
-- input: refused
-- file: 01_tables.sql
CREATE TABLE "Order Line" (
  line_id NUMBER(8) PRIMARY KEY
);
