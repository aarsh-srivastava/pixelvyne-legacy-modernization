-- id: pk-018
-- category: packages
-- title: Package member reading a table with a body constant in WHERE
-- why: c_active is a private literal constant: active_count counts rows with status 'A': 2 of 3.
-- expect package:legacy.status_pkg: stop
-- expect function:legacy.status_pkg.active_count: pass
-- expect table:legacy.account: pass
-- dep: function:legacy.status_pkg.active_count -> table:legacy.account
-- test: {"id": "pk-018-a", "object": "function:legacy.status_pkg.active_count", "inputs": {}, "oracle": {"return": 2}, "fixture_rows": {"account": [{"acc_id": 1, "status": "A"}, {"acc_id": 2, "status": "A"}, {"acc_id": 3, "status": "C"}]}}
-- file: 01_tables.sql
CREATE TABLE account (
  acc_id NUMBER(8) PRIMARY KEY,
  status VARCHAR2(1)
);
-- file: 02_code.sql
CREATE OR REPLACE PACKAGE status_pkg AS
  FUNCTION active_count RETURN NUMBER;
END status_pkg;
/
CREATE OR REPLACE PACKAGE BODY status_pkg AS
  c_active CONSTANT VARCHAR2(1) := 'A';
  FUNCTION active_count RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT COUNT(*) INTO v FROM account WHERE status = c_active;
    RETURN v;
  END active_count;
END status_pkg;
/
