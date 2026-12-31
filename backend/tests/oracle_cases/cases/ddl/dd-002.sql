-- id: dd-002
-- category: ddl
-- title: CHECK constraint
-- why: Oracle enforces CHECK (cost >= 0). The planner creates it and the target check compares it (#80); targets.py
-- why: shows that a target without it, or with another one, does not pass.
-- expect table:legacy.priced_item: pass
-- file: 01_tables.sql
CREATE TABLE priced_item (
  item_id NUMBER(8)    PRIMARY KEY,
  cost    NUMBER(12,2) CHECK (cost >= 0)
);
