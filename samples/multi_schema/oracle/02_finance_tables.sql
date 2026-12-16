-- FINANCE: deliberately not in the schema map. Its tables and their users go to review.
CREATE TABLE finance.ledger (
  entry_id   NUMBER(8)     PRIMARY KEY,
  emp_id     NUMBER(6),
  amount     NUMBER(12,2)  NOT NULL
);

CREATE TABLE finance.employees (
  emp_id     NUMBER(6)     PRIMARY KEY,
  cost_code  VARCHAR2(10)
);
