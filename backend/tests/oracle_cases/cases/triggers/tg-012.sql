-- id: tg-012
-- category: triggers
-- title: BEFORE UPDATE derives a column from others
-- why: :NEW.full_name := :NEW.first_name || ' ' || :NEW.last_name; updating the last name of person 1 to 'Rao' sets
-- why: full_name 'Asha Rao'.
-- expect trigger:legacy.person_full_name: pass
-- expect table:legacy.person: pass
-- test: {"id": "tg-012-a", "object": "trigger:legacy.person_full_name", "inputs": {}, "oracle": {"table_diffs": [{"table": "person", "updated": [{"key": {"person_id": 1}, "before": {"person_id": 1, "first_name": "Asha", "last_name": "Verma", "full_name": "Asha Verma"}, "after": {"person_id": 1, "first_name": "Asha", "last_name": "Rao", "full_name": "Asha Rao"}}]}]}, "fixture_rows": {"person": [{"person_id": 1, "first_name": "Asha", "last_name": "Verma", "full_name": "Asha Verma"}]}, "action": "UPDATE person SET last_name = 'Rao' WHERE person_id = 1"}
-- file: 01_tables.sql
CREATE TABLE person (
  person_id  NUMBER(6) PRIMARY KEY,
  first_name VARCHAR2(20),
  last_name  VARCHAR2(20),
  full_name  VARCHAR2(41)
);
-- file: 02_code.sql
CREATE OR REPLACE TRIGGER person_full_name
BEFORE INSERT OR UPDATE ON person
FOR EACH ROW
BEGIN
  :NEW.full_name := :NEW.first_name || ' ' || :NEW.last_name;
END;
/
