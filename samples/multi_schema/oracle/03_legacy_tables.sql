-- LEGACY: the upload schema, mapped to public. A foreign key into HR crosses schemas.
CREATE TABLE employees (
  emp_id     NUMBER(6)     PRIMARY KEY,
  full_name  VARCHAR2(60)  NOT NULL,
  hr_emp_id  NUMBER(6)     REFERENCES hr.employees (emp_id)
);

CREATE TABLE payroll (
  run_id     NUMBER(8)     PRIMARY KEY,
  emp_id     NUMBER(6)     NOT NULL REFERENCES employees (emp_id),
  gross      NUMBER(10,2)  NOT NULL
);

CREATE SEQUENCE payroll_seq START WITH 1 INCREMENT BY 1;
