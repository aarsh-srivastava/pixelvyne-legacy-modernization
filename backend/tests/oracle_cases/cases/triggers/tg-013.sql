-- id: tg-013
-- category: triggers
-- title: Derived column when one part is NULL
-- why: With last_name NULL, :NEW.first_name || ' ' || NULL is 'Ravi ' in Oracle (NULL concatenates as empty): the
-- why: trailing blank stays.
-- expect trigger:legacy.person_full_name2: pass
-- expect table:legacy.person: pass
-- test: {"id": "tg-013-a", "object": "trigger:legacy.person_full_name2", "inputs": {}, "oracle": {"table_diffs": [{"table": "person", "inserted": [{"person_id": 2, "first_name": "Ravi", "last_name": null, "full_name": "Ravi "}]}]}, "action": "INSERT INTO person (person_id, first_name) VALUES (2, 'Ravi')"}
-- file: 01_tables.sql
CREATE TABLE person (
  person_id  NUMBER(6) PRIMARY KEY,
  first_name VARCHAR2(20),
  last_name  VARCHAR2(20),
  full_name  VARCHAR2(41)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER person_full_name2
BEFORE INSERT ON person
FOR EACH ROW
BEGIN
  :NEW.full_name := :NEW.first_name || ' ' || :NEW.last_name;
END;
/
