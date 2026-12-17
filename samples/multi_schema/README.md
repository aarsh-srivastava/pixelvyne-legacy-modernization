# Multi-schema scenario: LEGACY, HR and FINANCE

The demonstration upload for schema-aware migration. Schema map: `LEGACY → public`,
`HR → hr_target`; FINANCE is deliberately left unmapped.

| Object | Expected outcome | Why |
|---|---|---|
| `hr.departments`, `hr.employees`, `hr.emp_seq` | planned and checked in `hr_target` | HR is mapped |
| `legacy.employees`, `legacy.payroll`, `legacy.payroll_seq` | planned and checked in `public` | the upload schema |
| `legacy.employees.hr_emp_id → hr.employees` | a foreign key from `public` to `hr_target` | cross-schema, both mapped |
| `finance.ledger`, `finance.employees` | never planned, never looked for in `public` | FINANCE is not in the map |
| `local_count`, `hr_staff`, `dept_payroll`, `all_staff` | converted, deployed, tests pass | `hr.employees` becomes `hr_target.employees`; `local_count + hr_staff` becomes calls |
| `fin_total`, `fin_per_head` | not converted | they use an unmapped schema (directly, or through `fin_total`) |
| `hr.headcount`, `uses_hr_code` | review / not converted | routines outside the upload schema are not deployed |
| `contractors` | stopped by readiness | `hr.contractors` is in no uploaded file |

Three tables are called `employees` (LEGACY, HR, FINANCE). They stay separate everywhere.

`backend/tests/test_multi_schema_pipeline.py` runs this upload through the whole pipeline on
PostgreSQL. Oracle's answers there are written by hand from the seed rows, because no live Oracle runs
are authorised: "tests pass" above means PostgreSQL matched those hand-written answers. It is not
evidence that Oracle returns them, and not a claim of Oracle-to-PostgreSQL parity.
