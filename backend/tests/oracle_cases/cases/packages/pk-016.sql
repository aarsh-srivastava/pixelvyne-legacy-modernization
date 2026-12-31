-- id: pk-016
-- category: packages
-- title: Package member using a sequence
-- why: next_id returns order_seq.NEXTVAL; the sequence rule applies. The first NEXTVAL of a new sequence is its
-- why: START WITH value: 1000. It is kept in a variable and passed on, so it can reach a table whose sequence is set
-- why: from other rows: a person decides (#94).
-- expect package:legacy.ids_pkg: stop
-- expect function:legacy.ids_pkg.next_id: stop
-- expect sequence:legacy.order_seq: pass
-- dep: function:legacy.ids_pkg.next_id -> sequence:legacy.order_seq
-- test: {"id": "pk-016-a", "object": "function:legacy.ids_pkg.next_id", "inputs": {}, "oracle": {"return": 1000}}
-- file: 01_tables.sql
CREATE SEQUENCE order_seq START WITH 1000 INCREMENT BY 10;
-- file: 02_code.sql
CREATE OR REPLACE PACKAGE ids_pkg AS
  FUNCTION next_id RETURN NUMBER;
END ids_pkg;
/
CREATE OR REPLACE PACKAGE BODY ids_pkg AS
  FUNCTION next_id RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT order_seq.NEXTVAL INTO v FROM dual;
    RETURN v;
  END next_id;
END ids_pkg;
/
