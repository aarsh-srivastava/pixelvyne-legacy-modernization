-- HR: mapped to hr_target. Same table name (employees) as LEGACY and FINANCE.
CREATE TABLE hr.departments (
  dept_id    NUMBER(4)     PRIMARY KEY,
  dept_name  VARCHAR2(40)  NOT NULL
);

CREATE TABLE hr.employees (
  emp_id     NUMBER(6)     PRIMARY KEY,
  full_name  VARCHAR2(60)  NOT NULL,
  dept_id    NUMBER(4)     REFERENCES hr.departments (dept_id),
  salary     NUMBER(10,2)  NOT NULL
);

CREATE SEQUENCE hr.emp_seq START WITH 1000 INCREMENT BY 1;
